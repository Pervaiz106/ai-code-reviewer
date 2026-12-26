"""Multi-agent graph tests with role-aware fake models (no API key)."""
from reviewer.pipeline import Reviewer
from tests.helpers import (
    SQL_DIFF,
    fake,
    finding,
    plan,
    raises,
    reads_then_submits,
    submit,
    verifier_keep_first_drop_rest,
)

READ = {"app/users.py": "import sqlite3\nx = 1\n"}.get


def run(model_provider, **kw):
    return Reviewer(model_provider).review_diff(SQL_DIFF, read_file=READ, **kw)


def test_full_multi_agent_flow():
    model, provider = fake(
        planner=plan([{"path": "app/users.py", "reviewers": ["security", "correctness", "bogus"], "focus": "query"},
                      {"path": "README.md", "reviewers": []}]),
        security=reads_then_submits([finding(6, "critical", "security", "SQL injection via f-string", 0.9)]),
        correctness=submit([finding(7, "high", "security", "SQL injection risk", 0.7),
                            finding(3, "medium", "bug", "Spurious blank line", 0.65)]),
        verifier=verifier_keep_first_drop_rest)
    r = run(provider, mode="multi", verify=True)
    assert r.plan["app/users.py"]["reviewers"] == ["security", "correctness"]   # unknown reviewer removed
    assert r.plan["README.md"]["reviewers"] == []                               # docs skipped
    assert sorted(model.log) == ["correctness", "planner", "security", "security", "verifier"]
    [f] = r.inline
    assert f.agents == ["security", "correctness"] and f.verified and f.confidence == 0.97
    assert r.dropped[0]["verifier_reason"] == "speculative"
    assert set(r.usage_by_agent()) == {"planner", "security", "correctness", "verifier"}
    assert r.cost_usd > 0 and r.input_tokens > 0


def test_single_mode_uses_one_generalist_and_no_verifier():
    model, provider = fake(general=submit([finding(6, "critical", "security", "SQL injection")]))
    r = run(provider, mode="single", verify=True)
    assert sorted(model.log) == ["general", "general"] and not r.verify and len(r.inline) == 1


def test_verifier_can_be_turned_off():
    model, provider = fake(planner=plan([{"path": "app/users.py", "reviewers": ["security"]}]),
                           security=submit([finding(6), finding(3, title="other", category="performance")]))
    r = run(provider, mode="multi", verify=False)
    assert "verifier" not in model.log and len(r.inline) == 2 and not r.dropped


def test_planner_failure_falls_back_to_all_specialists():
    model, provider = fake(planner=raises)
    r = run(provider, mode="multi", verify=False)
    assert r.plan["app/users.py"]["reviewers"] == ["correctness", "security", "performance"]
    assert r.plan["README.md"]["reviewers"] == []
    assert any("Planner failed" in n for n in r.notes)
    assert sorted(model.log).count("performance") == 1


def test_planner_forgetting_a_file_means_full_review():
    _, provider = fake(planner=plan([{"path": "README.md", "reviewers": []}]))
    r = run(provider, mode="multi", verify=False)
    assert r.plan["app/users.py"]["reviewers"] == ["correctness", "security", "performance"]


def test_specialist_failure_does_not_fail_review():
    _, provider = fake(planner=plan([{"path": "app/users.py", "reviewers": ["security", "correctness"]}]),
                       security=raises, correctness=submit([finding(6, "high", "bug", "Broken query")]))
    r = run(provider, mode="multi", verify=False)
    assert len(r.inline) == 1 and any("security reviewer failed" in n for n in r.notes)


def test_verifier_failure_keeps_findings_unverified():
    _, provider = fake(planner=plan([{"path": "app/users.py", "reviewers": ["security"]}]),
                       security=submit([finding(6, "critical", "security")]), verifier=raises)
    r = run(provider, mode="multi", verify=True)
    assert len(r.inline) == 1 and not r.inline[0].verified and any("Verifier failed" in n for n in r.notes)


def test_findings_outside_diff_become_general_and_thresholds_apply():
    _, provider = fake(planner=plan([{"path": "app/users.py", "reviewers": ["correctness"]}]),
                       correctness=submit([finding(200, "high"), finding(6, "low", title="nit"),
                                           finding(7, "high", title="weak", confidence=0.2)]))
    r = run(provider, mode="multi", verify=False)
    assert [f.line for f in r.general] == [200] and r.inline == []


def test_without_planner_every_code_file_gets_every_specialist():
    model, provider = fake()
    r = Reviewer(provider).review_diff(SQL_DIFF, mode="multi", verify=False, use_planner=False)
    assert "planner" not in model.log and sorted(model.log) == ["correctness", "performance", "security"]
    assert r.plan["README.md"]["reviewers"] == []


def test_all_reviewers_failing_is_an_error_not_a_clean_review():
    import pytest
    _, provider = fake(planner=raises, correctness=raises, security=raises, performance=raises)
    with pytest.raises(RuntimeError, match="Every reviewer agent failed"):
        run(provider, mode="multi", verify=False)


def test_partial_failure_is_flagged_in_summary():
    from reviewer.pipeline import format_summary
    _, provider = fake(planner=plan([{"path": "app/users.py", "reviewers": ["security", "correctness"]}]),
                       security=raises, correctness=submit([]))
    r = run(provider, mode="multi", verify=False)
    assert r.incomplete and "Review incomplete" in format_summary(r)
