"""FastAPI service: review API, GitHub webhook, metrics, health, and the web UI.

Run:  uvicorn app.main:app --reload          Docs: http://127.0.0.1:8000/docs
"""
import hashlib
import hmac
import logging
from pathlib import Path
from typing import Literal

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, model_validator

from reviewer import config, observability
from reviewer.github_client import GitHub, GitHubError
from reviewer.pipeline import Reviewer, post_review

log = logging.getLogger("reviewer")
STATIC = Path(__file__).parent / "static"
PR_ACTIONS = {"opened", "synchronize", "reopened", "ready_for_review"}

app = FastAPI(title="AI Code Reviewer", version="2.0",
              description="Multi-agent (LangGraph) code review: planner, parallel specialists, verifier.")
_reviewer: Reviewer | None = None


def get_reviewer() -> Reviewer:
    global _reviewer
    if _reviewer is None:
        _reviewer = Reviewer()
    return _reviewer


def set_reviewer(reviewer: Reviewer):
    """Used by tests to inject fake models."""
    global _reviewer
    _reviewer = reviewer


class ReviewRequest(BaseModel):
    diff: str | None = Field(None, max_length=400_000, description="Unified diff (output of git diff)")
    pr_url: str | None = Field(None, description="https://github.com/<owner>/<repo>/pull/<n>")
    mode: Literal["multi", "single"] = "multi"
    verify: bool = True
    post: bool = Field(False, description="Post the review on the PR (needs GITHUB_TOKEN with write access)")

    @model_validator(mode="after")
    def one_source(self):
        if bool(self.diff) == bool(self.pr_url):
            raise ValueError("Provide exactly one of 'diff' or 'pr_url'.")
        if self.post and not self.pr_url:
            raise ValueError("'post' only works with 'pr_url'.")
        return self


def _run(req: ReviewRequest) -> dict:
    reviewer = get_reviewer()
    if req.diff:
        result = reviewer.review_diff(req.diff, mode=req.mode, verify=req.verify)
        observability.record(result, "api-diff")
        return result.to_dict()
    gh = GitHub()
    result, pr = reviewer.review_pull_request(req.pr_url, gh=gh, mode=req.mode, verify=req.verify)
    observability.record(result, "api-pr")
    out = result.to_dict()
    if req.post:
        out["posted"] = post_review(gh, req.pr_url, result, pr)
    return out


@app.post("/api/review", summary="Review a diff or a GitHub pull request")
async def review(req: ReviewRequest):
    try:
        return await run_in_threadpool(_run, req)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except GitHubError as e:
        raise HTTPException(502, str(e)) from e
    except RuntimeError as e:   # e.g. missing API key
        raise HTTPException(503, str(e)) from e


def _review_and_post(pr_url: str):
    try:
        gh = GitHub()
        result, pr = get_reviewer().review_pull_request(pr_url, gh=gh)
        observability.record(result, "webhook")
        post_review(gh, pr_url, result, pr)
        log.info("Reviewed %s: %d findings", pr_url, len(result.inline) + len(result.general))
    except Exception:
        log.exception("Webhook review failed for %s", pr_url)


def _valid_signature(body: bytes, signature: str | None) -> bool:
    if not signature or not signature.startswith("sha256="):
        return False
    expected = hmac.new(config.WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.removeprefix("sha256="))


@app.post("/api/github/webhook", status_code=202, summary="GitHub webhook: reviews PRs automatically")
async def github_webhook(request: Request, background: BackgroundTasks,
                         x_github_event: str = Header(""), x_hub_signature_256: str | None = Header(None)):
    if not config.WEBHOOK_SECRET:
        raise HTTPException(503, "WEBHOOK_SECRET is not configured.")
    body = await request.body()
    if not _valid_signature(body, x_hub_signature_256):
        raise HTTPException(401, "Invalid signature.")
    if x_github_event == "ping":
        return {"ok": True, "message": "pong"}
    if x_github_event != "pull_request":
        return {"ok": True, "ignored": x_github_event}
    payload = await request.json()
    pr = payload.get("pull_request") or {}
    if payload.get("action") not in PR_ACTIONS or pr.get("draft"):
        return {"ok": True, "ignored": payload.get("action")}
    background.add_task(_review_and_post, pr["html_url"])
    return {"ok": True, "queued": pr["html_url"]}


@app.get("/api/metrics", summary="Review counts, tokens, cost and latency")
def metrics():
    return observability.summary()


@app.get("/api/config", summary="Active models and settings")
def active_config():
    return {"provider": config.LLM_PROVIDER, "reviewer_model": config.REVIEWER_MODEL,
            "planner_model": config.PLANNER_MODEL, "verifier_model": config.VERIFIER_MODEL,
            "default_mode": config.REVIEW_MODE, "verify": config.VERIFY,
            "min_severity": config.MIN_SEVERITY, "min_confidence": config.MIN_CONFIDENCE}


@app.get("/health", summary="Liveness/readiness probe")
def health():
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")
