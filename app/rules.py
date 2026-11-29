"""Deterministic checks that run on every added line before the model sees it.

Rules are cheap, never hallucinate and keep working when no model key is set,
so secrets and well-known dangerous calls are always caught.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from .diff import FilePatch
from .models import Finding, Severity

PY = {".py"}
JS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
ANY: set[str] = set()


@dataclass(frozen=True)
class Rule:
    id: str
    pattern: re.Pattern[str]
    severity: Severity
    category: str
    title: str
    body: str
    extensions: frozenset[str] = frozenset()
    secret: bool = False

    def applies_to(self, path: str) -> bool:
        return not self.extensions or PurePosixPath(path).suffix.lower() in self.extensions


def _r(id, pattern, severity, category, title, body, ext=ANY, secret=False, flags=0) -> Rule:
    return Rule(id, re.compile(pattern, flags), severity, category, title, body, frozenset(ext), secret)


RULES: list[Rule] = [
    # Secrets
    _r("secret.aws-key", r"\bAKIA[0-9A-Z]{16}\b", Severity.CRITICAL, "security",
       "AWS access key committed",
       "This looks like an AWS access key ID. Revoke it in IAM, then load it from the environment or a secrets manager.",
       secret=True),
    _r("secret.github-token", r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})\b", Severity.CRITICAL,
       "security", "GitHub token committed",
       "A GitHub token in source control can be used by anyone who reads the repo. Revoke it and use an Actions secret or environment variable.",
       secret=True),
    _r("secret.private-key", r"-----BEGIN (RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----", Severity.CRITICAL,
       "security", "Private key committed",
       "Private keys should never be in the repository. Rotate the key pair and store it outside version control.",
       secret=True),
    _r("secret.slack-token", r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b", Severity.CRITICAL, "security",
       "Slack token committed", "Revoke this Slack token and read it from configuration instead.", secret=True),
    _r("secret.stripe-key", r"\b(sk|rk)_live_[0-9A-Za-z]{16,}\b", Severity.CRITICAL, "security",
       "Stripe live key committed",
       "Live Stripe keys can move real money. Roll the key in the Stripe dashboard and load it from the environment.",
       secret=True),
    _r("secret.google-key", r"\bAIza[0-9A-Za-z_\-]{35}\b", Severity.CRITICAL, "security",
       "Google API key committed", "Restrict or rotate this key in Google Cloud and load it from the environment.",
       secret=True),
    _r("secret.assignment",
       r"""(?i)\b[\w-]*(password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token)\w*\b\s*[:=]\s*["'][^"'\s]{8,}["']""",
       Severity.CRITICAL, "security", "Hard-coded credential",
       "A credential is assigned as a string literal. Read it from an environment variable or a secrets store so it can be rotated without a code change.",
       secret=True),

    # Injection and unsafe execution
    _r("py.sql-format", r"""\.execute(many)?\(\s*(f["']|["'][^"']*["']\s*(%|\+|\.format))""", Severity.CRITICAL,
       "security", "SQL built from string formatting",
       "Values are interpolated into the SQL text, which allows SQL injection. Pass them as query parameters, for example `cursor.execute(\"... WHERE id = %s\", (user_id,))`.",
       PY),
    _r("js.sql-template", r"""\.(query|execute|raw)\(\s*`[^`]*\$\{""", Severity.CRITICAL, "security",
       "SQL built from a template literal",
       "Interpolating values into SQL allows injection. Use placeholders and pass the values separately.", JS),
    _r("py.eval", r"(?<![\w.])(eval|exec)\(", Severity.CRITICAL, "security", "eval or exec on dynamic input",
       "`eval`/`exec` run arbitrary code. Use `ast.literal_eval`, `json.loads` or an explicit dispatch table instead.", PY),
    _r("js.eval", r"(?<![\w.])(eval\(|new Function\()", Severity.CRITICAL, "security", "eval on dynamic input",
       "Evaluating strings as code lets an attacker run their own JavaScript. Parse the data instead.", JS),
    _r("py.shell-true", r"subprocess\.\w+\([^)]*shell\s*=\s*True", Severity.WARNING, "security",
       "Subprocess started with shell=True",
       "With `shell=True`, any user-controlled part of the command can inject extra shell commands. Pass an argument list and drop `shell=True`.",
       PY),
    _r("py.os-system", r"\bos\.(system|popen)\(", Severity.WARNING, "security", "Command run through the shell",
       "`os.system` passes the string to a shell. Prefer `subprocess.run([...], check=True)` with an argument list.", PY),
    _r("py.pickle", r"\bpickle\.loads?\(", Severity.WARNING, "security", "Unpickling data",
       "Unpickling untrusted bytes can execute code. Use JSON or another data-only format for anything that crosses a trust boundary.", PY),
    _r("py.yaml-load", r"\byaml\.load\((?![^)]*Loader\s*=\s*yaml\.(Safe|CSafe)Loader)", Severity.WARNING, "security",
       "yaml.load without a safe loader", "Use `yaml.safe_load` so YAML tags cannot construct arbitrary objects.", PY),
    _r("py.verify-false", r"verify\s*=\s*False", Severity.WARNING, "security", "TLS verification disabled",
       "Turning off certificate checks exposes the request to man-in-the-middle attacks. Fix the CA bundle instead.", PY),
    _r("py.weak-hash", r"\bhashlib\.(md5|sha1)\(", Severity.WARNING, "security", "Weak hash function",
       "MD5 and SHA-1 are unsuitable for passwords or signatures. Use `hashlib.sha256` for integrity, or `bcrypt`/`argon2` for passwords.", PY),
    _r("py.flask-debug", r"\.run\([^)]*debug\s*=\s*True", Severity.WARNING, "security", "Debug server enabled",
       "Flask's debugger allows remote code execution if exposed. Drive debug mode from an environment variable.", PY),
    _r("js.inner-html", r"\.innerHTML\s*=(?!=)|dangerouslySetInnerHTML", Severity.WARNING, "security",
       "Raw HTML injected into the page",
       "Setting HTML from data can lead to cross-site scripting. Use `textContent`, or sanitise the HTML first.", JS),

    # Correctness and maintainability
    _r("py.bare-except", r"^\s*except\s*:", Severity.WARNING, "bug", "Bare except",
       "A bare `except:` also catches `KeyboardInterrupt` and `SystemExit` and hides real errors. Catch the specific exception you expect.", PY),
    _r("py.mutable-default", r"def \w+\([^)]*=\s*(\[\]|\{\}|set\(\))", Severity.WARNING, "bug",
       "Mutable default argument",
       "Default values are created once and shared between calls. Use `None` and create the list or dict inside the function.", PY),
    _r("py.none-compare", r"[!=]=\s*None\b", Severity.INFO, "style", "Comparison to None with ==",
       "Use `is None` / `is not None`; `==` can be overridden by `__eq__`.", PY),
    _r("js.loose-equality", r"[^=!<>]==[^=]", Severity.INFO, "style", "Loose equality",
       "`==` performs type coercion. Use `===` unless the coercion is intended.", JS),
    _r("js.console-log", r"\bconsole\.log\(", Severity.INFO, "maintainability", "console.log left in",
       "Remove debugging output or route it through the project's logger.", JS),
]


def _mask(match: re.Match[str]) -> str:
    """Hide the secret value but keep the variable name, so the model still sees what is defined."""
    text = match.group(0)
    quoted = re.search(r"""(["'])(.*?)\1""", text)
    if quoted:
        value = quoted.group(2)
        hidden = value[:2] + "*" * max(4, len(value) - 2)
        return text[: quoted.start(2)] + hidden + text[quoted.end(2):]
    return text[:4] + "*" * max(4, len(text) - 4)


def mask_secrets(text: str) -> str:
    for rule in RULES:
        if rule.secret:
            text = rule.pattern.sub(_mask, text)
    return text


def run_rules(files: list[FilePatch]) -> list[Finding]:
    findings: list[Finding] = []
    for fp in files:
        for line_no, text in fp.added_lines.items():
            stripped = text.strip()
            if stripped.startswith(("#", "//")) and "PRIVATE KEY" not in stripped:
                continue
            for rule in RULES:
                if rule.applies_to(fp.path) and rule.pattern.search(text):
                    findings.append(Finding(
                        path=fp.path, line=line_no, severity=rule.severity, category=rule.category,
                        title=rule.title, body=rule.body, source="rule", rule_id=rule.id,
                    ))
    return _dedupe_per_line(findings)


def _dedupe_per_line(findings: list[Finding]) -> list[Finding]:
    """Keep the most specific secret rule when several match one line."""
    seen: dict[tuple[str, int, str], Finding] = {}
    for f in findings:
        key = (f.path, f.line, "secret" if (f.rule_id or "").startswith("secret.") else f.rule_id or "")
        if key not in seen or (seen[key].rule_id == "secret.assignment" and f.rule_id != "secret.assignment"):
            seen[key] = f
    return list(seen.values())
