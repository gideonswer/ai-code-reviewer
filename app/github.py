"""GitHub App authentication and the few REST calls the reviewer needs."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time

import httpx
import jwt

from .diff import FilePatch
from .models import Finding, ReviewResult, Severity

log = logging.getLogger(__name__)

API_VERSION = "2022-11-28"
SEVERITY_LABEL = {Severity.CRITICAL: "Critical", Severity.WARNING: "Warning", Severity.INFO: "Note"}


def verify_signature(secret: str, body: bytes, signature_header: str | None) -> bool:
    if not secret or not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def app_jwt(app_id: str, private_key_pem: str) -> str:
    now = int(time.time())
    # Backdate iat by 60s to tolerate clock drift; GitHub allows at most 10 minutes.
    return jwt.encode({"iat": now - 60, "exp": now + 540, "iss": str(app_id)}, private_key_pem, algorithm="RS256")


class GitHubClient:
    def __init__(self, token: str, api_url: str = "https://api.github.com",
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = httpx.AsyncClient(
            base_url=api_url,
            transport=transport,
            timeout=30.0,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": "margin-code-reviewer",
            },
        )

    async def __aenter__(self) -> GitHubClient:
        return self

    async def __aexit__(self, *exc) -> None:
        await self._client.aclose()

    @classmethod
    async def for_installation(cls, app_id: str, private_key_pem: str, installation_id: int,
                               api_url: str = "https://api.github.com",
                               transport: httpx.AsyncBaseTransport | None = None) -> GitHubClient:
        token = app_jwt(app_id, private_key_pem)
        async with httpx.AsyncClient(base_url=api_url, transport=transport, timeout=30.0) as client:
            r = await client.post(
                f"/app/installations/{installation_id}/access_tokens",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                         "X-GitHub-Api-Version": API_VERSION, "User-Agent": "margin-code-reviewer"},
            )
            r.raise_for_status()
        return cls(r.json()["token"], api_url, transport)

    async def get_pull(self, repo: str, number: int) -> dict:
        r = await self._client.get(f"/repos/{repo}/pulls/{number}")
        r.raise_for_status()
        return r.json()

    async def list_pull_files(self, repo: str, number: int, limit: int = 300) -> list[FilePatch]:
        files: list[FilePatch] = []
        page = 1
        while len(files) < limit:
            r = await self._client.get(f"/repos/{repo}/pulls/{number}/files", params={"per_page": 100, "page": page})
            r.raise_for_status()
            batch = r.json()
            for item in batch:
                patch = item.get("patch")
                if not patch:  # binary or too large for the API to diff
                    continue
                files.append(FilePatch(path=item["filename"], patch=patch, status=item.get("status", "modified")))
            if len(batch) < 100:
                break
            page += 1
        return files

    async def get_file_text(self, repo: str, path: str, ref: str) -> str | None:
        r = await self._client.get(f"/repos/{repo}/contents/{path}", params={"ref": ref})
        if r.status_code == 404:
            return None
        r.raise_for_status()
        data = r.json()
        if data.get("encoding") == "base64":
            return base64.b64decode(data["content"]).decode("utf-8", errors="replace")
        return None

    async def create_check_run(self, repo: str, head_sha: str) -> int | None:
        r = await self._client.post(f"/repos/{repo}/check-runs", json={
            "name": "Margin review", "head_sha": head_sha, "status": "in_progress",
        })
        if r.status_code >= 400:
            log.info("check run not created (%s); is the Checks permission granted?", r.status_code)
            return None
        return r.json()["id"]

    async def complete_check_run(self, repo: str, check_id: int, result: ReviewResult, details_url: str | None) -> None:
        counts = result.counts()
        conclusion = "failure" if counts["critical"] else "neutral" if result.findings else "success"
        title = (f"{counts['critical']} critical, {counts['warning']} warnings, {counts['info']} notes"
                 if result.findings else "No issues found")
        payload = {
            "status": "completed", "conclusion": conclusion,
            "output": {"title": title, "summary": result.summary[:65_000]},
        }
        if details_url:
            payload["details_url"] = details_url
        await self._client.patch(f"/repos/{repo}/check-runs/{check_id}", json=payload)

    async def post_review(self, repo: str, number: int, head_sha: str, result: ReviewResult,
                          files: list[FilePatch], details_url: str | None = None) -> None:
        commentable = {f.path: f.commentable_lines for f in files}
        inline = [f for f in result.findings if f.line in commentable.get(f.path, set())]
        loose = [f for f in result.findings if f not in inline]
        body = render_review_body(result, loose, details_url)
        payload = {
            "commit_id": head_sha, "event": "COMMENT", "body": body,
            "comments": [{"path": f.path, "line": f.line, "side": "RIGHT", "body": render_comment(f)} for f in inline],
        }
        r = await self._client.post(f"/repos/{repo}/pulls/{number}/reviews", json=payload)
        if r.status_code == 422 and inline:
            # A line moved under us (force-push between fetch and post). Fall back to one summary comment.
            log.warning("inline review rejected, posting summary only: %s", r.text[:300])
            payload["comments"] = []
            payload["body"] = render_review_body(result, result.findings, details_url)
            r = await self._client.post(f"/repos/{repo}/pulls/{number}/reviews", json=payload)
        r.raise_for_status()

    async def react(self, repo: str, comment_id: int, content: str = "eyes") -> None:
        await self._client.post(f"/repos/{repo}/issues/comments/{comment_id}/reactions", json={"content": content})


def render_comment(f: Finding) -> str:
    source = "rule `" + f.rule_id + "`" if f.rule_id else "model review"
    parts = [f"**{SEVERITY_LABEL[f.severity]}: {f.title}**", "", f.body]
    if f.suggestion:
        parts += ["", "```suggestion", f.suggestion, "```"]
    parts += ["", f"<sub>{f.category} | {source}</sub>"]
    return "\n".join(parts)


def render_review_body(result: ReviewResult, extra: list[Finding], details_url: str | None) -> str:
    counts = result.counts()
    lines = ["### Margin review", "", result.summary, ""]
    if result.findings:
        lines += [
            "| Critical | Warnings | Notes |",
            "|---:|---:|---:|",
            f"| {counts['critical']} | {counts['warning']} | {counts['info']} |",
        ]
    if extra:
        lines += ["", "**Findings outside the changed lines**", ""]
        lines += [f"- `{f.path}:{f.line}` {SEVERITY_LABEL[f.severity]}: {f.title}" for f in extra]
    if result.notes:
        lines += ["", *[f"> {n}" for n in result.notes]]
    meta = f"Reviewed {result.files_reviewed} file(s)"
    if result.model:
        meta += f" with {result.model}"
    if details_url:
        meta += f" | [Open in dashboard]({details_url})"
    lines += ["", f"<sub>{meta}. Comment `/margin review` to run again.</sub>"]
    return "\n".join(lines)
