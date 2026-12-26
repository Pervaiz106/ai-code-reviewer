"""Minimal GitHub REST API client: read a PR, read files, post a review."""
import re

import requests

from . import config

API = "https://api.github.com"
PR_URL_RE = re.compile(r"github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)")


class GitHubError(RuntimeError):
    pass


def parse_pr_url(url: str) -> tuple[str, str, int]:
    m = PR_URL_RE.search(url or "")
    if not m:
        raise ValueError("Not a GitHub PR link. Expected https://github.com/<owner>/<repo>/pull/<number>")
    return m.group(1), m.group(2), int(m.group(3))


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
        r = self.s.request(method, f"{API}{path}", timeout=30, **kw)
        if r.status_code == 403 and r.headers.get("X-RateLimit-Remaining") == "0":
            raise GitHubError("GitHub rate limit reached. Set GITHUB_TOKEN to raise the limit to 5,000/hour.")
        if r.status_code == 404:
            raise GitHubError("Not found. Check the link, or set GITHUB_TOKEN for private repositories.")
        if r.status_code >= 400:
            raise GitHubError(f"GitHub API error {r.status_code}: {r.text[:300]}")
        return r

    def pull_request(self, owner, repo, number) -> dict:
        return self._request("GET", f"/repos/{owner}/{repo}/pulls/{number}").json()

    def pull_request_files(self, owner, repo, number) -> list[dict]:
        files, page = [], 1
        while True:
            batch = self._request("GET", f"/repos/{owner}/{repo}/pulls/{number}/files",
                                  params={"per_page": 100, "page": page}).json()
            files += batch
            if len(batch) < 100:
                return files
            page += 1

    def file_content(self, owner, repo, path, ref) -> str | None:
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
        reviews = self._request("GET", f"/repos/{owner}/{repo}/pulls/{number}/reviews",
                                params={"per_page": 100}).json()
        return [r.get("body") or "" for r in reviews]

    def post_review(self, owner, repo, number, commit_id, body, comments):
        """comments: [{"path", "line", "side": "RIGHT", "body"}]"""
        payload = {"commit_id": commit_id, "body": body, "event": "COMMENT", "comments": comments}
        return self._request("POST", f"/repos/{owner}/{repo}/pulls/{number}/reviews", json=payload).json()
