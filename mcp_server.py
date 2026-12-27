"""MCP server: lets Claude Desktop, IDE assistants or other agents request a multi-agent code review.

  python mcp_server.py           # stdio (Claude Desktop and most clients)
  python mcp_server.py --http    # streamable HTTP on http://127.0.0.1:8002/mcp

Tools are read-only: they return findings and never post to GitHub.
"""
import sys
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from reviewer.pipeline import Reviewer

server = MCPServer(name="ai-code-reviewer",
                   instructions="Multi-agent code review. Give a unified diff (git diff output) or a GitHub PR link. "
                                "Returns findings with severity, line, explanation, suggested fix and which agents found them.")
_reviewer: Reviewer | None = None


def reviewer() -> Reviewer:
    global _reviewer
    if _reviewer is None:
        _reviewer = Reviewer()
    return _reviewer


def _compact(result) -> dict:
    d = result.to_dict()
    return {k: d[k] for k in ("headline", "findings", "dropped_by_verifier", "plan", "skipped", "not_covered", "omitted", "notes",
                              "cost_usd", "seconds", "summary_markdown")}


@server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
def review_diff(diff: str, mode: Literal["multi", "single"] = "multi", verify: bool = True) -> dict:
    """Review a unified diff (e.g. output of `git diff`). mode: 'multi' (default) or 'single'."""
    return _compact(reviewer().review_diff(diff, mode=mode, verify=verify))


@server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
def review_pull_request(pr_url: str, mode: Literal["multi", "single"] = "multi", verify: bool = True) -> dict:
    """Review a GitHub pull request by link. Does not post anything to GitHub."""
    result, _ = reviewer().review_pull_request(pr_url, mode=mode, verify=verify)
    return _compact(result)


if __name__ == "__main__":
    if "--http" in sys.argv:
        server.run(transport="streamable-http", host="127.0.0.1", port=8002)
    else:
        server.run()
