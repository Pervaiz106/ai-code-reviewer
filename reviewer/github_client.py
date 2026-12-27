"""Minimal GitHub REST API client: read a PR, read files, post a review."""
import re
from urllib.parse import quote

import requests

from . import config

API = "https://api.github.com"
PR_URL_RE = re.compile(r"github\.com/([\w-]+)/([\w.-]+)/pull/(\d+)")


class GitHubError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def parse_pr_url(url: str) -> tuple[str, str, int]:
    m = PR_URL_RE.search(url or "")
    if not m or m.group(2) in (".", ".."):
        raise ValueError("Not a GitHub PR link. Expected https://github.com/<owner>/<repo>/pull/<number>")
    return m.group(1), m.group(2), int(m.group(3))


def safe_repo_path(path: str) -> str | None:
    """URL-safe path inside the repository, or None if it tries to leave it.

    The path comes from an LLM that reads untrusted PR text. Unchecked, '../../other-repo/contents/.env'
    would be resolved into another repository's URL and fetched with the bot's own token."""
    parts = [p for p in path.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return None
    return quote("/".join(parts), safe="/")


class GitHub:
    def __init__(self, token: str | None = None):
        self.s = requests.Session()
        self.s.headers.update({"Accept": "application/vnd.github+json",
                               "X-GitHub-Api-Version": "2022-11-28",
                               "User-Agent": "ai-code-reviewer"})
        token = token if token is not None else config.GITHUB_TOKEN
        if token:
            self.s.headers["Authorization"] = f"Bearer {token}"
        self._file_cache: dict[tuple[str, str], str | None] = {}

    def _request(self, method, path, **kw):
        try:
            r = self.s.request(method, f"{API}{path}", timeout=30, **kw)
        except requests.RequestException as e:
            raise GitHubError(f"Could not reach GitHub: {e}") from e
        if r.status_code == 403 and r.headers.get("X-RateLimit-Remaining") == "0":
            raise GitHubError("GitHub rate limit reached. Set GITHUB_TOKEN to raise the limit to 5,000/hour.", 403)
        if r.status_code == 404:
            raise GitHubError("Not found. Check the link, or set GITHUB_TOKEN for private repositories.", 404)
        if r.status_code >= 400:
            raise GitHubError(f"GitHub API error {r.status_code}: {r.text[:300]}", r.status_code)
        return r

    def pull_request(self, owner, repo, number) -> dict:
        return self._request("GET", f"/repos/{owner}/{repo}/pulls/{number}").json()

    def _all_pages(self, path) -> list[dict]:
        items, page = [], 1
        while True:
            batch = self._request("GET", path, params={"per_page": 100, "page": page}).json()
            items += batch
            if len(batch) < 100:
                return items
            page += 1

    def pull_request_files(self, owner, repo, number) -> list[dict]:
        return self._all_pages(f"/repos/{owner}/{repo}/pulls/{number}/files")

    def file_content(self, owner, repo, path, ref) -> str | None:
        path = safe_repo_path(path)
        if path is None:
            return None
        key = (path, ref)
        if key not in self._file_cache:
            try:
                r = self._request("GET", f"/repos/{owner}/{repo}/contents/{path}", params={"ref": ref},
                                  headers={"Accept": "application/vnd.github.raw"})
                self._file_cache[key] = r.text
            except GitHubError:
                self._file_cache[key] = None
        return self._file_cache[key]

    def existing_review_bodies(self, owner, repo, number) -> list[str]:
        return [r.get("body") or "" for r in self._all_pages(f"/repos/{owner}/{repo}/pulls/{number}/reviews")]

    def post_review(self, owner, repo, number, commit_id, body, comments):
        """comments: [{"path", "line", "side": "RIGHT", "body"}]"""
        payload = {"commit_id": commit_id, "body": body, "event": "COMMENT", "comments": comments}
        return self._request("POST", f"/repos/{owner}/{repo}/pulls/{number}/reviews", json=payload).json()
