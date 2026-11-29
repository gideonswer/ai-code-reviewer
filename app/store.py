"""SQLite history of reviews, used by the dashboard."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path

from .models import ReviewResult

SCHEMA = """
CREATE TABLE IF NOT EXISTS reviews (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at   TEXT NOT NULL,
    repo         TEXT NOT NULL,
    pr_number    INTEGER NOT NULL,
    pr_title     TEXT,
    pr_url       TEXT,
    author       TEXT,
    head_sha     TEXT,
    private      INTEGER DEFAULT 0,
    status       TEXT NOT NULL,
    summary      TEXT,
    provider     TEXT,
    model        TEXT,
    files        INTEGER DEFAULT 0,
    critical     INTEGER DEFAULT 0,
    warning      INTEGER DEFAULT 0,
    info         INTEGER DEFAULT 0,
    duration_ms  INTEGER,
    findings     TEXT,
    notes        TEXT,
    error        TEXT
);
CREATE INDEX IF NOT EXISTS reviews_created ON reviews(created_at DESC);
"""


class Store:
    def __init__(self, path: str) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(SCHEMA)

    def start(self, repo: str, pr_number: int, pr_title: str, pr_url: str, author: str, head_sha: str,
              private: bool = False) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO reviews (created_at, repo, pr_number, pr_title, pr_url, author, head_sha, private, status)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'running')",
                (datetime.now(UTC).isoformat(timespec="seconds"), repo, pr_number, pr_title, pr_url,
                 author, head_sha, int(private)),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def finish(self, review_id: int, result: ReviewResult, duration_ms: int) -> None:
        c = result.counts()
        with self._lock:
            self._conn.execute(
                "UPDATE reviews SET status='done', summary=?, provider=?, model=?, files=?, critical=?, warning=?,"
                " info=?, duration_ms=?, findings=?, notes=? WHERE id=?",
                (result.summary, result.provider, result.model, result.files_reviewed, c["critical"], c["warning"],
                 c["info"], duration_ms, json.dumps([f.to_dict() for f in result.findings]),
                 json.dumps(result.notes), review_id),
            )
            self._conn.commit()

    def fail(self, review_id: int, error: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE reviews SET status='failed', error=? WHERE id=?", (error[:2000], review_id))
            self._conn.commit()

    def recent(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, created_at, repo, pr_number, pr_title, pr_url, author, status, files, critical, warning,"
                " info, duration_ms, model, private FROM reviews ORDER BY id DESC LIMIT ?", (limit,),
            ).fetchall()
        return [_public(dict(r)) for r in rows]

    def get(self, review_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM reviews WHERE id=?", (review_id,)).fetchone()
        if row is None:
            return None
        data = _public(dict(row))
        data["findings"] = json.loads(data["findings"] or "[]")
        data["notes"] = json.loads(data["notes"] or "[]")
        return data

    def totals(self) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS reviews, COUNT(DISTINCT repo) AS repos, COALESCE(SUM(critical),0) AS critical,"
                " COALESCE(SUM(warning),0) AS warning, COALESCE(SUM(info),0) AS info FROM reviews WHERE status='done'"
            ).fetchone()
        return dict(row)


def _public(row: dict) -> dict:
    """Never show code or titles from private repositories on the public dashboard."""
    if row.get("private"):
        row.update(repo="Private repository", pr_title=None, pr_url=None, author=None,
                   summary=None, findings=None, head_sha=None)
    return row
