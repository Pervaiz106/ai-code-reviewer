"""High-level API used by the CLI, the web service, the MCP server and the evals."""
import time
from collections import defaultdict
from dataclasses import dataclass, field

from . import config, observability
from .diff_parser import parse_patch, split_unified_diff
from .github_client import GitHub, parse_pr_url
from .graph import build_review_graph
from .llm import ModelProvider
from .models import SEVERITY_ICON, Finding, filter_findings

MARKER = "<!-- ai-code-review:{sha} -->"


@dataclass
class ReviewResult:
    mode: str = "multi"
    verify: bool = True
    inline: list[Finding] = field(default_factory=list)      # comments on diff lines
    general: list[Finding] = field(default_factory=list)     # valid findings outside the diff
    dropped: list[dict] = field(default_factory=list)        # removed by the verifier, with reasons
    plan: dict = field(default_factory=dict)
    reviewed: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    usage: list[dict] = field(default_factory=list)          # one row per agent call
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0

    @property
    def incomplete(self) -> bool:
        """True if any agent failed: a partial review must never be reported as 'all clear'."""
        return any("failed" in n for n in self.notes)

    def usage_by_agent(self) -> dict:
        out = defaultdict(lambda: {"calls": 0, "tokens": 0, "cost_usd": 0.0})
        for u in self.usage:
            a = out[u["agent"]]
            a["calls"] += 1
            a["tokens"] += u["input_tokens"] + u["output_tokens"]
            a["cost_usd"] = round(a["cost_usd"] + observability.cost_usd(u["input_tokens"], u["output_tokens"]), 6)
        return dict(out)

    def to_dict(self) -> dict:
        return {"mode": self.mode, "verify": self.verify,
                "findings": [f.to_dict() for f in self.inline + self.general],
                "dropped_by_verifier": self.dropped, "plan": self.plan, "reviewed": self.reviewed,
                "skipped": self.skipped, "notes": self.notes, "usage_by_agent": self.usage_by_agent(),
                "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "cost_usd": round(self.cost_usd, 6), "seconds": round(self.seconds, 1),
                "incomplete": self.incomplete,
                "summary_markdown": format_summary(self)}


def skip_reason(path: str, status: str = "", has_patch: bool = True) -> str | None:
    if status == "removed":
        return "deleted"
    if not has_patch:
        return "binary or too large to diff"
    if path.split("/")[-1] in config.SKIP_NAMES or path.endswith(config.SKIP_SUFFIXES):
        return "generated or lock file"
    if any(f"/{d}" in f"/{path}" for d in config.SKIP_DIRS):
        return "vendored or build folder"
    return None


def prepare_files(files: list[dict]) -> tuple[list[dict], list[tuple[str, str]]]:
    """files: [{path, patch, status?}] → graph inputs + skipped list."""
    ready, skipped = [], []
    for f in files:
        reason = skip_reason(f["path"], f.get("status", ""), bool(f.get("patch")))
        if reason:
            skipped.append((f["path"], reason))
            continue
        if len(ready) >= config.MAX_FILES:
            skipped.append((f["path"], f"over the {config.MAX_FILES}-file limit"))
            continue
        patch = f["patch"][:config.MAX_PATCH_CHARS]
        parsed = parse_patch(patch)
        note = "\n(Diff truncated.)" if len(f["patch"]) > config.MAX_PATCH_CHARS else ""
        removed = sum(1 for line in patch.splitlines() if line.startswith("-") and not line.startswith("---"))
        ready.append({"path": f["path"], "annotated": parsed.annotated + note,
                      "added": sorted(parsed.added_lines), "context": sorted(parsed.context_lines),
                      "n_added": len(parsed.added_lines), "n_removed": removed})
    return ready, skipped


