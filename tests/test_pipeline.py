from reviewer import config
from reviewer.pipeline import MARKER, Reviewer, format_summary, post_review, prepare_files, skip_reason
from tests.helpers import fake, finding, plan, submit

PATCH = "@@ -1 +1 @@\n-a\n+b"


def test_skip_rules():
    assert skip_reason("package-lock.json") and skip_reason("web/node_modules/a.js")
    assert skip_reason("old.py", status="removed") and skip_reason("img.png", has_patch=False)
    assert skip_reason("src/app.py") is None


def test_file_limit(monkeypatch):
    monkeypatch.setattr(config, "MAX_FILES", 2)
    ready, skipped = prepare_files([{"path": f"f{i}.py", "patch": PATCH} for i in range(3)])
    assert len(ready) == 2 and "limit" in skipped[0][1]


class FakeGitHub:
    def __init__(self):
        self.posted, self.bodies = None, []

    def pull_request(self, *a):
        return {"title": "Fix", "body": "", "head": {"sha": "abc"}}

    def pull_request_files(self, *a):
        return [{"filename": "app/x.py", "status": "modified", "patch": "@@ -1,2 +1,2 @@\n a\n-b\n+c"},
                {"filename": "yarn.lock", "status": "modified", "patch": PATCH}]

    def file_content(self, owner, repo, path, ref):
        return "a\nc\n" if path == "app/x.py" else None

    def existing_review_bodies(self, *a):
        return self.bodies

    def post_review(self, owner, repo, number, sha, body, comments):
        self.posted = {"sha": sha, "body": body, "comments": comments}


def test_pull_request_review_and_idempotent_posting():
    _, provider = fake(planner=plan([{"path": "app/x.py", "reviewers": ["correctness"]}]),
                       correctness=submit([finding(2, "high", "bug", "Wrong value")]))
    gh, url = FakeGitHub(), "https://github.com/me/repo/pull/7"
    result, pr = Reviewer(provider).review_pull_request(url, gh=gh, verify=False)
    assert result.skipped == [("yarn.lock", "generated or lock file")]
    assert post_review(gh, url, result, pr) is True
    c = gh.posted["comments"][0]
    assert (c["path"], c["line"], c["side"]) == ("app/x.py", 2, "RIGHT") and "Found by: correctness" in c["body"]
    gh.bodies = [gh.posted["body"]]
    assert MARKER.format(sha="abc") in gh.bodies[0] and post_review(gh, url, result, pr) is False


def test_summary_mentions_mode_and_verifier():
    _, provider = fake(planner=plan([{"path": "app/x.py", "reviewers": ["correctness"]}]),
                       correctness=submit([finding(2, "critical")]))
    r = Reviewer(provider).review_files([{"path": "app/x.py", "patch": "@@ -1,2 +1,2 @@\n a\n-b\n+c"}], verify=False)
    s = format_summary(r)
    assert "multi-agent" in s and "1 critical" in s
