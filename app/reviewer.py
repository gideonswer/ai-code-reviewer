"""Turns a set of file patches into a list of review findings."""

from __future__ import annotations

import fnmatch
import logging
import re
import textwrap
from dataclasses import dataclass, field

import yaml

from .diff import FilePatch
from .llm import ModelRouter, ProviderError
from .models import CATEGORIES, Finding, ReviewResult, Severity
from .rules import mask_secrets, run_rules

log = logging.getLogger(__name__)

DEFAULT_IGNORE = [
    "*.lock", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock", "Cargo.lock",
    "*.min.js", "*.min.css", "*.map", "*.svg", "*.png", "*.jpg", "*.jpeg", "*.gif", "*.ico", "*.pdf",
    "dist/*", "build/*", "vendor/*", "node_modules/*",
]

SYSTEM_PROMPT = """You are a senior software engineer reviewing a pull request.
You comment only where a change is likely to cause a real problem: a bug, a security
issue, a performance trap, or code that will clearly be hard to maintain. You do not
praise, restate what the code does, or comment on formatting a formatter would fix.

Each file is shown as a diff. Every line starts with a marker and the line number in
the new file:
  "+  42 | code"  an added line (you may comment on it)
  "   43 | code"  unchanged context (do not comment on it)
  "-     | code"  a removed line (do not comment on it)

Reply with a single JSON object and nothing else:
{
  "summary": "Two or three sentences for the author on what the change does and its main risks.",
  "comments": [
    {
      "path": "exact file path as shown",
      "line": 42,
      "severity": "critical | warning | info",
      "category": "bug | security | performance | style | maintainability",
      "title": "Short statement of the problem, under 70 characters",
      "body": "Why it is a problem and how to fix it. Plain sentences, Markdown allowed.",
      "suggestion": "Optional replacement for that single line only, or null"
    }
  ]
}

Severity: critical = will break or is exploitable; warning = likely bug or risky
pattern; info = worthwhile improvement. Use only line numbers of added lines.
If nothing needs a comment, return an empty comments list."""


@dataclass
class RepoConfig:
    ignore: list[str] = field(default_factory=list)
    min_severity: Severity = Severity.INFO
    max_comments: int | None = None
    rules: bool = True
    model: bool = True
    instructions: str = ""

    @classmethod
    def from_yaml(cls, text: str | None) -> RepoConfig:
        if not text:
            return cls()
        try:
            data = yaml.safe_load(text) or {}
        except yaml.YAMLError:
            log.warning("could not parse .margin.yml, using defaults")
            return cls()
        if not isinstance(data, dict):
            return cls()
        return cls(
            ignore=[str(p) for p in data.get("ignore", []) or []],
            min_severity=Severity.parse(data.get("min_severity", "info")),
            max_comments=int(data["max_comments"]) if data.get("max_comments") else None,
            rules=bool(data.get("rules", True)),
            model=bool(data.get("model", True)),
            instructions=str(data.get("instructions", "") or "")[:2000],
        )


def align_suggestion(suggestion: object, original_line: str) -> str | None:
    """Indent a suggested replacement to match the line it replaces.

    Models get indentation wrong in two common ways, and both break the
    one-click "Apply suggestion" button:

    * every line is written relative to column 0, so the whole block needs
      shifting to the original line's indentation;
    * only the first line loses its indentation (it was copied without the
      leading spaces) while the following lines are already correct.
    """
    if not isinstance(suggestion, str) or not suggestion.strip():
        return None
    lines = suggestion.replace("\r\n", "\n").strip("\n").expandtabs(4).split("\n")
    indent = original_line[: len(original_line) - len(original_line.lstrip())]

    def width(line: str) -> int:
        return len(line) - len(line.lstrip())

    rest = [l for l in lines[1:] if l.strip()]
    if rest and width(lines[0]) < len(indent) and min(width(l) for l in rest) >= len(indent):
        # Only the first line lost its indentation; the others are already in place.
        return "\n".join([indent + lines[0].lstrip()] + [l if l.strip() else "" for l in lines[1:]])

    body = textwrap.dedent("\n".join(lines)).split("\n")
    return "\n".join(indent + l if l.strip() else "" for l in body)


_INTERNAL_PHRASES = re.compile(
    r"\s+\b(beyond|besides|in addition to|apart from|other than)\s+(the\s+)?"
    r"(already[- ]reported|previously reported|reported|flagged|automated)\s+(problems|issues|findings|checks)\b",
    re.I,
)


def clean_summary(text: str) -> str:
    """Remove references to the rule pass that only make sense inside Margin."""
    text = _INTERNAL_PHRASES.sub("", text.strip())
    return re.sub(r"\s{2,}", " ", text).strip()


def is_ignored(path: str, patterns: list[str]) -> bool:
    name = path.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(path, p) or fnmatch.fnmatch(name, p) for p in patterns)


def batch_files(files: list[FilePatch], max_chars: int) -> list[list[FilePatch]]:
    batches: list[list[FilePatch]] = []
    current: list[FilePatch] = []
    size = 0
    for fp in files:
        length = len(fp.numbered())
        if current and size + length > max_chars:
            batches.append(current)
            current, size = [], 0
        current.append(fp)
        size += length
    if current:
        batches.append(current)
    return batches


