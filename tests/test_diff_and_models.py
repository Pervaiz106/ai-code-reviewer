from reviewer.diff_parser import parse_patch, snap_line, split_unified_diff
from reviewer.models import Finding, consolidate, filter_findings, from_llm
from tests.helpers import SQL_DIFF

PATCH = "@@ -1,4 +1,5 @@\n import os\n-x = 1\n+x = 2\n+y = 3\n print(x)\n@@ -20,2 +21,2 @@\n-    return a\n+    return b\n     # end\n"


def test_line_numbers_and_snapping():
    p = parse_patch(PATCH)
    assert p.added_lines == {2, 3, 21} and p.context_lines == {1, 4, 22}
    assert snap_line(19, p) == 21 and snap_line(50, p) is None


def test_split_multi_file_diff():
    assert [path for path, _ in split_unified_diff(SQL_DIFF)] == ["app/users.py", "README.md"]
    git = "diff --git a/x.py b/x.py\nindex 1..2\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n"
    assert split_unified_diff(git)[0][0] == "x.py"
    assert split_unified_diff("@@ -1 +1 @@\n-a\n+b")[0][0] == "file"


def test_llm_finding_validation():
    good = {"line": 3, "severity": "HIGH", "category": "weird", "title": "x", "explanation": "y", "confidence": 1.4}
    f = from_llm("a.py", good, "security")
    assert (f.severity, f.category, f.confidence, f.agents) == ("high", "bug", 1.0, ["security"])
    assert from_llm("a.py", {**good, "severity": "urgent"}, "x") is None
    assert from_llm("a.py", {"title": "no line"}, "x") is None


def mk(line, agent, category="security", sev="high", conf=0.7, title="SQL injection"):
    return Finding("a.py", line, sev, category, title, "e", "", conf, [agent])


def test_consolidate_merges_agreement_and_raises_confidence():
    merged = consolidate([mk(6, "security", sev="critical", conf=0.8), mk(7, "correctness", conf=0.7),
                          mk(30, "performance", category="performance", title="N+1 query")])
    assert len(merged) == 2
    top = merged[0]
    assert top.agents == ["security", "correctness"] and top.severity == "critical"
    assert abs(top.confidence - 0.9) < 1e-9 and top.id == "F1"


def test_consolidate_keeps_different_issues_on_nearby_lines():
    merged = consolidate([mk(6, "security", category="security", title="SQL injection"),
                          mk(7, "correctness", category="bug", title="Missing null check")])
    assert len(merged) == 2


def test_filtering():
    fs = [mk(1, "a", sev="low", conf=0.9), mk(2, "a", conf=0.3), mk(3, "a", sev="critical", conf=0.7)]
    assert [f.line for f in filter_findings(fs, "medium", 0.6, 10)] == [3]
