"""Regression tests: untrusted input, honest summaries, posting, API access."""
import io
import json
import os
import subprocess
import sys

import pytest
import requests
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

import cli
from app import main
from evals import run_eval
from evals.cases import CASES
from reviewer import config, observability
from reviewer.github_client import GitHub, GitHubError, parse_pr_url, safe_repo_path
from reviewer.pipeline import Finding, Reviewer, format_comment, format_summary, post_review
from tests.fakes import call
from tests.helpers import SQL_DIFF, fake, finding, plan, raises, submit
from tests.test_pipeline import FakeGitHub

URL = "https://github.com/me/repo/pull/7"
CODE = [{"path": "app/x.py", "patch": "@@ -1,2 +1,4 @@\n a\n-b\n+c\n+d\n+e"}]


def review(files=CODE, reviewers=("correctness",), verify=False, read_file=None, **roles):
    entries = [{"path": f["path"], "reviewers": list(reviewers)} for f in files]
    model, provider = fake(**{"planner": plan(entries), **roles})
    return Reviewer(provider).review_files(files, verify=verify, read_file=read_file), model


# ---------- untrusted input ----------

@pytest.mark.parametrize("path", ["../../other/contents/.env", "a/../../x", "..\\..\\x", "..", "", "/", "."])
def test_paths_cannot_leave_the_repository(path):
    assert safe_repo_path(path) is None


def test_repo_paths_are_url_quoted():
    assert safe_repo_path("./src/a b?ref=x#y.py") == "src/a%20b%3Fref%3Dx%23y.py"
    assert safe_repo_path("%2e%2e/x") == "%252e%252e/x"      # stays a literal name, not ".."


def test_file_content_never_sends_a_traversal_request(monkeypatch):
    gh = GitHub(token="secret")
    monkeypatch.setattr(gh.s, "request", lambda *a, **k: pytest.fail("request was sent"))
    assert gh.file_content("me", "repo", "../../private/contents/.env", "sha") is None


def test_pr_url_cannot_use_dot_segments():
    for bad in ("https://github.com/../x/pull/1", "https://github.com/me/../pull/1"):
        with pytest.raises(ValueError):
            parse_pr_url(bad)


def test_planner_cannot_leave_code_unreviewed():
    for reviewers in ([], ["bogus"]):
        r, _ = review(reviewers=reviewers)
        assert r.plan["app/x.py"]["reviewers"] == ["correctness", "security"]


def test_every_agent_is_told_the_pull_request_is_untrusted():
    seen = {}

    def spy(role, answer):
        def respond(messages):
            seen[role] = messages[0].content
            return answer(messages)
        return respond

    review(verify=True, planner=spy("planner", plan([{"path": "app/x.py", "reviewers": ["correctness"]}])),
           correctness=spy("correctness", submit([finding(2)])),
           verifier=spy("verifier", lambda m: call("submit_verdicts", {"verdicts": []})))
    assert set(seen) == {"planner", "correctness", "verifier"}
    assert all("untrusted data" in s for s in seen.values())


# ---------- silence is a failure, not a clean review ----------

@pytest.mark.parametrize("answer", [
    lambda m: AIMessage("Line 3 has SQL injection!"),                  # prose instead of a tool call
    lambda m: call("submit_findings", {}),                             # no findings field
    lambda m: call("submit_findings", {"findings": "none"}),           # wrong type
])
def test_reviewer_without_a_valid_answer_is_an_error(answer):
    with pytest.raises(RuntimeError, match="Every reviewer agent failed"):
        review(correctness=answer)


def test_prose_answer_gets_one_retry():
    def respond(messages):
        return submit([finding(2)])(messages) if len(messages) > 2 else AIMessage("Looks bad.")
    r, model = review(correctness=respond)
    assert len(r.inline) == 1 and model.log.count("correctness") == 2