def build_prompt(files: list[FilePatch], context: str, instructions: str,
                 already_found: list[Finding] | None = None) -> str:
    parts = []
    if context:
        parts.append(f"Pull request context:\n{context.strip()[:3000]}")
    if instructions:
        parts.append(f"Repository review guidelines from the maintainers:\n{instructions.strip()}")
    if already_found:
        listed = "\n".join(f"- {f.path}:{f.line} {f.title}" for f in already_found)
        parts.append("Automated checks already flagged these lines. Do not add comments for them; "
                     "look for other problems. Your summary may cover them, but describe the change "
                     "as a whole and never refer to automated checks or to issues being already reported:"
                     f"\n{listed}")
    for fp in files:
        text = fp.numbered()
        parts.append(f"File: {fp.path} ({fp.status})\n```diff\n{mask_secrets(text)}\n```")
    return "\n\n".join(parts)


class Reviewer:
    def __init__(self, router: ModelRouter, max_chars_per_batch: int = 24_000, max_comments: int = 25,
                 max_files: int = 40) -> None:
        self.router = router
        self.max_chars = max_chars_per_batch
        self.max_comments = max_comments
        self.max_files = max_files

    async def review(self, files: list[FilePatch], context: str = "", config: RepoConfig | None = None) -> ReviewResult:
        config = config or RepoConfig()
        notes: list[str] = []
        patterns = DEFAULT_IGNORE + config.ignore
        reviewable = [f for f in files if f.status != "removed" and f.hunks and not is_ignored(f.path, patterns)]
        skipped = len(files) - len(reviewable)
        if skipped:
            notes.append(f"Skipped {skipped} file(s): removed, binary, generated or ignored.")
        if len(reviewable) > self.max_files:
            notes.append(f"Reviewed the first {self.max_files} of {len(reviewable)} files.")
            reviewable = reviewable[: self.max_files]

        findings: list[Finding] = run_rules(reviewable) if config.rules else []
        summaries: list[str] = []
        provider = model = None

        if config.model and self.router.enabled and reviewable:
            by_path = {f.path: f for f in reviewable}
            for batch in batch_files(reviewable, self.max_chars):
                try:
                    paths = {f.path for f in batch}
                    known = [f for f in findings if f.path in paths]
                    completion = await self.router.complete_json(
                        SYSTEM_PROMPT, build_prompt(batch, context, config.instructions, known)
                    )
                except ProviderError as exc:
                    log.error("model review failed: %s", exc)
                    notes.append("The language model was unavailable, so only rule-based checks ran.")
                    break
                provider, model = completion.provider, completion.model
                if completion.data.get("summary"):
                    summaries.append(clean_summary(str(completion.data["summary"])))
                findings.extend(self._parse_comments(completion.data.get("comments") or [], by_path))
        elif config.model and not self.router.enabled:
            notes.append("No model key is configured, so only rule-based checks ran.")

        findings = [f for f in self._dedupe(findings) if f.severity.rank <= config.min_severity.rank]
        findings.sort(key=lambda f: (f.severity.rank, f.path, f.line))
        limit = config.max_comments or self.max_comments
        if len(findings) > limit:
            notes.append(f"Showing the {limit} most important of {len(findings)} findings.")
            findings = findings[:limit]

        summary = " ".join(summaries) or self._fallback_summary(findings, len(reviewable))
        return ReviewResult(summary=summary, findings=findings, provider=provider, model=model,
                            files_reviewed=len(reviewable), notes=notes)

    @staticmethod
    def _parse_comments(raw: list, by_path: dict[str, FilePatch]) -> list[Finding]:
        out: list[Finding] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path", "")).strip().removeprefix("./")
            fp = by_path.get(path) or next((f for p, f in by_path.items() if p.endswith(path) and path), None)
            if fp is None:
                continue
            try:
                requested = int(item.get("line", 0))
            except (TypeError, ValueError):
                continue
            line = fp.nearest_added_line(requested)
            if line is None:
                continue
            title = str(item.get("title", "")).strip()[:120]
            body = str(item.get("body", "")).strip()
            if not (title or body):
                continue
            category = str(item.get("category", "maintainability")).lower()
            suggestion = None
            if line == requested:  # a suggestion only makes sense on the exact line it was written for
                suggestion = align_suggestion(item.get("suggestion"), fp.added_lines[line])
            out.append(Finding(
                path=fp.path, line=line, severity=Severity.parse(item.get("severity")),
                category=category if category in CATEGORIES else "maintainability",
                title=title or body.split(".")[0][:70], body=body,
                suggestion=suggestion,
            ))
        return out

    @staticmethod
    def _dedupe(findings: list[Finding]) -> list[Finding]:
        """Rules win over the model: a model note on a line a rule already flagged is dropped.
        The prompt also lists rule findings so the model does not repeat them elsewhere."""
        rules = [f for f in findings if f.source == "rule"]
        rule_lines = {(f.path, f.line) for f in rules}
        kept: list[Finding] = list(rules)
        seen: set[tuple[str, int, str]] = set()
        for f in findings:
            if f.source == "rule":
                continue
            if (f.path, f.line) in rule_lines:
                continue
            key = (f.path, f.line, f.title.lower())
            if key not in seen:
                seen.add(key)
                kept.append(f)
        return kept

    @staticmethod
    def _fallback_summary(findings: list[Finding], file_count: int) -> str:
        if not file_count:
            return "There were no reviewable changes in this pull request."
        if not findings:
            return f"Reviewed {file_count} file(s) and found nothing that needs a comment."
        critical = sum(1 for f in findings if f.severity is Severity.CRITICAL)
        lead = f"{critical} critical issue(s) need attention before merging. " if critical else ""
        return f"{lead}Reviewed {file_count} file(s) and left {len(findings)} comment(s)."
