"""Unit tests for Redis deduplication locks, cooldowns, loop guard, and status tracking."""
from typing import Any, Dict, Optional

from app.core.redis import (
    acquire_dedupe_lock,
    acquire_repo_cooldown,
    get_job_status,
    is_bot_branch,
    release_dedupe_lock,
    set_job_status,
)


class FakeRedis:
    """Minimal in-memory Redis double implementing SET NX EX, GET, and DELETE."""

    def __init__(self) -> None:
        self.store: Dict[str, str] = {}
        self.ttls: Dict[str, Optional[int]] = {}

    def set(
        self,
        key: str,
        value: str,
        nx: bool = False,
        ex: Optional[int] = None,
    ) -> bool:
        if nx and key in self.store:
            return False
        self.store[key] = value
        self.ttls[key] = ex
        return True

    def get(self, key: str) -> Optional[str]:
        return self.store.get(key)

    def delete(self, key: str) -> int:
        existed = key in self.store
        self.store.pop(key, None)
        self.ttls.pop(key, None)
        return 1 if existed else 0


def test_bot_branch_loop_guard():
    assert is_bot_branch("ci-medic/fix-abc123") is True
    assert is_bot_branch("main") is False
    assert is_bot_branch("feature/login") is False


def test_dedupe_lock_is_atomic_and_releasable():
    r = FakeRedis()

    # First webhook for owner/repo@sha1 acquires lock
    assert acquire_dedupe_lock(r, "Owner/Repo", "abc123", ttl_seconds=600) is True
    # Duplicate webhook for same repo@sha (even different casing) is rejected
    assert acquire_dedupe_lock(r, "owner/repo", "abc123", ttl_seconds=600) is False
    # Different SHA on same repo succeeds
    assert acquire_dedupe_lock(r, "owner/repo", "def456", ttl_seconds=600) is True

    # Releasing allows re-acquisition
    release_dedupe_lock(r, "owner/repo", "abc123")
    assert acquire_dedupe_lock(r, "owner/repo", "abc123", ttl_seconds=600) is True


def test_repo_cooldown_blocks_burst_jobs():
    r = FakeRedis()

    assert acquire_repo_cooldown(r, "owner/repo", cooldown_seconds=60) is True
    assert acquire_repo_cooldown(r, "owner/repo", cooldown_seconds=60) is False
    # Different repo has its own independent cooldown
    assert acquire_repo_cooldown(r, "owner/other-repo", cooldown_seconds=60) is True


def test_job_status_state_transitions():
    r = FakeRedis()

    assert get_job_status(r, "owner/repo", "abc123") is None

    set_job_status(r, "owner/repo", "abc123", status="queued", branch="main")
    queued = get_job_status(r, "owner/repo", "abc123")
    assert queued is not None
    assert queued["status"] == "queued"
    assert queued["branch"] == "main"

    set_job_status(
        r,
        "owner/repo",
        "abc123",
        status="fixed",
        branch="main",
        details={"steps_used": 6, "verified": True},
    )
    fixed = get_job_status(r, "owner/repo", "abc123")
    assert fixed is not None
    assert fixed["status"] == "fixed"
    assert fixed["details"]["verified"] is True
