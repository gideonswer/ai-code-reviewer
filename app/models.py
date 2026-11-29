"""Shared data types."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum


class Severity(StrEnum):
    CRITICAL = "critical"
    WARNING = "warning"
    INFO = "info"

    @property
    def rank(self) -> int:
        return {"critical": 0, "warning": 1, "info": 2}[self.value]

    @classmethod
    def parse(cls, value: str | None) -> Severity:
        value = (value or "").strip().lower()
        aliases = {"high": "critical", "error": "critical", "medium": "warning", "low": "info", "nit": "info"}
        value = aliases.get(value, value)
        try:
            return cls(value)
        except ValueError:
            return cls.INFO


CATEGORIES = ("bug", "security", "performance", "style", "maintainability")


@dataclass
class Finding:
    path: str
    line: int
    severity: Severity
    category: str
    title: str
    body: str
    source: str = "model"  # "model" or "rule"
    rule_id: str | None = None
    suggestion: str | None = None

    def to_dict(self) -> dict:
        data = asdict(self)
        data["severity"] = self.severity.value
        return data


@dataclass
class ReviewResult:
    summary: str
    findings: list[Finding] = field(default_factory=list)
    provider: str | None = None
    model: str | None = None
    files_reviewed: int = 0
    notes: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        out = {s.value: 0 for s in Severity}
        for f in self.findings:
            out[f.severity.value] += 1
        return out

    def to_dict(self) -> dict:
        return {
            "summary": self.summary,
            "findings": [f.to_dict() for f in self.findings],
            "provider": self.provider,
            "model": self.model,
            "files_reviewed": self.files_reviewed,
            "counts": self.counts(),
            "notes": self.notes,
        }