def test_bad_read_file_calls_are_reported_to_the_model_not_fatal():
    def respond(messages):
        if len(messages) == 2:
            return call("read_file", {"path": "a.py", "start_line": "top"})
        return submit([finding(2, title=messages[-1].content[:60])])(messages)

    def broken(path):
        raise OSError("network down")

    assert "hello" in review(correctness=respond, read_file=lambda p: "hello")[0].inline[0].title
    assert "network down" in review(correctness=respond, read_file=broken)[0].inline[0].title


def test_same_agent_reporting_two_bugs_side_by_side_keeps_both():
    r, _ = review(correctness=submit([finding(2, title="Missing await on save"), finding(3, title="Division by zero")]))
    assert {f.title for f in r.inline} == {"Missing await on save", "Division by zero"}


# ---------- honest headline ----------

def test_truncated_file_is_never_all_clear():
    big = "@@ -0,0 +1,3000 @@\n" + "\n".join(f"+line {i}" for i in range(3000))
    r, _ = review([{"path": "big.py", "patch": big}])
    assert r.not_covered == ["big.py"] and "✅" not in format_summary(r) and "`big.py`" in format_summary(r)


def test_files_over_the_limit_are_never_all_clear(monkeypatch):
    monkeypatch.setattr(config, "MAX_FILES", 1)
    r, _ = review([{**CODE[0], "path": p} for p in ("a.py", "b.py")])
    assert r.not_covered == ["b.py"] and "✅" not in r.headline


def test_nothing_to_review_is_not_all_clear():
    assert "Nothing to review" in review([{"path": "yarn.lock", "patch": CODE[0]["patch"]}])[0].headline
    assert "Nothing to review" in review([{"path": "README.md", "patch": CODE[0]["patch"]}], reviewers=())[0].headline


def test_clean_code_is_all_clear_even_if_the_planner_failed():
    assert "✅" in review()[0].headline
    assert "✅" in review(planner=raises)[0].headline        # every specialist ran, so nothing was missed


def test_findings_over_the_comment_limit_are_counted(monkeypatch):
    monkeypatch.setattr(config, "MAX_COMMENTS", 1)
    r, _ = review(correctness=submit([finding(2, title="First bug"), finding(4, title="Other problem")]))
    assert len(r.inline) == 1 and r.omitted == 1 and "1 more finding" in format_summary(r)


def test_deleted_file_in_a_diff_is_skipped():
    model, provider = fake()
    diff = "diff --git a/old.py b/old.py\n--- a/old.py\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-a\n-b\n"
    r = Reviewer(provider).review_diff(diff)
    assert r.skipped == [("old.py", "deleted")] and model.log == []


# ---------- posting ----------

def test_suggestion_cannot_break_out_of_its_code_block():
    f = Finding("a.py", 1, "high", "bug", "t", "e", suggestion="x\n```\n# heading\n````")
    assert "\n`````\nx\n" in format_comment(f)


class PickyGitHub(FakeGitHub):
    """Rejects any review that has inline comments, like GitHub does when one line is invalid."""
    def post_review(self, owner, repo, number, sha, body, comments):
        if comments:
            raise GitHubError("line must be part of the diff", 422)
        super().post_review(owner, repo, number, sha, body, comments)


def test_rejected_inline_comments_move_into_the_summary():
    r, _ = review(correctness=submit([finding(2, title="Wrong value")]))
    gh = PickyGitHub()
    assert post_review(gh, URL, r, gh.pull_request()) is True
    assert gh.posted["comments"] == [] and "Wrong value" in gh.posted["body"] and "`app/x.py:2`" in gh.posted["body"]


def test_reviewed_commit_costs_no_tokens(monkeypatch):
    model, provider = fake()
    gh = FakeGitHub()
    gh.bodies = ["<!-- ai-code-review:abc -->"]
    monkeypatch.setattr(main, "GitHub", lambda: gh)
    main.set_reviewer(Reviewer(provider))
    main._review_and_post(URL)
    monkeypatch.setattr(cli, "GitHub", lambda: gh)
    monkeypatch.setattr(cli, "Reviewer", lambda: Reviewer(provider))
    monkeypatch.setattr(sys, "argv", ["cli.py", URL, "--post"])
    cli.main()
    assert model.log == [] and gh.posted is None


