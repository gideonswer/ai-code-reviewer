import asyncio

from app.diff import parse_git_diff, snippet_as_patch
from app.llm import ModelRouter, ProviderError, parse_json_object
from app.models import Severity
from app.reviewer import RepoConfig, Reviewer, align_suggestion, batch_files, clean_summary, is_ignored

from .conftest import FakeProvider


def review(files, provider=None, config=None, **kw):
    router = ModelRouter([provider] if provider else [])
    return asyncio.run(Reviewer(router, **kw).review(files, context="Add refunds", config=config))


def test_rules_only_when_no_model_is_configured(example_diff):
    result = review(parse_git_diff(example_diff))
    assert result.provider is None
    assert result.counts()["critical"] >= 2
    assert any("No model key" in n for n in result.notes)


def test_model_comments_are_validated_and_snapped(example_diff):
    provider = FakeProvider({
        "summary": "Refunds can fail silently.",
        "comments": [
            {"path": "billing/refunds.py", "line": 32, "severity": "high", "category": "bug",
             "title": "Errors swallowed", "body": "Re-raise after logging.", "suggestion": "        raise"},
            {"path": "billing/refunds.py", "line": 34, "severity": "warning", "category": "bug",
             "title": "Snaps to nearest added line", "body": "x"},
            {"path": "billing/refunds.py", "line": 3, "severity": "warning", "category": "bug",
             "title": "Context line far from any change", "body": "dropped"},
            {"path": "not/in/diff.py", "line": 1, "severity": "critical", "category": "bug", "title": "x", "body": "y"},
            "garbage",
        ],
    })
    result = review(parse_git_diff(example_diff), provider)
    titles = {f.title: f for f in result.findings}
    assert result.summary == "Refunds can fail silently."
    assert titles["Errors swallowed"].severity is Severity.CRITICAL
    assert titles["Errors swallowed"].suggestion == "        raise"
    assert titles["Snaps to nearest added line"].line == 32
    assert "Context line far from any change" in titles  # line 3 is within 3 of added line 2
    assert not any(f.path == "not/in/diff.py" for f in result.findings)


def test_rule_wins_when_model_flags_same_line_and_category(example_diff):
    provider = FakeProvider({"summary": "s", "comments": [
        {"path": "billing/refunds.py", "line": 13, "severity": "critical", "category": "security",
         "title": "SQL injection", "body": "Use params."}]})
    result = review(parse_git_diff(example_diff), provider)
    on_13 = [f for f in result.findings if f.line == 13 and f.category == "security"]
    assert len(on_13) == 1 and on_13[0].source == "rule"


def test_secrets_are_masked_in_the_prompt(example_diff):
    provider = FakeProvider()
    review(parse_git_diff(example_diff), provider)
    assert "sk_live_51HqLyjWDarjtT1zdp7dc" not in provider.calls[0]


def test_provider_failure_falls_back_to_rules(example_diff):
    result = review(parse_git_diff(example_diff), FakeProvider(error=ProviderError("429")))
    assert result.findings and any("unavailable" in n for n in result.notes)


def test_router_tries_the_next_provider():
    first, second = FakeProvider(error=ProviderError("rate limited")), FakeProvider({"summary": "ok", "comments": []})
    second.name = "second"
    completion = asyncio.run(ModelRouter([first, second]).complete_json("s", "u"))
    assert completion.provider == "second"


def test_repo_config_filters_and_caps(example_diff):
    config = RepoConfig.from_yaml("ignore: ['web/**']\nmin_severity: warning\nmax_comments: 2\n")
    result = review(parse_git_diff(example_diff), config=config)
    assert all(f.path == "billing/refunds.py" for f in result.findings)
    assert len(result.findings) == 2
    assert all(f.severity.rank <= 1 for f in result.findings)


def test_repo_config_tolerates_bad_yaml():
    assert RepoConfig.from_yaml(": : :").min_severity is Severity.INFO
    assert RepoConfig.from_yaml("- a list").rules is True


