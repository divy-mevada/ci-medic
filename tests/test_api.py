"""Unit tests for FastAPI webhook server, HMAC verification, and dedupe/loop guards."""
import json
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi.testclient import TestClient

from app.api.main import app
from app.api.routes import WORKER_TASK_PATH, get_app_redis, get_job_queue
from app.api.security import compute_github_signature, verify_github_signature
from app.core.config import settings
from tests.test_redis import FakeRedis


class FakeQueue:
    """In-memory RQ Queue stand-in recording enqueued jobs."""

    def __init__(self) -> None:
        self.enqueued: List[Dict[str, Any]] = []

    def enqueue(self, func_path: str, payload: Dict[str, Any], **kwargs: Any):
        job_id = f"job-{len(self.enqueued) + 1}"
        self.enqueued.append({"func_path": func_path, "payload": payload, "kwargs": kwargs})
        return SimpleNamespace(id=job_id)


def _sample_workflow_payload(
    action: str = "completed",
    conclusion: str = "failure",
    branch: str = "main",
    sha: str = "abc123def",
    repo: str = "divy/ci-medic-demo",
) -> bytes:
    data = {
        "action": action,
        "workflow_run": {
            "id": 999001,
            "conclusion": conclusion,
            "head_branch": branch,
            "head_sha": sha,
            "html_url": f"https://github.com/{repo}/actions/runs/999001",
        },
        "repository": {
            "full_name": repo,
            "clone_url": f"https://github.com/{repo}.git",
        },
    }
    return json.dumps(data).encode("utf-8")


@pytest.fixture()
def api_client(monkeypatch):
    fake_redis = FakeRedis()
    fake_redis.ping = lambda: True  # type: ignore[attr-defined]
    fake_queue = FakeQueue()

    monkeypatch.setattr(settings, "GITHUB_WEBHOOK_SECRET", "test-secret-123")
    monkeypatch.setattr(settings, "ENV", "production")

    app.dependency_overrides[get_app_redis] = lambda: fake_redis
    app.dependency_overrides[get_job_queue] = lambda: fake_queue

    client = TestClient(app)
    yield client, fake_redis, fake_queue
    app.dependency_overrides.clear()


def test_hmac_signature_helper():
    body = b'{"hello":"world"}'
    sig = compute_github_signature(body, "mysecret")
    assert verify_github_signature(body, sig, "mysecret") is True
    assert verify_github_signature(body, "sha256=wrong", "mysecret") is False
    assert verify_github_signature(body + b" ", sig, "mysecret") is False


def test_webhook_rejects_invalid_signature(api_client):
    client, _, fake_queue = api_client
    body = _sample_workflow_payload()

    resp = client.post(
        "/webhook",
        content=body,
        headers={
            "X-GitHub-Event": "workflow_run",
            "X-Hub-Signature-256": "sha256=badsignature",
        },
    )
    assert resp.status_code == 401
    assert len(fake_queue.enqueued) == 0


def test_webhook_enqueues_failed_run_and_dedupes(api_client):
    client, _, fake_queue = api_client
    body = _sample_workflow_payload(sha="sha-111")
    sig = compute_github_signature(body, "test-secret-123")
    headers = {"X-GitHub-Event": "workflow_run", "X-Hub-Signature-256": sig}

    # First delivery should enqueue and set queued status
    resp1 = client.post("/webhook", content=body, headers=headers)
    assert resp1.status_code == 202
    assert resp1.json()["status"] == "queued"
    assert len(fake_queue.enqueued) == 1
    assert fake_queue.enqueued[0]["func_path"] == WORKER_TASK_PATH

    # Status endpoint should report queued
    status_resp = client.get("/status/divy/ci-medic-demo/sha-111")
    assert status_resp.status_code == 200
    assert status_resp.json()["status"] == "queued"

    # Second identical delivery should be deduplicated
    resp2 = client.post("/webhook", content=body, headers=headers)
    assert resp2.status_code == 202
    assert resp2.json()["reason"] == "duplicate_failure"
    assert len(fake_queue.enqueued) == 1


def test_webhook_ignores_bot_branch_and_non_failures(api_client):
    client, _, fake_queue = api_client

    # Bot branch must be ignored (loop guard)
    bot_body = _sample_workflow_payload(branch="ci-medic/fix-sha-111")
    bot_sig = compute_github_signature(bot_body, "test-secret-123")
    resp_bot = client.post(
        "/webhook",
        content=bot_body,
        headers={"X-GitHub-Event": "workflow_run", "X-Hub-Signature-256": bot_sig},
    )
    assert resp_bot.json()["reason"] == "bot_branch_loop_guard"

    # Passing workflow_run must be ignored
    pass_body = _sample_workflow_payload(conclusion="success")
    pass_sig = compute_github_signature(pass_body, "test-secret-123")
    resp_pass = client.post(
        "/webhook",
        content=pass_body,
        headers={"X-GitHub-Event": "workflow_run", "X-Hub-Signature-256": pass_sig},
    )
    assert resp_pass.json()["reason"] == "not_a_failed_workflow_run"
    assert len(fake_queue.enqueued) == 0


def test_webhook_enforces_repo_cooldown_without_burning_dedupe(api_client):
    client, fake_redis, fake_queue = api_client

    # Commit 1 enqueues and starts cooldown
    body1 = _sample_workflow_payload(sha="sha-aaa")
    sig1 = compute_github_signature(body1, "test-secret-123")
    r1 = client.post(
        "/webhook",
        content=body1,
        headers={"X-GitHub-Event": "workflow_run", "X-Hub-Signature-256": sig1},
    )
    assert r1.json()["status"] == "queued"

    # Commit 2 within cooldown is ignored, and its dedupe lock is released
    body2 = _sample_workflow_payload(sha="sha-bbb")
    sig2 = compute_github_signature(body2, "test-secret-123")
    r2 = client.post(
        "/webhook",
        content=body2,
        headers={"X-GitHub-Event": "workflow_run", "X-Hub-Signature-256": sig2},
    )
    assert r2.json()["reason"] == "repo_cooldown"
    assert len(fake_queue.enqueued) == 1
    assert "ci_medic:dedupe:divy/ci-medic-demo:sha-bbb" not in fake_redis.store