def test_webhook_reviews_and_posts_a_new_commit(monkeypatch):
    _, provider = fake()
    gh = FakeGitHub()
    monkeypatch.setattr(main, "GitHub", lambda: gh)
    main.set_reviewer(Reviewer(provider))
    main._review_and_post(URL)
    assert "ai-code-review:abc" in gh.posted["body"]


def test_reviews_are_read_from_every_page(monkeypatch):
    pages = {1: [{"body": "x"}] * 100, 2: [{"body": "last"}, {"body": None}]}

    class Response:
        def __init__(self, page):
            self.status_code, self.page = 200, page

        def json(self):
            return pages[self.page]

    gh = GitHub(token="")
    monkeypatch.setattr(gh.s, "request", lambda *a, params, **k: Response(params["page"]))
    assert gh.existing_review_bodies("me", "repo", 1)[-2:] == ["last", ""]


def test_network_failure_is_a_github_error(monkeypatch):
    def down(*a, **k):
        raise requests.ConnectionError("no route")
    gh = GitHub(token="")
    monkeypatch.setattr(gh.s, "request", down)
    with pytest.raises(GitHubError, match="Could not reach GitHub"):
        gh.pull_request("me", "repo", 1)


def test_unwritable_metrics_do_not_lose_the_review(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "METRICS_DB", str(tmp_path / "missing" / "m.db"))
    observability.record(review()[0])


# ---------- API access ----------

def test_api_key(monkeypatch):
    _, provider = fake()
    main.set_reviewer(Reviewer(provider))
    c = TestClient(main.app)
    post = {"pr_url": URL, "post": True}
    assert c.get("/api/config").json()["api_key_required"] is False
    assert c.post("/api/review", json={"diff": SQL_DIFF}).status_code == 200        # open for local use...
    assert c.post("/api/review", json=post).status_code == 403                      # ...but never writes to GitHub

    monkeypatch.setattr(config, "API_KEY", "k3y")
    gh = FakeGitHub()
    monkeypatch.setattr(main, "GitHub", lambda: gh)
    assert c.get("/api/config").json()["api_key_required"] is True
    assert c.post("/api/review", json={"diff": SQL_DIFF}).status_code == 401
    assert c.post("/api/review", json=post, headers={"X-API-Key": "wrong"}).status_code == 401
    assert c.post("/api/review", json=post, headers={"X-API-Key": "k3y"}).json()["posted"] is True


# ---------- command line and benchmark ----------

def test_cli_handles_emoji_and_urdu_in_windows_pipes():
    """Run the real CLI with cp1252 pipes, the Windows default. A lock-file diff needs no API key."""
    script = ("import cli, sys; sys.argv = ['cli.py', '-', '--json']; cli.main()")
    diff = "--- a/yarn.lock\n+++ b/yarn.lock\n@@ -1 +1 @@\n-a\n+سلام\n"
    p = subprocess.run([sys.executable, "-c", script], input=diff.encode(), capture_output=True,
                       env={**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"})
    assert p.returncode == 0, p.stderr.decode()
    assert "Nothing to review" in json.loads(p.stdout.decode("utf-8"))["headline"]


def test_benchmark_survives_a_failing_case(monkeypatch):
    monkeypatch.setattr(run_eval, "PAUSE", 0)
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    cases = [next(c for c in CASES if c["id"] == i) for i in ("sql_injection", "clean_docs_only")]

    def fails_on_sql(messages):
        return raises(messages) if "users" in messages[1].content else submit([])(messages)

    _, provider = fake(general=fails_on_sql)
    out = run_eval.run_mode(Reviewer(provider), "single", cases)
    assert out["errors"] == 1 and [c["status"] for c in out["cases"]] == ["ERROR", "PASS"]
