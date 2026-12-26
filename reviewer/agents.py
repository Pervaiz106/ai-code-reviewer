"""Agent building blocks.

Every agent (planner, specialists, verifier) returns structured output by calling a "submit_*" tool.
Forcing the answer through a tool call gives schema-checked JSON on every provider, instead of
parsing free text. Specialists may also call read_file to look at other files first.
"""
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from . import config, prompts
from .models import CATEGORIES, SEVERITY_ORDER

# ---------- tool schemas (OpenAI function format; LangChain converts per provider) ----------

def _fn(name, desc, props, required):
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props, "required": required}}}


READ_FILE = _fn("read_file", "Read lines of any file in the repository at the PR's version.", {
    "path": {"type": "string", "description": "Repository path, e.g. src/db.py"},
    "start_line": {"type": "integer", "description": "First line (1-based). Default 1."},
    "end_line": {"type": "integer", "description": f"Last line. At most {config.READ_FILE_MAX_LINES} lines."},
}, ["path"])

SUBMIT_FINDINGS = _fn("submit_findings", "Submit your findings for this file. Call exactly once.", {
    "findings": {"type": "array", "items": {"type": "object", "properties": {
        "line": {"type": "integer"},
        "severity": {"type": "string", "enum": list(SEVERITY_ORDER)},
        "category": {"type": "string", "enum": list(CATEGORIES)},
        "title": {"type": "string", "description": "Under 12 words"},
        "explanation": {"type": "string"},
        "suggestion": {"type": "string"},
        "confidence": {"type": "number"},
    }, "required": ["line", "severity", "category", "title", "explanation", "confidence"]}},
}, ["findings"])

SUBMIT_PLAN = _fn("submit_plan", "Submit the review plan. One entry per file.", {
    "files": {"type": "array", "items": {"type": "object", "properties": {
        "path": {"type": "string"},
        "reviewers": {"type": "array", "items": {"type": "string", "enum": list(config.SPECIALISTS)}},
        "focus": {"type": "string"},
    }, "required": ["path", "reviewers"]}},
}, ["files"])

SUBMIT_VERDICTS = _fn("submit_verdicts", "Submit a verdict for every finding id.", {
    "verdicts": {"type": "array", "items": {"type": "object", "properties": {
        "id": {"type": "string"},
        "keep": {"type": "boolean"},
        "severity": {"type": "string", "enum": list(SEVERITY_ORDER)},
        "confidence": {"type": "number"},
        "reason": {"type": "string"},
    }, "required": ["id", "keep", "reason"]}},
}, ["verdicts"])


@dataclass
class AgentRun:
    output: dict = field(default_factory=dict)       # arguments of the submit_* call
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    tool_calls: list[dict] = field(default_factory=list)
    model: str = ""


def numbered(text: str, start: int = 1, end: int | None = None) -> str:
    lines = text.splitlines()
    start = max(1, start)
    last = start + config.READ_FILE_MAX_LINES - 1
    end = min(len(lines), end or last, last)
    if start > len(lines):
        return f"(file has only {len(lines)} lines)"
    return "\n".join(f"{i:>5}  {lines[i - 1]}" for i in range(start, end + 1))


def _invoke(models, messages, tools, tool_choice):
    """Try the primary model, then the fallback (rate limits, outages)."""
    primary, fallback = models
    last_err = None
    for model in (primary, fallback):
        if model is None:
            continue
        try:
            return model.bind_tools(tools, tool_choice=tool_choice).invoke(messages)
        except Exception as e:
            last_err = e
    raise last_err


def run_tool_agent(models, system: str, user: str, submit_tool: dict,
                   read_file: Callable[[str], str | None] | None = None,
                   max_rounds: int = 0, callbacks=None) -> AgentRun:
    """Run an agent that may call read_file up to max_rounds times, then must call submit_tool."""
    submit_name = submit_tool["function"]["name"]
    messages = [SystemMessage(system), HumanMessage(user)]
    run, t0 = AgentRun(), time.perf_counter()

    for round_no in range(max_rounds + 1):
        final = round_no == max_rounds or read_file is None
        tools = [submit_tool] if final else [READ_FILE, submit_tool]
        msg: AIMessage = _invoke(models, messages, tools, submit_name if final else "any")
        usage = msg.usage_metadata or {}
        run.input_tokens += usage.get("input_tokens", 0)
        run.output_tokens += usage.get("output_tokens", 0)
        run.model = (msg.response_metadata or {}).get("model_name", run.model)

        if not msg.tool_calls:  # model answered in text despite instructions: ask once more
            messages += [msg, HumanMessage(f"Call {submit_name} now.")]
            continue
        messages.append(msg)
        for call in msg.tool_calls:
            if call["name"] == submit_name:
                run.output = call.get("args") or {}
                run.seconds = time.perf_counter() - t0
                return run
            if call["name"] == "read_file" and read_file:
                args = call.get("args") or {}
                content = read_file(str(args.get("path", "")).lstrip("/"))
                result = (numbered(content, int(args.get("start_line") or 1),
                                   int(args["end_line"]) if args.get("end_line") else None)
                          if content is not None else "File not found.")
                run.tool_calls.append({"tool": "read_file", "path": args.get("path")})
            else:
                result = f"Unknown tool {call['name']}."
            messages.append(ToolMessage(result, tool_call_id=call["id"]))
    run.seconds = time.perf_counter() - t0
    return run


# ---------- the four roles ----------

def review_file(models, role: str, path: str, annotated_diff: str, pr_context: str = "",
                focus: str = "", read_file=None) -> AgentRun:
    """A specialist ('correctness' | 'security' | 'performance') or the generalist ('general')."""
    system = (prompts.GENERALIST if role == "general" else prompts.SPECIALISTS[role]) + prompts.COMMON_RULES
    user = (f"{pr_context}\n\nFile: {path}\n"
            + (f"Lead reviewer's note: {focus}\n" if focus else "")
            + f"\nDiff (new-file line numbers on the left):\n```\n{annotated_diff}\n```")
    return run_tool_agent(models, system, user, SUBMIT_FINDINGS, read_file, config.MAX_TOOL_ROUNDS)


def plan_review(models, files: list[dict], pr_context: str = "") -> AgentRun:
    """files: [{path, added, removed, preview}]"""
    listing = "\n\n".join(f"### {f['path']} (+{f['added']} / -{f['removed']})\n```\n{f['preview']}\n```" for f in files)
    return run_tool_agent(models, prompts.PLANNER, f"{pr_context}\n\nChanged files:\n\n{listing}", SUBMIT_PLAN)


def verify_findings(models, path: str, annotated_diff: str, findings: list[dict]) -> AgentRun:
    listing = json.dumps([{k: f[k] for k in ("id", "line", "severity", "category", "title", "explanation", "agents")}
                          for f in findings], ensure_ascii=False, indent=1)
    user = (f"File: {path}\n\nDiff:\n```\n{annotated_diff}\n```\n\nFindings to verify:\n{listing}")
    return run_tool_agent(models, prompts.VERIFIER, user, SUBMIT_VERDICTS)
