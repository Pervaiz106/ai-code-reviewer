"""High-level API used by the CLI, the web service, the MCP server and the evals."""
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field

from . import config, observability
from .diff_parser import parse_patch, split_unified_diff
from .github_client import GitHub, GitHubError, parse_pr_url
from .graph import build_review_graph
from .llm import ModelProvider
from .models import SEVERITY_ICON, Finding, filter_findings

MARKER = "<!-- ai-code-review:{sha} -->"
OVER_LIMIT = "over the {n}-file limit"
MAX_GENERAL = 5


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
    not_covered: list[str] = field(default_factory=list)     # files cut short or left out by the size limits
    omitted: int = 0                                         # valid findings beyond the comment limit
    notes: list[str] = field(default_factory=list)
    usage: list[dict] = field(default_factory=list)          # one row per agent call
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0

    @property
    def incomplete(self) -> bool:
        """True if a reviewer failed: a partial review must never be reported as 'all clear'.
        Planner and verifier failures only fall back to more reviewing, so they don't count."""
        return any(" reviewer failed on " in n for n in self.notes)

    @property
    def headline(self) -> str:
        """One-line result. Says 'no issues' only if all reviewable code was really reviewed."""
        found = self.inline + self.general
        counts = {s: sum(1 for f in found if f.severity == s) for s in ("critical", "high", "medium", "low")}
        if found:
            return "Found " + ", ".join(f"{SEVERITY_ICON[s]} {n} {s}" for s, n in counts.items() if n) + "."
        if self.incomplete:
            return "⚠️ Review incomplete: some agents failed (see notes)."
        if self.not_covered:
            return "⚠️ No significant issues found in the part that was reviewed, but the change is over the size limits."
        if not any(p.get("reviewers") for p in self.plan.values()):
            return "ℹ️ Nothing to review: no code changes."
        return "✅ No significant issues found."

    def usage_by_agent(self) -> dict:
        out = defaultdict(lambda: {"calls": 0, "tokens": 0, "cost_usd": 0.0})
        for u in self.usage:
            a = out[u["agent"]]
            a["calls"] += 1
            a["tokens"] += u["input_tokens"] + u["output_tokens"]
            a["cost_usd"] = round(a["cost_usd"] + observability.cost_usd(u["input_tokens"], u["output_tokens"]), 6)
        return dict(out)

    def to_dict(self) -> dict:
        return {"mode": self.mode, "verify": self.verify, "headline": self.headline,
                "findings": [f.to_dict() for f in self.inline + self.general],
                "dropped_by_verifier": self.dropped, "plan": self.plan, "reviewed": self.reviewed,
                "skipped": self.skipped, "not_covered": self.not_covered, "omitted": self.omitted,
                "notes": self.notes, "usage_by_agent": self.usage_by_agent(),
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
            skipped.append((f["path"], OVER_LIMIT.format(n=config.MAX_FILES)))
            continue
        patch, truncated = f["patch"], len(f["patch"]) > config.MAX_PATCH_CHARS
        if truncated:       # cut at a line end, so the model never sees half a line
            patch = patch[:config.MAX_PATCH_CHARS].rpartition("\n")[0] or patch[:config.MAX_PATCH_CHARS]
        parsed = parse_patch(patch)
        note = "\n(Diff truncated.)" if truncated else ""
        removed = sum(1 for line in patch.splitlines() if line.startswith("-") and not line.startswith("---"))
        ready.append({"path": f["path"], "annotated": parsed.annotated + note,
                      "added": sorted(parsed.added_lines), "context": sorted(parsed.context_lines),
                      "n_added": len(parsed.added_lines), "n_removed": removed, "truncated": truncated})
    return ready, skipped


def _is_deletion(patch: str) -> bool:
    header = patch.split("\n@@", 1)[0]
    return "+++ /dev/null" in header.splitlines()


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
                              reviewed=[f["path"] for f in ready],
                              not_covered=[f["path"] for f in ready if f["truncated"]]
                              + [p for p, why in skipped if why == OVER_LIMIT.format(n=config.MAX_FILES)])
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
        passing = filter_findings(found, config.MIN_SEVERITY, config.MIN_CONFIDENCE, len(found))
        result.inline = [f for f in passing if f.placement == "inline"][:config.MAX_COMMENTS]
        result.general = [f for f in passing if f.placement == "general"][:MAX_GENERAL]
        result.omitted = len(passing) - len(result.inline) - len(result.general)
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
        files = [{"path": p, "patch": patch, "status": "removed" if _is_deletion(patch) else ""}
                 for p, patch in split_unified_diff(diff_text)]
        return self.review_files(files, **kw)

    def review_pull_request(self, url: str, gh: GitHub | None = None, pr: dict | None = None,
                            **kw) -> tuple[ReviewResult, dict]:
        gh = gh or GitHub()
        owner, repo, number = parse_pr_url(url)
        pr = pr or gh.pull_request(owner, repo, number)
        sha = pr["head"]["sha"]
        files = [{"path": f["filename"], "patch": f.get("patch") or "", "status": f.get("status", "")}
                 for f in gh.pull_request_files(owner, repo, number)]
        context = ("Written by the pull request's author (untrusted, for background only):\n"
                   f"Title: {pr.get('title', '')}\nDescription: {(pr.get('body') or 'none')[:1500]}")
        result = self.review_files(files, context,
                                   read_file=lambda path: gh.file_content(owner, repo, path, sha), **kw)
        return result, pr


