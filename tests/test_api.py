import hashlib
import hmac
import json

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.config import Settings
from app.diff import parse_git_diff
from app.llm import ModelRouter
from app.main import create_app
from app.store import Store

from .conftest import EXAMPLE_DIFF, FakeProvider

SECRET = "test-secret"


def private_key() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()


def sign(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


class FakeGitHub:
    """Minimal GitHub REST API for one pull request."""

    def __init__(self, private_repo=False):
        self.requests: list[httpx.Request] = []
        self.review_payload = None
        self.check_update = None
        self.private_repo = private_repo
        self.reject_inline = False
        self.existing_comments: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path, method = request.url.path, request.method
        if path == "/app/installations/7/access_tokens":
            assert request.headers["authorization"].startswith("Bearer ey")
            return httpx.Response(201, json={"token": "ghs_installation"})
        assert request.headers.get("authorization") == "Bearer ghs_installation"
        if path == "/repos/acme/shop/pulls/5" and method == "GET":
            return httpx.Response(200, json={"number": 5, "title": "Refunds", "body": "Adds refunds",
                                              "html_url": "https://github.com/acme/shop/pull/5",
                                              "user": {"login": "dev"}, "head": {"sha": "abc123"}})
        if path == "/repos/acme/shop/pulls/5/files":
            files = [{"filename": f.path, "status": f.status, "patch": f.patch} for f in parse_git_diff(EXAMPLE_DIFF)]
            files.append({"filename": "logo.png", "status": "added"})  # binary, no patch
            return httpx.Response(200, json=files)
        if path == "/repos/acme/shop/pulls/5/comments":
            return httpx.Response(200, json=self.existing_comments)
        if path == "/repos/acme/shop/contents/.margin.yml":
            return httpx.Response(404, json={"message": "Not Found"})
        if path == "/repos/acme/shop/check-runs" and method == "POST":
            return httpx.Response(201, json={"id": 99})
        if path == "/repos/acme/shop/check-runs/99":
            self.check_update = json.loads(request.content)
            return httpx.Response(200, json={})
        if path == "/repos/acme/shop/pulls/5/reviews":
            payload = json.loads(request.content)
            if self.reject_inline and payload["comments"]:
                return httpx.Response(422, json={"message": "line must be part of the diff"})
            self.review_payload = payload
            return httpx.Response(200, json={"id": 1})
        if path.endswith("/reactions"):
            return httpx.Response(201, json={})
        return httpx.Response(404, json={"path": path})


@pytest.fixture
def setup():
    def make(provider=None, **settings_kw):
        gh = FakeGitHub(**{k: settings_kw.pop(k) for k in list(settings_kw) if k == "private_repo"})
        settings = Settings(_env_file=None, github_app_id="1", github_private_key=private_key(),
                            github_webhook_secret=SECRET, database_path=":memory:",
                            public_base_url="https://margin.example", **settings_kw)
        store = Store(":memory:")
        app = create_app(settings, ModelRouter([provider] if provider else []), store,
                         github_transport=httpx.MockTransport(gh.handler))
        return TestClient(app), gh, store
    return make


def post_event(client, event, payload):
    body = json.dumps(payload).encode()
    return client.post("/webhook", content=body,
                       headers={"x-github-event": event, "x-hub-signature-256": sign(body),
                                "content-type": "application/json"})


def pr_event(action="opened", draft=False, private=False):
    return {"action": action, "installation": {"id": 7},
            "repository": {"full_name": "acme/shop", "private": private},
            "pull_request": {"number": 5, "draft": draft}}


def test_rejects_bad_signature(setup):
    client, _, _ = setup()
    r = client.post("/webhook", content=b"{}", headers={"x-github-event": "ping", "x-hub-signature-256": "sha256=bad"})
    assert r.status_code == 401


def test_ping(setup):
    client, _, _ = setup()
    assert post_event(client, "ping", {"zen": "hi"}).json()["message"] == "pong"


def test_pull_request_is_reviewed_end_to_end(setup):
    provider = FakeProvider({"summary": "Refund errors are swallowed.", "comments": [
        {"path": "billing/refunds.py", "line": 32, "severity": "critical", "category": "bug",
         "title": "Failure returns None", "body": "Re-raise the error."}]})
    client, gh, store = setup(provider)
    r = post_event(client, "pull_request", pr_event())
    assert r.status_code == 202 and r.json()["queued"] == 5

    review = gh.review_payload
    assert review["commit_id"] == "abc123" and review["event"] == "COMMENT"
    assert "Refund errors are swallowed." in review["body"]
    paths_lines = {(c["path"], c["line"]) for c in review["comments"]}
    assert ("billing/refunds.py", 8) in paths_lines       # rule: Stripe key
    assert ("billing/refunds.py", 32) in paths_lines      # model comment
    assert all(c["side"] == "RIGHT" for c in review["comments"])
    assert "https://margin.example/reviews/1" in review["body"]

    assert gh.check_update["conclusion"] == "failure"
    saved = store.get(1)
    assert saved["status"] == "done" and saved["critical"] >= 2 and saved["model"] == "fake-model"


def test_drafts_and_other_actions_are_skipped(setup):
    client, gh, _ = setup()
    assert "draft" in post_event(client, "pull_request", pr_event(draft=True)).json()["skipped"]
    assert "closed" in post_event(client, "pull_request", pr_event(action="closed")).json()["skipped"]
    assert gh.requests == []


def test_comment_command_triggers_review(setup):
    client, gh, _ = setup()
    payload = {"action": "created", "installation": {"id": 7}, "repository": {"full_name": "acme/shop"},
               "issue": {"number": 5, "pull_request": {}}, "comment": {"id": 3, "body": "/margin review please"}}
    assert post_event(client, "issue_comment", payload).json()["queued"] == 5
    assert gh.review_payload is not None
    assert any(r.url.path.endswith("/comments/3/reactions") for r in gh.requests)


def test_inline_rejection_falls_back_to_summary(setup):
    client, gh, _ = setup()
    gh.reject_inline = True
    post_event(client, "pull_request", pr_event())
    assert gh.review_payload["comments"] == []
    assert "billing/refunds.py:8" in gh.review_payload["body"]


def test_private_repos_are_hidden_on_dashboard(setup):
    client, gh, store = setup()
    post_event(client, "pull_request", pr_event(private=True))
    row = store.recent()[0]
    assert row["repo"] == "Private repository" and row["pr_title"] is None
    assert "margin.example" not in gh.review_payload["body"]
    assert "Refunds" not in client.get("/").text


def test_playground_reviews_a_diff(setup):
    client, _, _ = setup(FakeProvider({"summary": "Two risky changes.", "comments": []}))
    r = client.post("/api/review", json={"diff": EXAMPLE_DIFF})
    data = r.json()
    assert r.status_code == 200
    assert data["summary"] == "Two risky changes."
    assert data["counts"]["critical"] >= 2
    assert data["files"][0]["path"] == "billing/refunds.py"


def test_playground_limits(setup):
    client, _, _ = setup(playground_max_chars=50, playground_requests_per_hour=1)
    assert client.post("/api/review", json={"diff": "x" * 51}).status_code == 413
    assert client.post("/api/review", json={"diff": "x = 1"}).status_code == 200
    assert client.post("/api/review", json={"diff": "x = 1"}).status_code == 429


def test_pages_render(setup):
    client, _, _ = setup()
    post_event(client, "pull_request", pr_event())
    home = client.get("/")
    assert home.status_code == 200 and "Every pull request" in home.text and "acme/shop" in home.text
    assert client.get("/reviews/1").status_code == 200
    missing = client.get("/reviews/404")
    assert missing.status_code == 404 and "dashboard" in missing.text
    assert client.get("/health").json()["github_app"] is True


def test_rerun_does_not_repeat_comments(setup):
    client, gh, _ = setup()
    post_event(client, "pull_request", pr_event())
    first = gh.review_payload["comments"]
    assert first
    # GitHub now holds the bot's comments from the first run.
    gh.existing_comments = [
        {"path": c["path"], "line": c["line"], "body": c["body"], "user": {"type": "Bot"}} for c in first
    ] + [{"path": "billing/refunds.py", "line": 8, "body": "**Critical: something a human wrote**",
          "user": {"type": "User"}}]
    post_event(client, "pull_request", pr_event(action="synchronize"))
    assert gh.review_payload["comments"] == []
    assert "No new findings" in gh.review_payload["body"]


def test_rerun_posts_only_new_findings(setup):
    client, gh, _ = setup()
    post_event(client, "pull_request", pr_event())
    keep = gh.review_payload["comments"][1:]  # pretend the first comment was never posted
    gh.existing_comments = [{"path": c["path"], "line": c["line"], "body": c["body"], "user": {"type": "Bot"}}
                            for c in keep]
    post_event(client, "pull_request", pr_event(action="synchronize"))
    assert len(gh.review_payload["comments"]) == 1
    assert "1 new finding(s) below" in gh.review_payload["body"]
