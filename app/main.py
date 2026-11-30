"""HTTP entry point: GitHub webhook, dashboard and playground API."""

from __future__ import annotations

import json
import logging
import time
from collections import defaultdict, deque
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from .config import Settings, get_settings
from .diff import FilePatch, parse_git_diff
from .github import GitHubClient, verify_signature
from .llm import ModelRouter, build_providers
from .reviewer import RepoConfig, Reviewer
from .rules import run_rules
from .store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("margin")

BASE = Path(__file__).parent
REVIEW_ACTIONS = {"opened", "synchronize", "reopened", "ready_for_review"}


class PlaygroundRequest(BaseModel):
    diff: str = Field(..., min_length=1, description="A unified diff (git diff) or a plain code snippet.")
    context: str = Field("", max_length=2000, description="Optional pull request description.")


def create_app(settings: Settings | None = None, router: ModelRouter | None = None, store: Store | None = None,
               github_transport=None) -> FastAPI:
    settings = settings or get_settings()
    router = router or ModelRouter(build_providers(settings))
    store = store or Store(settings.database_path)
    reviewer = Reviewer(router, settings.max_chars_per_batch, settings.max_comments_per_review,
                        settings.max_files_per_review)
    templates = Jinja2Templates(directory=BASE / "templates")
    limiter = RateLimiter(settings.playground_requests_per_hour)

    app = FastAPI(title="Margin", description="Automated pull request review for GitHub.", version="1.0.0",
                  docs_url="/api/docs", redoc_url=None)
    app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
    app.state.settings, app.state.store, app.state.reviewer = settings, store, reviewer

    def page_context(request: Request, **extra) -> dict:
        install_url = f"https://github.com/apps/{settings.github_app_slug}/installations/new" \
            if settings.github_app_slug else None
        return {
            "request": request,
            "install_url": install_url,
            "repo_url": settings.public_repo_url,
            "providers": [{"name": p.name, "model": p.model} for p in router.providers],
            "github_ready": settings.github_configured,
            "playground": settings.playground_enabled,
            "author": {"name": settings.author_name, "linkedin": settings.author_linkedin,
                       "github": settings.author_github},
            **extra,
        }

    # ---------------------------------------------------------------- pages

    example_path = BASE.parent / "examples" / "payments.diff"
    example_diff = example_path.read_text() if example_path.exists() else ""
    example_files = parse_git_diff(example_diff)[:1] if example_diff else []
    hero = {
        "files": [serialize_file(f) for f in example_files],
        "findings": [f.to_dict() for f in run_rules(example_files) if f.severity.rank <= 1],
    }

    @app.get("/", response_class=HTMLResponse)
    async def home(request: Request):
        return templates.TemplateResponse(request, "index.html", page_context(
            request, reviews=store.recent(12), totals=store.totals(), command=settings.review_trigger_command,
            example_diff=example_diff, hero=hero,
        ))

    @app.get("/reviews/{review_id}", response_class=HTMLResponse)
    async def review_page(request: Request, review_id: int):
        review = store.get(review_id)
        if review is None:
            raise HTTPException(404, "Review not found")
        return templates.TemplateResponse(request, "review.html", page_context(request, review=review))

    # ------------------------------------------------------------------ api

    @app.get("/health")
    async def health():
        return {
            "status": "ok",
            "github_app": settings.github_configured,
            "providers": [p.name for p in router.providers],
        }

    @app.get("/api/reviews")
    async def list_reviews(limit: int = 20):
        return {"reviews": store.recent(min(max(limit, 1), 100)), "totals": store.totals()}

    @app.get("/api/reviews/{review_id}")
    async def get_review(review_id: int):
        review = store.get(review_id)
        if review is None:
            raise HTTPException(404, "Review not found")
        return review

    @app.post("/api/review")
    async def playground_review(body: PlaygroundRequest, request: Request):
        if not settings.playground_enabled:
            raise HTTPException(404, "The playground is turned off on this server.")
        if len(body.diff) > settings.playground_max_chars:
            raise HTTPException(413, f"Paste up to {settings.playground_max_chars:,} characters.")
        client_ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "?")) \
            .split(",")[0].strip()
        if not limiter.allow(client_ip):
            raise HTTPException(429, "Hourly limit reached for this address. Try again later or self-host.")
        files = parse_git_diff(body.diff)
        if not files:
            raise HTTPException(422, "No changes found. Paste the output of git diff or a code snippet.")
        started = time.perf_counter()
        result = await reviewer.review(files, context=body.context)
        payload = result.to_dict()
        payload["duration_ms"] = int((time.perf_counter() - started) * 1000)
        payload["files"] = [serialize_file(f) for f in files]
        return payload

    # -------------------------------------------------------------- webhook

    @app.post("/webhook", status_code=202)
    async def webhook(request: Request, background: BackgroundTasks):
        raw = await request.body()
        if not verify_signature(settings.github_webhook_secret, raw, request.headers.get("x-hub-signature-256")):
            raise HTTPException(401, "Invalid webhook signature")
        event = request.headers.get("x-github-event", "")
        payload = json.loads(raw or b"{}")

        if event == "ping":
            return {"ok": True, "message": "pong"}

        if event == "pull_request":
            pr = payload.get("pull_request", {})
            if payload.get("action") not in REVIEW_ACTIONS:
                return {"ok": True, "skipped": f"action {payload.get('action')}"}
            if pr.get("draft"):
                return {"ok": True, "skipped": "draft pull request"}
            background.add_task(run_review, payload["installation"]["id"], payload["repository"], pr["number"])
            return {"ok": True, "queued": pr["number"]}

        if event == "issue_comment" and payload.get("action") == "created":
            issue = payload.get("issue", {})
            text = (payload.get("comment", {}).get("body") or "").strip().lower()
            if "pull_request" in issue and text.startswith(settings.review_trigger_command.lower()):
                background.add_task(run_review, payload["installation"]["id"], payload["repository"],
                                    issue["number"], payload["comment"]["id"])
                return {"ok": True, "queued": issue["number"]}

        return {"ok": True, "skipped": event}

    async def run_review(installation_id: int, repository: dict, number: int, comment_id: int | None = None) -> None:
        repo = repository["full_name"]
        review_id = None
        started = time.perf_counter()
        try:
            gh = await GitHubClient.for_installation(settings.github_app_id, settings.private_key_pem,
                                                     installation_id, settings.github_api_url, github_transport)
            async with gh:
                if comment_id:
                    await gh.react(repo, comment_id, "eyes")
                pr = await gh.get_pull(repo, number)
                head_sha = pr["head"]["sha"]
                review_id = store.start(repo, number, pr.get("title", ""), pr.get("html_url", ""),
                                        pr.get("user", {}).get("login", ""), head_sha,
                                        bool(repository.get("private")))
                check_id = await gh.create_check_run(repo, head_sha)
                config = RepoConfig.from_yaml(await gh.get_file_text(repo, ".margin.yml", head_sha))
                files = await gh.list_pull_files(repo, number)
                context = f"Title: {pr.get('title', '')}\n\n{pr.get('body') or ''}"
                result = await reviewer.review(files, context=context, config=config)
                details = f"{settings.public_base_url.rstrip('/')}/reviews/{review_id}" \
                    if settings.public_base_url and not repository.get("private") else None
                already = await gh.posted_finding_keys(repo, number)
                await gh.post_review(repo, number, head_sha, result, files, details, skip=already)
                if check_id:
                    await gh.complete_check_run(repo, check_id, result, details)
                store.finish(review_id, result, int((time.perf_counter() - started) * 1000))
                log.info("reviewed %s#%s: %s", repo, number, result.counts())
        except Exception as exc:  # noqa: BLE001 - background task must never crash the worker
            log.exception("review of %s#%s failed", repo, number)
            if review_id:
                store.fail(review_id, f"{type(exc).__name__}: {exc}")

    app.state.run_review = run_review

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        if request.url.path.startswith(("/api", "/webhook", "/health")):
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
        return templates.TemplateResponse(request, "error.html",
                                          page_context(request, status=exc.status_code, message=exc.detail),
                                          status_code=exc.status_code)

    return app


def serialize_file(f: FilePatch) -> dict:
    return {
        "path": f.path, "status": f.status, "additions": f.additions, "deletions": f.deletions,
        "hunks": [{"header": h.header, "lines": [vars(l) for l in h.lines]} for h in f.hunks],
    }


class RateLimiter:
    def __init__(self, per_hour: int) -> None:
        self.per_hour = per_hour
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.time()
        q = self.hits[key]
        while q and now - q[0] > 3600:
            q.popleft()
        if len(q) >= self.per_hour:
            return False
        q.append(now)
        return True


app = create_app()
