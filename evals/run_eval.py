"""Ablation study: does multi-agent review actually beat a single agent?

Every benchmark case runs in each mode with the same model:
  single         one generalist agent per file (the v1 design)
  multi          planner + parallel specialists (correctness, security, performance)
  multi+verify   multi, then a verifier agent removes false positives (the default)

Metrics (higher is better unless noted):
  recall      planted bugs caught / planted bugs
  precision   comments pointing at a planted bug / all comments
  clean_fp    comments on clean changes (lower is better; should be 0)
  tokens, cost per case, seconds per case (lower is better)
  errors      cases that could not be completed (e.g. rate limits); left out of every other metric

Run:  python -m evals.run_eval                          (all modes, all cases)
      python -m evals.run_eval --modes single multi+verify --cases sql_injection n_plus_one_query
"""
import argparse
import difflib
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evals.cases import CASES  # noqa: E402
from reviewer import config  # noqa: E402
from reviewer.pipeline import Reviewer  # noqa: E402

LINE_TOLERANCE = 2
MODES = {"single": ("single", False), "multi": ("multi", False), "multi+verify": ("multi", True)}
PAUSE = float(os.getenv("EVAL_PAUSE", "2"))


def make_diff(case) -> str:
    return "".join(difflib.unified_diff(
        case["before"].splitlines(keepends=True), case["after"].splitlines(keepends=True),
        fromfile=f"a/{case['path']}", tofile=f"b/{case['path']}", n=3))


def bug_line(case, snippet) -> int:
    for i, line in enumerate(case["after"].splitlines(), 1):
        if snippet in line:
            return i
    raise ValueError(f"{case['id']}: snippet not found: {snippet}")


def score_case(case, findings) -> dict:
    expected = [bug_line(case, b["bug_at"]) for b in case["bugs"]]
    hits = {e for e in expected if any(abs(f.line - e) <= LINE_TOLERANCE for f in findings)}
    good = [f for f in findings if any(abs(f.line - e) <= LINE_TOLERANCE for e in expected)]
    return {"expected": len(expected), "caught": len(hits), "comments": len(findings), "true_comments": len(good),
            "clean_fp": 0 if expected else len(findings)}


def run_mode(reviewer, mode_name, cases) -> dict:
    mode, verify = MODES[mode_name]
    totals = {"expected": 0, "caught": 0, "comments": 0, "true_comments": 0, "clean_fp": 0,
              "tokens": 0, "cost": 0.0, "seconds": 0.0, "agent_calls": 0, "dropped": 0}
    rows, errors = [], 0
    print(f"\n=== {mode_name} ===")
    for case in cases:
        read_file = lambda p, c=case: c["after"] if p.lstrip("/") == c["path"] else None  # noqa: E731
        try:
            r = reviewer.review_files([{"path": case["path"], "patch": make_diff(case)}],
                                      read_file=read_file, mode=mode, verify=verify)
            problem = "; ".join(r.notes) if r.incomplete else ""
        except Exception as e:      # one bad case must not throw away a 30-minute run
            problem = str(e) or type(e).__name__
        if problem:                 # an outage says nothing about review quality
            errors += 1
            print(f"  {'ERROR':<8}{case['id']:<28}{problem[:150]}")
            rows.append({"id": case["id"], "status": "ERROR", "notes": [problem]})
            time.sleep(PAUSE)
            continue
        findings = r.inline + r.general
        s = score_case(case, findings)
        for k in ("expected", "caught", "comments", "true_comments", "clean_fp"):
            totals[k] += s[k]
        totals["tokens"] += r.input_tokens + r.output_tokens
        totals["cost"] += r.cost_usd
        totals["seconds"] += r.seconds
        totals["agent_calls"] += len(r.usage)
        totals["dropped"] += len(r.dropped)
        status = ("PASS" if s["caught"] == s["expected"] and s["true_comments"] == s["comments"]
                  else "PARTIAL" if s["caught"] else "FAIL")
        if not s["expected"]:
            status = "PASS" if not findings else "FAIL"
        print(f"  {status:<8}{case['id']:<28}found {[(f.line, f.severity, '+'.join(f.agents)) for f in findings] or '-'}"
              f"  dropped={len(r.dropped)}  {r.seconds:.1f}s")
        rows.append({"id": case["id"], "status": status, **s, "notes": r.notes})
        time.sleep(PAUSE)
    n = max(1, len(cases) - errors)
    return {"recall": totals["caught"] / totals["expected"] if totals["expected"] else 0,
            "precision": totals["true_comments"] / totals["comments"] if totals["comments"] else 1.0,
            "clean_fp": totals["clean_fp"],
            "errors": errors,
            "tokens_per_case": round(totals["tokens"] / n),
            "cost_per_case_usd": round(totals["cost"] / n, 6),
            "seconds_per_case": round(totals["seconds"] / n, 1),
            "agent_calls_per_case": round(totals["agent_calls"] / n, 1),
            "dropped_by_verifier": totals["dropped"],
            "cases": rows}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--modes", nargs="+", default=list(MODES), choices=list(MODES))
    ap.add_argument("--cases", nargs="*", help="Case ids to run (default: all)")
    args = ap.parse_args()
    cases = [c for c in CASES if not args.cases or c["id"] in args.cases]

    reviewer = Reviewer()
    reviewer.provider.get("reviewer")   # fail now, not once per case, if the API key is missing
    results = {m: run_mode(reviewer, m, cases) for m in args.modes}

    print(f"\nModel: {config.LLM_PROVIDER}:{config.REVIEWER_MODEL} · {len(cases)} cases "
          f"({sum(1 for c in cases if c['bugs'])} with bugs, {sum(1 for c in cases if not c['bugs'])} clean)\n")
    header = f"{'mode':<14}{'recall':>8}{'precision':>11}{'clean FP':>10}{'tokens':>9}{'$/case':>10}{'s/case':>8}{'calls':>7}{'errors':>8}"
    print(header + "\n" + "-" * len(header))
    for m, r in results.items():
        print(f"{m:<14}{r['recall']:>8.0%}{r['precision']:>11.0%}{r['clean_fp']:>10}{r['tokens_per_case']:>9}"
              f"{r['cost_per_case_usd']:>10.5f}{r['seconds_per_case']:>8}{r['agent_calls_per_case']:>7}{r['errors']:>8}")

    out = Path(__file__).parent / "results.json"
    out.write_text(json.dumps({"model": config.REVIEWER_MODEL, "results": results}, indent=2))
    print(f"\nDetails saved to {out}")


if __name__ == "__main__":
    main()
