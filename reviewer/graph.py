"""Multi-agent review as a LangGraph map-reduce.

    START → plan ──Send per (file, reviewer)──► specialist ─┐   (runs in parallel)
                                                             ▼
                        consolidate (merge duplicates; agreement raises confidence)
                                │
                     Send per file with findings
                                ▼
                          verify_file  (parallel; drops false positives)
                                │
                                ▼
                            finalize → END

Modes (set per run in config["configurable"], so one compiled graph serves every experiment):
  mode="multi"  planner + specialists           mode="single"  one generalist per file (v1 design)
  verify=True/False                              use_planner=True/False (False = every specialist on every file)

Failure policy: a failing agent never fails the review. Planner fails → every specialist reviews every
file (favour recall). Specialist fails → that view is missing, others continue. Verifier fails → keep
its file's findings unverified. Every fallback is recorded in `notes`.
"""
import operator
from typing import Annotated, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from . import agents, config
from .diff_parser import snap_line
from .models import SEVERITY_ORDER, Finding, consolidate, from_llm

DOC_SUFFIXES = (".md", ".rst", ".txt", ".adoc")
MIN_REVIEWERS = ["correctness", "security"]     # for code files the planner left without a reviewer


class FileInput(TypedDict):
    path: str
    annotated: str          # diff with new-file line numbers
    added: list[int]
    context: list[int]
    n_added: int
    n_removed: int
    truncated: bool


class ReviewState(TypedDict, total=False):
    pr_context: str
    files: list[FileInput]
    plan: dict                                          # path -> {"reviewers": [...], "focus": str}
    candidates: Annotated[list[dict], operator.add]     # raw findings from all specialists
    consolidated: list[dict]
    verdicts: Annotated[list[dict], operator.add]
    usage: Annotated[list[dict], operator.add]          # one entry per agent call
    notes: Annotated[list[str], operator.add]
    findings: list[dict]                                 # final, after verification
    dropped: list[dict]                                  # removed by the verifier, with reasons


def _usage(agent: str, path: str, run: agents.AgentRun) -> dict:
    return {"agent": agent, "path": path, "input_tokens": run.input_tokens,
            "output_tokens": run.output_tokens, "seconds": round(run.seconds, 2),
            "read_file_calls": len(run.tool_calls)}


def default_plan(files: list[FileInput], mode: str) -> dict:
    reviewers = ["general"] if mode == "single" else list(config.SPECIALISTS)
    return {f["path"]: {"reviewers": [] if (mode != "single" and f["path"].lower().endswith(DOC_SUFFIXES))
                        else reviewers, "focus": ""} for f in files}


def sanitize_plan(raw: dict, files: list[FileInput]) -> dict:
    """Trust but verify the planner: unknown reviewers are dropped, files it forgot get every specialist,
    and only documentation may go unreviewed (a PR could try to talk the planner into skipping code)."""
    plan = default_plan(files, "multi")
    by_path = {f["path"] for f in files}
    for entry in raw.get("files") or []:
        if not isinstance(entry, dict):
            continue
        path = entry.get("path")
        if path in by_path:
            reviewers = [r for r in entry.get("reviewers") or [] if r in config.SPECIALISTS]
            if not reviewers and not path.lower().endswith(DOC_SUFFIXES):
                reviewers = MIN_REVIEWERS
            plan[path] = {"reviewers": list(dict.fromkeys(reviewers)), "focus": str(entry.get("focus") or "")[:300]}
    return plan