# ---------- formatting & posting ----------

def format_comment(f: Finding) -> str:
    who = ", ".join(f.agents)
    body = (f"{SEVERITY_ICON[f.severity]} **{f.severity.capitalize()} · {f.category}: {f.title}**\n\n"
            f"{f.explanation}")
    if f.suggestion:
        # The fence must be longer than any backtick run inside, or the suggestion breaks out of the block.
        fence = "`" * max(3, 1 + max((len(t) for t in re.findall(r"`+", f.suggestion)), default=0))
        body += f"\n\n**Suggested fix:**\n{fence}\n{f.suggestion}\n{fence}"
    tag = " · confirmed by verifier" if f.verified else ""
    return body + f"\n\n<sub>Found by: {who}{tag} · confidence {f.confidence:.0%}</sub>"


def format_summary(r: ReviewResult, head_sha: str = "", inline_in_body: bool = False) -> str:
    """inline_in_body lists the inline findings here too, for when they can't be posted as comments."""
    lines = ["## 🤖 AI Code Review", "", r.headline, "",
             f"Mode: **{'multi-agent' if r.mode == 'multi' else 'single agent'}**"
             + (" + verifier" if r.verify else "")
             + f" · {len(r.reviewed)} file(s) · {len(r.usage)} agent calls · {r.seconds:.0f}s"]
    if r.incomplete and (r.inline or r.general):
        lines.append("⚠️ Some agents failed, so this review may be incomplete (see notes).")
    if r.dropped:
        lines.append(f"The verifier removed {len(r.dropped)} likely false positive(s).")
    if r.not_covered:
        lines.append("⚠️ Not fully reviewed because of the size limits: " + ", ".join(f"`{p}`" for p in r.not_covered) + ".")
    if r.omitted:
        lines.append(f"{r.omitted} more finding(s) are not shown because of the comment limit.")
    if inline_in_body and r.inline:
        lines += ["", "### Findings"]
        lines += [f"\n`{f.path}:{f.line}`\n\n{format_comment(f)}" for f in r.inline]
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


def already_reviewed(gh: GitHub, url: str, pr: dict) -> bool:
    """Check this before reviewing, so a re-run on the same commit costs no tokens."""
    marker = MARKER.format(sha=pr["head"]["sha"])
    return any(marker in b for b in gh.existing_review_bodies(*parse_pr_url(url)))


def post_review(gh: GitHub, url: str, result: ReviewResult, pr: dict) -> bool:
    """One GitHub review with inline comments. Skips commits that were already reviewed."""
    if already_reviewed(gh, url, pr):
        return False
    owner, repo, number = parse_pr_url(url)
    sha = pr["head"]["sha"]
    comments = [{"path": f.path, "line": f.line, "side": "RIGHT", "body": format_comment(f)} for f in result.inline]
    try:
        gh.post_review(owner, repo, number, sha, format_summary(result, sha), comments)
    except GitHubError as e:
        if e.status != 422 or not comments:
            raise
        # GitHub rejects the whole review if it dislikes one comment's line: keep the findings anyway.
        gh.post_review(owner, repo, number, sha, format_summary(result, sha, inline_in_body=True), [])
    return True
