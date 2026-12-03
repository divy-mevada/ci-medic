"""Redis client, atomic deduplication locks, cooldowns, and job status tracking."""
import json
from datetime import datetime, timezone
from typing import Any, Dict, Literal, Optional

import redis

from app.core.config import settings

JobStatus = Literal["queued", "running", "fixed", "failed", "ignored"]


def get_redis_client(decode_responses: bool = True) -> redis.Redis:
    """
    Create a Redis client from settings.REDIS_URL.

    Note: Use `decode_responses=True` for JSON/string keys (dedupe, cooldown, status),
    and `decode_responses=False` for RQ queues/workers which store raw pickled bytes.
    """
    return redis.Redis.from_url(settings.REDIS_URL, decode_responses=decode_responses)


def is_bot_branch(branch: str) -> bool:
    """Loop guard: return True if the branch was created by CI-Medic itself."""
    return branch.strip().startswith(settings.BOT_BRANCH_PREFIX)


def _dedupe_key(repo: str, sha: str) -> str:
    return f"ci_medic:dedupe:{repo.lower().strip()}:{sha.strip()}"


def _cooldown_key(repo: str) -> str:
    return f"ci_medic:cooldown:{repo.lower().strip()}"


def _status_key(repo: str, sha: str) -> str:
    return f"ci_medic:status:{repo.lower().strip()}:{sha.strip()}"


def acquire_dedupe_lock(
    client: redis.Redis,
    repo: str,
    sha: str,
    ttl_seconds: Optional[int] = None,
) -> bool:
    """
    Atomically claim processing rights for (repo, sha) using SET NX EX.

    Returns True if this caller acquired the lock, False if already claimed.
    """
    ttl = ttl_seconds if ttl_seconds is not None else settings.DEDUPE_TTL_SECONDS
    acquired = client.set(_dedupe_key(repo, sha), "1", nx=True, ex=ttl)
    return bool(acquired)


def release_dedupe_lock(client: redis.Redis, repo: str, sha: str) -> None:
    """Release a dedupe lock (for example if enqueuing failed after locking)."""
    client.delete(_dedupe_key(repo, sha))


def acquire_repo_cooldown(
    client: redis.Redis,
    repo: str,
    cooldown_seconds: Optional[int] = None,
) -> bool:
    """
    Rate-limit processing per repository using an atomic TTL key.

    Returns True if the repo is clear to process (and starts cooldown),
    or False if the repo is currently in cooldown.
    """
    ttl = cooldown_seconds if cooldown_seconds is not None else settings.REPO_COOLDOWN_SECONDS
    if ttl <= 0:
        return True
    acquired = client.set(_cooldown_key(repo), "1", nx=True, ex=ttl)
    return bool(acquired)


def set_job_status(
    client: redis.Redis,
    repo: str,
    sha: str,
    status: JobStatus,
    branch: str = "",
    details: Optional[Dict[str, Any]] = None,
    ttl_seconds: Optional[int] = None,
) -> Dict[str, Any]:
    """Persist structured job status in Redis with an expiration TTL."""
    ttl = ttl_seconds if ttl_seconds is not None else settings.STATUS_TTL_SECONDS
    payload: Dict[str, Any] = {
        "repo": repo.lower().strip(),
        "sha": sha.strip(),
        "branch": branch,
        "status": status,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "details": details or {},
    }
    client.set(_status_key(repo, sha), json.dumps(payload), ex=ttl)
    return payload


def get_job_status(client: redis.Redis, repo: str, sha: str) -> Optional[Dict[str, Any]]:
    """Fetch the current job status payload for (repo, sha), or None if not found."""
    raw = client.get(_status_key(repo, sha))
    if not raw:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw)
