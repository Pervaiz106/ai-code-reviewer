import asyncio
import json

import mcp_server
from evals.cases import CASES
from evals.run_eval import bug_line, make_diff, score_case
from reviewer.diff_parser import parse_patch
from reviewer.models import Finding
from reviewer.pipeline import Reviewer
from tests.helpers import SQL_DIFF, fake, finding, plan, submit


def test_mcp_tools_are_read_only():
    tools = {t.name: t for t in asyncio.run(mcp_server.server.list_tools())}
    assert set(tools) == {"review_diff", "review_pull_request"}
    assert all(t.annotations.read_only_hint for t in tools.values())


def test_mcp_review_diff(monkeypatch):
    _, provider = fake(planner=plan([{"path": "app/users.py", "reviewers": ["security"]}]),
                       security=submit([finding(6, "critical", "security", "SQL injection")]))
    monkeypatch.setattr(mcp_server, "_reviewer", Reviewer(provider))
    out = json.loads(asyncio.run(mcp_server.server.call_tool(
        "review_diff", {"diff": SQL_DIFF, "verify": False})).content[0].text)
    assert out["findings"][0]["title"] == "SQL injection"


def test_benchmark_cases_are_valid():
    assert len(CASES) == 17
    for c in CASES:
        p = parse_patch(make_diff(c))
        assert p.added_lines, c["id"]
        assert all(bug_line(c, b["bug_at"]) in p.commentable for b in c["bugs"]), c["id"]


def test_scoring():
    case = next(c for c in CASES if c["id"] == "sql_injection")
    line = bug_line(case, case["bugs"][0]["bug_at"])
    hit = Finding(case["path"], line + 1, "high", "security", "t", "e")
    miss = Finding(case["path"], 1, "high", "bug", "t", "e")
    s = score_case(case, [hit, miss])
    assert (s["caught"], s["comments"], s["true_comments"]) == (1, 2, 1)
    clean = next(c for c in CASES if c["id"] == "clean_docs_only")
    assert score_case(clean, [miss])["clean_fp"] == 1