class Reviewer:
    def __init__(self, provider=None):
        self.provider = provider or ModelProvider()
        self.graph = build_review_graph(self.provider)

    def review_files(self, files: list[dict], pr_context: str = "", read_file=None,
                     mode: str | None = None, verify: bool | None = None, use_planner: bool = True) -> ReviewResult:
        mode = mode or config.REVIEW_MODE
        verify = config.VERIFY if verify is None else verify
        t0 = time.perf_counter()
        ready, skipped = prepare_files(files)
        result = ReviewResult(mode=mode, verify=verify and mode == "multi", skipped=skipped,
                              reviewed=[f["path"] for f in ready])
        if not ready:
            result.seconds = time.perf_counter() - t0
            return result
        self.provider.get("reviewer")   # fail fast on configuration errors (e.g. missing API key)
        out = self.graph.invoke(
            {"pr_context": pr_context, "files": ready},
            {"configurable": {"mode": mode, "verify": result.verify, "use_planner": use_planner,
                              "read_file": read_file},
             "max_concurrency": config.MAX_CONCURRENCY, "callbacks": observability.tracing_callbacks()})

        found = [Finding.from_record(d) for d in out.get("findings", [])]
        result.inline = filter_findings([f for f in found if f.placement == "inline"],
                                        config.MIN_SEVERITY, config.MIN_CONFIDENCE, config.MAX_COMMENTS)
        result.general = filter_findings([f for f in found if f.placement == "general"],
                                         config.MIN_SEVERITY, config.MIN_CONFIDENCE, 5)
        result.dropped = out.get("dropped", [])
        result.plan = out.get("plan", {})
        result.notes = out.get("notes", [])
        result.usage = out.get("usage", [])
        result.input_tokens = sum(u["input_tokens"] for u in result.usage)
        result.output_tokens = sum(u["output_tokens"] for u in result.usage)
        result.cost_usd = observability.cost_usd(result.input_tokens, result.output_tokens)
        result.seconds = time.perf_counter() - t0

        planned = sum(len(p.get("reviewers", [])) for p in result.plan.values())
        succeeded = sum(1 for u in result.usage if u["agent"] not in ("planner", "verifier"))
        if planned and not succeeded:
            raise RuntimeError("Every reviewer agent failed: " + (result.notes[-1] if result.notes else "unknown error"))
        return result

    def review_diff(self, diff_text: str, **kw) -> ReviewResult:
        files = [{"path": p, "patch": patch} for p, patch in split_unified_diff(diff_text)]
        return self.review_files(files, **kw)

    def review_pull_request(self, url: str, gh: GitHub | None = None, **kw) -> tuple[ReviewResult, dict]:
        gh = gh or GitHub()
        owner, repo, number = parse_pr_url(url)
        pr = gh.pull_request(owner, repo, number)
        sha = pr["head"]["sha"]
        files = [{"path": f["filename"], "patch": f.get("patch") or "", "status": f.get("status", "")}
                 for f in gh.pull_request_files(owner, repo, number)]
        context = f"Pull request: {pr.get('title', '')}\nDescription: {(pr.get('body') or 'none')[:1500]}"
        result = self.review_files(files, context,
                                   read_file=lambda path: gh.file_content(owner, repo, path, sha), **kw)
        return result, pr


# ---------- formatting & posting ----------

def format_comment(f: Finding) -> str:
    who = ", ".join(f.agents)
    body = (f"{SEVERITY_ICON[f.severity]} **{f.severity.capitalize()} · {f.category}: {f.title}**\n\n"
            f"{f.explanation}")
    if f.suggestion:
        body += f"\n\n**Suggested fix:**\n```\n{f.suggestion}\n```"
    tag = " · confirmed by verifier" if f.verified else ""
    return body + f"\n\n<sub>Found by: {who}{tag} · confidence {f.confidence:.0%}</sub>"


def format_summary(r: ReviewResult, head_sha: str = "") -> str:
    found = r.inline + r.general
    counts = {s: sum(1 for f in found if f.severity == s) for s in ("critical", "high", "medium", "low")}
    parts = [f"{SEVERITY_ICON[s]} {n} {s}" for s, n in counts.items() if n]
    lines = ["## 🤖 AI Code Review", "",
             ("Found " + ", ".join(parts) + ".") if parts
             else ("⚠️ Review incomplete: some agents failed (see notes)." if r.incomplete
                   else "✅ No significant issues found."), "",
             f"Mode: **{'multi-agent' if r.mode == 'multi' else 'single agent'}**"
             + (" + verifier" if r.verify else "")
             + f" · {len(r.reviewed)} file(s) · {len(r.usage)} agent calls · {r.seconds:.0f}s"]
    if r.incomplete and parts:
        lines.append("⚠️ Some agents failed, so this review may be incomplete (see notes).")
    if r.dropped:
        lines.append(f"The verifier removed {len(r.dropped)} likely false positive(s).")
    if r.general:
        lines += ["", "### Other findings", ""]
        lines += [f"- {SEVERITY_ICON[f.severity]} `{f.path}:{f.line}`: **{f.title}**. {f.explanation}"
                  for f in r.general]
    if r.skipped:
        lines += ["", "<details><summary>Skipped files</summary>", ""]
        lines += [f"- `{p}`: {why}" for p, why in r.skipped] + ["", "</details>"]
    if r.notes:
        lines += ["", "<details><summary>Review notes</summary>", ""] + [f"- {n}" for n in r.notes] + ["", "</details>"]
    lines += ["", "<sub>Automated review. It can be wrong, so use your judgment.</sub>"]
    if head_sha:
        lines.append(MARKER.format(sha=head_sha))
    return "\n".join(lines)


def post_review(gh: GitHub, url: str, result: ReviewResult, pr: dict) -> bool:
    """One GitHub review with inline comments. Skips commits that were already reviewed."""
    owner, repo, number = parse_pr_url(url)
    sha = pr["head"]["sha"]
    if any(MARKER.format(sha=sha) in b for b in gh.existing_review_bodies(owner, repo, number)):
        return False
    comments = [{"path": f.path, "line": f.line, "side": "RIGHT", "body": format_comment(f)} for f in result.inline]
    gh.post_review(owner, repo, number, sha, format_summary(result, sha), comments)
    return True
