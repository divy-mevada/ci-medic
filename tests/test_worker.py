"""Unit tests for RQ worker task execution with Phase 4 multi-agent orchestrator."""
from pathlib import Path
from typing import Optional

from app.agents.models import MultiAgentResult, RootCauseHypothesis, TriageReport
from app.core.redis import get_job_status
from app.worker.tasks import process_ci_failure
from tests.test_redis import FakeRedis


def test_worker_marks_job_fixed_when_orchestrator_verifies_patch():
    fake_redis = FakeRedis()
    payload = {
        "repo": "divy/ci-medic-demo",
        "clone_url": "https://github.com/divy/ci-medic-demo.git",
        "sha": "abc123",
        "branch": "main",
        "run_id": 42,
    }

    def fake_clone(url: str, sha: str, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)

    def fake_orchestrator(
        repo_path: Path,
        ci_logs: Optional[str] = None,
        install_deps: bool = False,
        open_pr_config: Optional[dict] = None,
        verbose: bool = True,
    ) -> MultiAgentResult:
        current = get_job_status(fake_redis, "divy/ci-medic-demo", "abc123")
        assert current is not None
        assert current["status"] == "running"
        return MultiAgentResult(
            verified=True,
            triage=TriageReport(error_type="ImportError", extracted_error="bad import"),
            hypothesis=RootCauseHypothesis(
                root_cause="Invalid math import",
                affected_files=["src/calculator.py"],
                fix_plan="Remove line 4",
            ),
            patch="diff --git a/src/calculator.py b/src/calculator.py\n",
            summary="Removed bad import",
            attempts_used=1,
            test_evidence="4 passed",
            pr_url="https://github.com/divy/ci-medic-demo/pull/5",
            pr_branch="ci-medic/fix-abc123",
            total_input_tokens=500,
            total_output_tokens=100,
            stopped_reason="completed",
        )

    result = process_ci_failure(
        payload,
        redis_client=fake_redis,
        orchestrator_fn=fake_orchestrator,
        clone_fn=fake_clone,
    )

    assert result["status"] == "fixed"
    saved = get_job_status(fake_redis, "divy/ci-medic-demo", "abc123")
    assert saved is not None
    assert saved["status"] == "fixed"
    assert saved["details"]["verified"] is True
    assert saved["details"]["tokens_used"] == 600
    assert saved["details"]["pr_url"] == "https://github.com/divy/ci-medic-demo/pull/5"


def test_worker_marks_job_failed_on_clone_error():
    fake_redis = FakeRedis()
    payload = {
        "repo": "divy/ci-medic-demo",
        "clone_url": "https://github.com/divy/ci-medic-demo.git",
        "sha": "deadbeef",
        "branch": "main",
        "run_id": 43,
    }

    def broken_clone(url: str, sha: str, dest: Path) -> None:
        raise RuntimeError("Repository not found")

    result = process_ci_failure(
        payload,
        redis_client=fake_redis,
        clone_fn=broken_clone,
    )

    assert result["status"] == "failed"
    saved = get_job_status(fake_redis, "divy/ci-medic-demo", "deadbeef")
    assert saved is not None
    assert saved["status"] == "failed"
    assert "Repository not found" in saved["details"]["error_message"]
