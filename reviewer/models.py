"""Findings: validation, consolidation across agents, and filtering."""
from dataclasses import asdict, dataclass, field

SEVERITY_ORDER = {"low": 0, "medium": 1, "high": 2, "critical": 3}
CATEGORIES = ("bug", "security", "performance", "error-handling", "concurrency", "maintainability")
SEVERITY_ICON = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "🔵"}


@dataclass
class Finding:
    path: str
    line: int
    severity: str
    category: str
    title: str
    explanation: str
    suggestion: str = ""
    confidence: float = 0.0
    agents: list[str] = field(default_factory=list)   # which specialists reported it
    placement: str = "inline"                          # inline (on a diff line) | general (summary only)
    verified: bool = False                             # confirmed by the verifier agent
    id: str = ""

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_record(cls, d: dict) -> "Finding":
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


def from_llm(path: str, d: dict, agent: str) -> Finding | None:
    """Validate one finding produced by an LLM. Returns None if malformed."""
    try:
        f = Finding(path=path, line=int(d["line"]),
                    severity=str(d.get("severity", "")).lower().strip(),
                    category=str(d.get("category", "bug")).lower().strip(),
                    title=str(d["title"]).strip(),
                    explanation=str(d.get("explanation", "")).strip(),
                    suggestion=str(d.get("suggestion", "") or "").strip(),
                    confidence=float(d.get("confidence", 0.0)),
                    agents=[agent])
    except (KeyError, TypeError, ValueError):
        return None
    if f.severity not in SEVERITY_ORDER or not f.title or f.line < 1:
        return None
    if f.category not in CATEGORIES:
        f.category = "bug"
    f.confidence = max(0.0, min(1.0, f.confidence))
    return f


def _same_issue(a: Finding, b: Finding) -> bool:
    if a.path != b.path or abs(a.line - b.line) > 2:
        return False
    # Two reports from the same agent are two problems unless the titles say otherwise.
    if a.category == b.category and not set(a.agents) & set(b.agents):
        return True
    wa, wb = set(a.title.lower().split()), set(b.title.lower().split())
    return len(wa & wb) / max(1, min(len(wa), len(wb))) >= 0.5


def consolidate(findings: list[Finding]) -> list[Finding]:
    """Merge reports of the same issue from different agents.
    Independent agreement is evidence: each extra agent adds +0.1 confidence."""
    merged: list[Finding] = []
    for f in sorted(findings, key=lambda x: (-SEVERITY_ORDER[x.severity], -x.confidence)):
        twin = next((m for m in merged if _same_issue(m, f)), None)
        if twin is None:
            merged.append(Finding(**{**f.to_dict(), "agents": list(f.agents)}))
            continue
        new_agents = [a for a in f.agents if a not in twin.agents]
        twin.agents += new_agents
        if new_agents:
            twin.confidence = min(1.0, twin.confidence + 0.1 * len(new_agents))
        if not twin.suggestion and f.suggestion:
            twin.suggestion = f.suggestion
    for i, f in enumerate(merged, 1):
        f.id = f"F{i}"
    return merged


def filter_findings(findings: list[Finding], min_severity: str, min_confidence: float,
                    max_comments: int) -> list[Finding]:
    floor = SEVERITY_ORDER[min_severity]
    kept = [f for f in findings if SEVERITY_ORDER[f.severity] >= floor and f.confidence >= min_confidence]
    kept.sort(key=lambda f: (-SEVERITY_ORDER[f.severity], -f.confidence, f.path, f.line))
    return kept[:max_comments]
