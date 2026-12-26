import hashlib
import hmac
import json

from fastapi.testclient import TestClient

from app import main
from reviewer.pipeline import Reviewer
from tests.helpers import SQL_DIFF, fake, finding, plan, submit


def client():
    _, provider = fake(planner=plan([{"path": "app/users.py", "reviewers": ["security"]}]),
                       security=submit([finding(6, "critical", "security", "SQL injection")]))
    main.set_reviewer(Reviewer(provider))
    return TestClient(main.app)


def sign(body: bytes) -> str:
    return "sha256=" + hmac.new(b"test-secret", body, hashlib.sha256).hexdigest()


def test_review_diff_and_metrics():
    c = client()
    r = c.post("/api/review", json={"diff": SQL_DIFF, "verify": False})
    assert r.status_code == 200
    body = r.json()
    assert body["findings"][0]["agents"] == ["security"] and body["plan"]["README.md"]["reviewers"] == []
    assert "summary_markdown" in body and body["usage_by_agent"]["security"]["calls"] == 1
    assert c.get("/api/metrics").json()["reviews"] == 1


def test_request_validation():
    c = client()
    assert c.post("/api/review", json={}).status_code == 422
    assert c.post("/api/review", json={"diff": "x", "pr_url": "y"}).status_code == 422
    assert c.post("/api/review", json={"diff": SQL_DIFF, "post": True}).status_code == 422


def test_webhook_security_and_routing():
    c = client()
    ping = json.dumps({"zen": "hi"}).encode()
    assert c.post("/api/github/webhook", content=ping, headers={"X-GitHub-Event": "ping"}).status_code == 401
    bad = {"X-GitHub-Event": "ping", "X-Hub-Signature-256": "sha256=deadbeef"}
    assert c.post("/api/github/webhook", content=ping, headers=bad).status_code == 401
    ok = c.post("/api/github/webhook", content=ping, headers={"X-GitHub-Event": "ping", "X-Hub-Signature-256": sign(ping)})
    assert ok.status_code == 202 and ok.json()["message"] == "pong"
    draft = json.dumps({"action": "opened", "pull_request": {"draft": True, "html_url": "u"}}).encode()
    r = c.post("/api/github/webhook", content=draft,
               headers={"X-GitHub-Event": "pull_request", "X-Hub-Signature-256": sign(draft)})
    assert r.json()["ignored"] == "opened"


def test_webhook_queues_review(monkeypatch):
    queued = []
    monkeypatch.setattr(main, "_review_and_post", lambda url: queued.append(url))
    c = client()
    body = json.dumps({"action": "synchronize",
                       "pull_request": {"draft": False, "html_url": "https://github.com/a/b/pull/1"}}).encode()
    r = c.post("/api/github/webhook", content=body,
               headers={"X-GitHub-Event": "pull_request", "X-Hub-Signature-256": sign(body)})
    assert r.status_code == 202 and queued == ["https://github.com/a/b/pull/1"]


def test_health_config_ui():
    c = client()
    assert c.get("/health").json() == {"status": "ok"}
    assert c.get("/api/config").json()["default_mode"] in ("multi", "single")
    assert c.get("/").status_code == 200
