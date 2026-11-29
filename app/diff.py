"""Unified diff parsing.

GitHub's "list pull request files" endpoint returns one ``patch`` per file that
contains only hunks. The playground accepts a full ``git diff`` with headers.
Both end up as :class:`FilePatch` objects that know which new-file line numbers
can carry an inline review comment.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


@dataclass
class DiffLine:
    kind: str  # "+", "-", " "
    text: str
    old_no: int | None
    new_no: int | None


@dataclass
class Hunk:
    header: str
    lines: list[DiffLine] = field(default_factory=list)


@dataclass
class FilePatch:
    path: str
    patch: str
    status: str = "modified"
    hunks: list[Hunk] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.hunks:
            self.hunks = parse_hunks(self.patch)

    @property
    def added_lines(self) -> dict[int, str]:
        return {l.new_no: l.text for h in self.hunks for l in h.lines if l.kind == "+" and l.new_no}

    @property
    def commentable_lines(self) -> set[int]:
        """Lines on the RIGHT side of the diff that GitHub accepts comments on."""
        return {l.new_no for h in self.hunks for l in h.lines if l.kind in "+ " and l.new_no}

    @property
    def additions(self) -> int:
        return sum(1 for h in self.hunks for l in h.lines if l.kind == "+")

    @property
    def deletions(self) -> int:
        return sum(1 for h in self.hunks for l in h.lines if l.kind == "-")

    def nearest_added_line(self, line: int, max_distance: int = 3) -> int | None:
        added = self.added_lines
        if line in added:
            return line
        candidates = [n for n in added if abs(n - line) <= max_distance]
        return min(candidates, key=lambda n: abs(n - line)) if candidates else None

    def numbered(self) -> str:
        """Render the patch with new-file line numbers, for the model prompt."""
        out: list[str] = []
        for hunk in self.hunks:
            out.append(hunk.header)
            for l in hunk.lines:
                num = f"{l.new_no:>5}" if l.new_no else "     "
                out.append(f"{l.kind}{num} | {l.text}")
        return "\n".join(out)


def parse_hunks(patch: str) -> list[Hunk]:
    hunks: list[Hunk] = []
    current: Hunk | None = None
    old_no = new_no = 0
    for raw in patch.splitlines():
        m = HUNK_RE.match(raw)
        if m:
            old_no, new_no = int(m.group(1)), int(m.group(3))
            current = Hunk(header=raw)
            hunks.append(current)
            continue
        if current is None or raw.startswith("\\ No newline"):
            continue
        kind, text = (raw[:1] or " "), raw[1:]
        if kind == "+":
            current.lines.append(DiffLine("+", text, None, new_no))
            new_no += 1
        elif kind == "-":
            current.lines.append(DiffLine("-", text, old_no, None))
            old_no += 1
        elif kind == " ":
            current.lines.append(DiffLine(" ", text, old_no, new_no))
            old_no += 1
            new_no += 1
    return hunks


def parse_git_diff(text: str) -> list[FilePatch]:
    """Split a multi-file ``git diff`` into per-file patches.

    Text with no diff markers at all is treated as a brand-new file, so people
    can paste a plain snippet into the playground.
    """
    text = text.replace("\r\n", "\n")
    if "@@" not in text:
        return [snippet_as_patch(text)]

    files: list[FilePatch] = []
    path: str | None = None
    status = "modified"
    body: list[str] = []

    def flush() -> None:
        if path and body:
            files.append(FilePatch(path=path, patch="\n".join(body), status=status))

    for raw in text.split("\n"):
        if raw.startswith("diff --git "):
            flush()
            parts = raw.split(" b/", 1)
            path = parts[1].strip() if len(parts) == 2 else None
            status, body = "modified", []
        elif raw.startswith("+++ "):
            target = raw[4:].strip()
            if target != "/dev/null":
                path = target[2:] if target.startswith("b/") else target
        elif raw.startswith("--- "):
            if raw[4:].strip() == "/dev/null":
                status = "added"
        elif raw.startswith("new file mode"):
            status = "added"
        elif raw.startswith(("index ", "similarity ", "rename ", "deleted file", "old mode", "new mode")):
            continue
        elif raw.startswith("@@") or body:
            if path is None:
                path = "snippet"
            body.append(raw)
    flush()
    return files


def snippet_as_patch(code: str, path: str | None = None) -> FilePatch:
    lines = code.rstrip("\n").split("\n")
    path = path or _guess_snippet_name(code)
    patch = f"@@ -0,0 +1,{len(lines)} @@\n" + "\n".join("+" + l for l in lines)
    return FilePatch(path=path, patch=patch, status="added")


def _guess_snippet_name(code: str) -> str:
    if re.search(r"^\s*(def |import |from \w+ import|class \w+:)", code, re.M):
        return "snippet.py"
    if re.search(r"\b(const|let|function|=>|require\(|import .* from ')", code):
        return "snippet.js"
    if re.search(r"^\s*package \w+|func \w+\(", code, re.M):
        return "snippet.go"
    return "snippet.txt"
