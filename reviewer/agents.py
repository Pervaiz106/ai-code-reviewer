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


class NoAnswerError(RuntimeError):
    """The model never produced a usable submit_* call. Callers must not read this as 'nothing found'."""


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _read(read_file, args: dict) -> str:
    """Run one read_file call. Bad arguments or a failed fetch go back to the model as text."""
    try:
        content = read_file(str(args.get("path", "")).lstrip("/"))
    except Exception as e:
        return f"Could not read the file: {str(e)[:120]}"
    if content is None:
        return "File not found."
    return numbered(content, _int(args.get("start_line")) or 1, _int(args.get("end_line")))


def run_tool_agent(models, system: str, user: str, submit_tool: dict,
                   read_file: Callable[[str], str | None] | None = None,
                   max_rounds: int = 0) -> AgentRun:
    """Run an agent that may call read_file up to max_rounds times, then must call submit_tool.

    An answer without a valid submit call gets one retry, then NoAnswerError: silence is a failure,
    never an empty (= clean) result."""
    submit_name = submit_tool["function"]["name"]
    submit_key = submit_tool["function"]["parameters"]["required"][0]
    messages = [SystemMessage(system), HumanMessage(user)]
    run, t0 = AgentRun(), time.perf_counter()
    lookups_left = max_rounds if read_file else 0
    retried = False

    while True:
        final = lookups_left == 0
        tools = [submit_tool] if final else [READ_FILE, submit_tool]
        msg: AIMessage = _invoke(models, messages, tools, submit_name if final else "any")
        usage = msg.usage_metadata or {}
        run.input_tokens += usage.get("input_tokens", 0)
        run.output_tokens += usage.get("output_tokens", 0)
        run.model = (msg.response_metadata or {}).get("model_name", run.model)

        # A malformed tool call has no id to answer, and providers reject unanswered calls: drop it.
        messages.append(AIMessage("(malformed tool call)") if msg.invalid_tool_calls and not msg.tool_calls else msg)
        looked_up = False
        for call in msg.tool_calls:
            args = call.get("args") or {}
            if call["name"] == submit_name:
                if isinstance(args.get(submit_key), list):
                    run.output = args
                    run.seconds = time.perf_counter() - t0
                    return run
                result = f"Invalid: '{submit_key}' must be a list."
            elif call["name"] == "read_file" and not final:
                result = _read(read_file, args)
                run.tool_calls.append({"tool": "read_file", "path": args.get("path")})
                looked_up = True
            else:
                result = f"{call['name']} is not available."
            messages.append(ToolMessage(result, tool_call_id=call["id"]))

        if looked_up:
            lookups_left -= 1
        elif retried:
            raise NoAnswerError(f"model never called {submit_name} correctly")
        else:
            retried = True
            messages.append(HumanMessage(f"Call {submit_name} now."))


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