def test_lockfiles_are_ignored():
    assert is_ignored("frontend/package-lock.json", ["package-lock.json"])
    assert is_ignored("dist/app.min.js", ["*.min.js"])
    assert not is_ignored("src/app.js", ["*.min.js"])


def test_batches_respect_size():
    files = [snippet_as_patch("x = 1\n" * 50, f"f{i}.py") for i in range(5)]
    batches = batch_files(files, max_chars=1000)
    assert len(batches) == 5 and sum(len(b) for b in batches) == 5


def test_parse_json_tolerates_fences_and_prose():
    assert parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_object('Here you go: {"a": 2} hope it helps') == {"a": 2}


def test_model_note_on_a_rule_line_is_dropped_and_rules_are_listed_in_prompt(example_diff):
    provider = FakeProvider({"summary": "s", "comments": [
        {"path": "billing/refunds.py", "line": 11, "severity": "warning", "category": "maintainability",
         "title": "Mutable default", "body": "Same issue in other words."}]})
    result = review(parse_git_diff(example_diff), provider)
    on_11 = [f for f in result.findings if f.line == 11]
    assert len(on_11) == 1 and on_11[0].source == "rule"
    assert "Automated checks already flagged" in provider.calls[0]
    assert "billing/refunds.py:11 Mutable default argument" in provider.calls[0]


def test_suggestion_is_indented_like_the_line_it_replaces():
    original = '    return jsonify({"percent_done": done / total * 100})'
    model = 'if total == 0:\n    return jsonify({"percent_done": 0})\nreturn jsonify({"percent_done": done / total * 100})'
    assert align_suggestion(model, original) == (
        '    if total == 0:\n'
        '        return jsonify({"percent_done": 0})\n'
        '    return jsonify({"percent_done": done / total * 100})'
    )


def test_suggestion_that_is_already_indented_is_kept():
    assert align_suggestion("        raise", "        log.info('x')") == "        raise"
    assert align_suggestion("", "x") is None and align_suggestion(None, "x") is None


def test_suggestion_dropped_when_line_was_snapped(example_diff):
    provider = FakeProvider({"summary": "s", "comments": [
        {"path": "billing/refunds.py", "line": 34, "severity": "warning", "category": "bug",
         "title": "Snapped", "body": "x", "suggestion": "pass"}]})
    (f,) = [f for f in review(parse_git_diff(example_diff), provider).findings if f.title == "Snapped"]
    assert f.line == 32 and f.suggestion is None


def test_summary_drops_internal_wording():
    text = "The added Flask API contains several serious issues beyond the already-reported problems, notably a bug."
    assert clean_summary(text) == "The added Flask API contains several serious issues, notably a bug."


def test_comment_title_round_trip_and_count_wording():
    from app.github import comment_title, count_phrase, render_comment
    from app.models import Finding
    f = Finding("a.py", 3, Severity.WARNING, "bug", "Bare except", "Catch specific errors.")
    assert comment_title(render_comment(f)) == "bare except"
    assert comment_title("just a human comment") is None
    assert count_phrase({"critical": 4, "warning": 7, "info": 1}) == "4 critical, 7 warnings, 1 note"


def test_suggestion_where_only_the_first_line_lost_its_indent():
    # Exactly what the model returned on the demo pull request.
    original = '    return jsonify({"percent_done": done / total * 100})'
    model = ('if total == 0:\n        percent = 0\n    else:\n        percent = done / total * 100\n'
             '    return jsonify({"percent_done": percent})')
    assert align_suggestion(model, original) == (
        '    if total == 0:\n'
        '        percent = 0\n'
        '    else:\n'
        '        percent = done / total * 100\n'
        '    return jsonify({"percent_done": percent})'
    )
    commit = align_suggestion('db.execute("INSERT ...")\n    db.commit()', '    db.execute("INSERT ...")')
    assert commit == '    db.execute("INSERT ...")\n    db.commit()'


def test_top_level_suggestion_is_left_alone():
    assert align_suggestion("x = 1\ny = 2", "x = 0") == "x = 1\ny = 2"