def build_review_graph(provider):
    """provider.get(role) -> (primary_model, fallback_model). See llm.ModelProvider."""

    def plan(state: ReviewState, config: RunnableConfig) -> dict:  # LangGraph injects `config` by name
        cfg = config.get("configurable", {})
        files, mode = state["files"], cfg.get("mode", "multi")
        if mode == "single" or not cfg.get("use_planner", True):
            return {"plan": default_plan(files, mode)}
        previews = [{"path": f["path"], "added": f["n_added"], "removed": f["n_removed"],
                     "preview": "\n".join(f["annotated"].splitlines()[:40])} for f in files]
        try:
            run = agents.plan_review(provider.get("planner"), previews, state.get("pr_context", ""))
            return {"plan": sanitize_plan(run.output, files), "usage": [_usage("planner", "*", run)]}
        except Exception as e:
            return {"plan": default_plan(files, "multi"),
                    "notes": [f"Planner failed ({str(e)[:120]}); every specialist reviewed every file."]}

    def dispatch_specialists(state: ReviewState):
        sends = []
        for f in state["files"]:
            p = state["plan"].get(f["path"], {})
            for role in p.get("reviewers", []):
                sends.append(Send("specialist", {"file": f, "role": role, "focus": p.get("focus", ""),
                                                 "pr_context": state.get("pr_context", "")}))
        return sends or "consolidate"

    def specialist(task: dict, config: RunnableConfig) -> dict:  # LangGraph injects `config` by name
        f, role = task["file"], task["role"]
        read_file = config.get("configurable", {}).get("read_file")
        try:
            run = agents.review_file(provider.get("reviewer"), role, f["path"], f["annotated"],
                                     task["pr_context"], task["focus"], read_file)
        except Exception as e:
            return {"notes": [f"{role} reviewer failed on {f['path']}: {str(e)[:120]}"]}
        added, commentable = set(f["added"]), set(f["added"]) | set(f["context"])
        out = []
        for raw in run.output.get("findings") or []:
            finding = from_llm(f["path"], raw, role) if isinstance(raw, dict) else None
            if not finding:
                continue
            line = snap_line(finding.line, _Lines(added, commentable))
            if line:
                finding.line = line
            else:
                finding.placement = "general"
            out.append(finding.to_dict())
        return {"candidates": out, "usage": [_usage(role, f["path"], run)]}

    def consolidate_node(state: ReviewState) -> dict:
        merged = consolidate([Finding.from_record(c) for c in state.get("candidates", [])])
        return {"consolidated": [m.to_dict() for m in merged]}

    def dispatch_verifier(state: ReviewState, config: RunnableConfig):
        if not config.get("configurable", {}).get("verify", True):
            return "finalize"
        files = {f["path"]: f for f in state["files"]}
        sends = []
        for path in dict.fromkeys(c["path"] for c in state.get("consolidated", [])):
            items = [c for c in state["consolidated"] if c["path"] == path]
            sends.append(Send("verify_file", {"file": files[path], "findings": items}))
        return sends or "finalize"

    def verify_file(task: dict) -> dict:
        f, items = task["file"], task["findings"]
        try:
            run = agents.verify_findings(provider.get("verifier"), f["path"], f["annotated"], items)
        except Exception as e:
            return {"notes": [f"Verifier failed on {f['path']} ({str(e)[:120]}); findings kept unverified."]}
        known = {c["id"] for c in items}
        verdicts = [{**v, "path": f["path"]} for v in run.output.get("verdicts") or []
                    if isinstance(v, dict) and v.get("id") in known]
        return {"verdicts": verdicts, "usage": [_usage("verifier", f["path"], run)]}

    def finalize(state: ReviewState) -> dict:
        verdicts = {(v["path"], v["id"]): v for v in state.get("verdicts", [])}
        kept, dropped = [], []
        for c in state.get("consolidated", []):
            v = verdicts.get((c["path"], c["id"]))
            if v is None:            # not verified (verifier off, failed, or skipped it): keep as reported
                kept.append(c)
                continue
            if not v.get("keep", True):
                dropped.append({**c, "verifier_reason": str(v.get("reason", ""))[:300]})
                continue
            c = {**c, "verified": True}
            if v.get("severity") in SEVERITY_ORDER:
                c["severity"] = v["severity"]
            if isinstance(v.get("confidence"), int | float):
                c["confidence"] = max(0.0, min(1.0, float(v["confidence"])))
            kept.append(c)
        return {"findings": kept, "dropped": dropped}

    g = StateGraph(ReviewState)
    g.add_node("plan", plan)
    g.add_node("specialist", specialist)
    g.add_node("consolidate", consolidate_node)
    g.add_node("verify_file", verify_file)
    g.add_node("finalize", finalize)
    g.add_edge(START, "plan")
    g.add_conditional_edges("plan", dispatch_specialists, ["specialist", "consolidate"])
    g.add_edge("specialist", "consolidate")
    g.add_conditional_edges("consolidate", dispatch_verifier, ["verify_file", "finalize"])
    g.add_edge("verify_file", "finalize")
    g.add_edge("finalize", END)
    return g.compile()


class _Lines:
    """Adapter so snap_line works with plain sets."""
    def __init__(self, added: set[int], commentable: set[int]):
        self.added_lines, self.commentable = added, commentable
