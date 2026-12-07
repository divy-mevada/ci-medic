"""Unit tests for Phase 5 structured logging and enhanced /health endpoint."""
import json
import logging

from fastapi.testclient import TestClient

from app.api.main import app
from app.api.routes import get_app_redis
from app.core.logging import (
    JsonFormatter,
    bind_log_context,
    clear_log_context,
)
from tests.test_redis import FakeRedis


def test_json_formatter_includes_context_and_clears_cleanly():
    formatter = JsonFormatter()
    record = logging.LogRecord(
        name="ci_medic.worker",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="Started job",
        args=(),
        exc_info=None,
    )

    token = bind_log_context(repo="divy/demo", sha="abc123", run_id=99)
    try:
        rendered = json.loads(formatter.format(record))
        assert rendered["level"] == "INFO"
        assert rendered["message"] == "Started job"
        assert rendered["repo"] == "divy/demo"
        assert rendered["sha"] == "abc123"
        assert rendered["run_id"] == 99
    finally:
        clear_log_context(token)

    rendered_after = json.loads(formatter.format(record))
    assert "repo" not in rendered_after


def test_health_endpoint_ok_and_degraded():
    fake_redis = FakeRedis()
    fake_redis.ping = lambda: True  # type: ignore[attr-defined]
    app.dependency_overrides[get_app_redis] = lambda: fake_redis

    client = TestClient(app)
    try:
        resp_ok = client.get("/health")
        assert resp_ok.status_code == 200
        body = resp_ok.json()
        assert body["status"] == "ok"
        assert body["redis"] == "connected"
        assert body["checks"]["redis"] == "ok"
        assert "uptime_seconds" in body

        def fail_ping():
            raise ConnectionError("redis unreachable")

        fake_redis.ping = fail_ping  # type: ignore[attr-defined]
        resp_err = client.get("/health")
        assert resp_err.status_code == 503
    finally:
        app.dependency_overrides.clear()
