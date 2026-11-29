import pytest

from app.diff import parse_git_diff, snippet_as_patch
from app.models import Severity
from app.rules import mask_secrets, run_rules


def rule_ids(code: str, path: str = "x.py") -> set[str]:
    return {f.rule_id for f in run_rules([snippet_as_patch(code, path)])}


@pytest.mark.parametrize("code, rule", [
    ('cur.execute(f"SELECT * FROM t WHERE id = {uid}")', "py.sql-format"),
    ('cur.execute("SELECT * FROM t WHERE id = %s" % uid)', "py.sql-format"),
    ("result = eval(user_input)", "py.eval"),
    ("subprocess.run(cmd, shell=True)", "py.shell-true"),
    ("data = yaml.load(text)", "py.yaml-load"),
    ("requests.get(url, verify=False)", "py.verify-false"),
    ("except:", "py.bare-except"),
    ("def f(items=[]):", "py.mutable-default"),
    ("h = hashlib.md5(pw)", "py.weak-hash"),
    ('API_KEY = "abcd1234efgh5678"', "secret.assignment"),
    ("key = 'AKIAABCDEFGHIJKLMNOP'", "secret.aws-key"),
])
def test_python_rules_fire(code, rule):
    assert rule in rule_ids(code)


@pytest.mark.parametrize("code", [
    'cur.execute("SELECT * FROM t WHERE id = %s", (uid,))',
    "data = yaml.safe_load(text)",
    "data = yaml.load(text, Loader=yaml.SafeLoader)",
    "subprocess.run(['ls', path], check=True)",
    "password = os.environ['DB_PASSWORD']",
    "# eval(x) is mentioned in a comment",
    "model.evaluate(x)",
])
def test_safe_python_is_left_alone(code):
    assert rule_ids(code) == set()


def test_javascript_rules():
    ids = rule_ids('el.innerHTML = html;\nif (a == b) {}\nconsole.log(x);\ndb.query(`SELECT ${id}`)', "a.js")
    assert {"js.inner-html", "js.loose-equality", "js.console-log", "js.sql-template"} <= ids
    assert "js.loose-equality" not in rule_ids("if (a === b) {}", "a.js")


def test_python_rules_do_not_run_on_javascript():
    assert "py.bare-except" not in rule_ids("except:", "a.js")


def test_specific_secret_rule_wins_over_generic(example_diff):
    findings = [f for f in run_rules(parse_git_diff(example_diff)) if f.line == 8]
    assert [f.rule_id for f in findings] == ["secret.stripe-key"]
    assert findings[0].severity is Severity.CRITICAL


def test_rules_only_look_at_added_lines():
    diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,2 @@\n-x = eval(s)\n+x = int(s)\n y = 1\n"
    assert run_rules(parse_git_diff(diff)) == []


def test_mask_secrets_hides_keys_from_the_model():
    masked = mask_secrets('token = "ghp_' + "a" * 36 + '"')
    assert "a" * 36 not in masked and masked.startswith('toke')


def test_mask_keeps_variable_names():
    masked = mask_secrets('ADMIN_PASSWORD = "SuperSecret123!"')
    assert masked.startswith('ADMIN_PASSWORD = "Su') and "SuperSecret123!" not in masked
