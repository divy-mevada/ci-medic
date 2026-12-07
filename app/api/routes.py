"""FastAPI routes for GitHub webhooks, job status lookup, and health checks."""
import json
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel
from rq import Queue

from app.api.security import verify_github_signature
from app.core.config import settings
from app.core.logging import get_logger
from app.core.redis import (
    acquire_dedupe_lock,
    acquire_repo_cooldown,
    get_job_status,
    get_redis_client,
    is_bot_branch,
    release_dedupe_lock,
    set_job_status,
)

router = APIRouter()
logger = get_logger("api")
_START_TIME = time.monotonic()

WORKER_TASK_PATH = "app.worker.tasks.process_ci_failure"


class CIJobPayload(BaseModel):
    """Normalized job payload passed from webhook to RQ worker."""

    repo: str
    clone_url: str
    sha: str
    branch: str
    run_id: int
    html_url: str = ""


def get_app_redis():
    """Dependency returning decoded-string Redis client for locks/status."""
    return get_redis_client(decode_responses=True)


def get_job_queue() -> Queue:
    """Dependency returning the RQ queue backed by raw-bytes Redis client."""
    conn = get_redis_client(decode_responses=False)
    return Queue("ci-medic", connection=conn)


@router.get("/health")
def health_check(redis_client=Depends(get_app_redis)) -> Dict[str, Any]:
    """Verify API and Redis connectivity for load balancers and uptime monitors."""
    try:
        redis_client.ping()
    except Exception as exc:
        logger.error("Health check failed: Redis unreachable", extra={"error": str(exc)})
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"status": "degraded", "checks": {"redis": f"error: {exc}"}},
        ) from exc

    return {
        "status": "ok",
        "env": settings.ENV,
        "version": "0.1.0",
        "redis": "connected",
        "checks": {"redis": "ok"},
        "uptime_seconds": round(time.monotonic() - _START_TIME, 2),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/status/{owner}/{repo}/{sha}")
def job_status(
    owner: str,
    repo: str,
    sha: str,
    redis_client=Depends(get_app_redis),
) -> Dict[str, Any]:
    """Inspect the latest processing state for a repository commit SHA."""
    full_repo = f"{owner}/{repo}"
    record = get_job_status(redis_client, full_repo, sha)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No job record found for {full_repo}@{sha}",
        )
    return record


@router.post("/webhook", status_code=status.HTTP_202_ACCEPTED)
async def github_webhook(
    request: Request,
    x_github_event: Optional[str] = Header(default=None),
    x_hub_signature_256: Optional[str] = Header(default=None),
    redis_client=Depends(get_app_redis),
    job_queue: Queue = Depends(get_job_queue),
) -> Dict[str, Any]:
    """Receive GitHub Actions webhooks, validate HMAC, deduplicate, and enqueue fix jobs."""
    raw_body = await request.body()

    if settings.GITHUB_WEBHOOK_SECRET:
        if not verify_github_signature(
            raw_body, x_hub_signature_256, settings.GITHUB_WEBHOOK_SECRET
        ):
            logger.warning("Rejected webhook with invalid HMAC signature")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing GitHub webhook signature.",
            )
    elif settings.ENV != "development":
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="GITHUB_WEBHOOK_SECRET is not configured.",
        )

    if x_github_event == "ping":
        return {"status": "pong"}

    if x_github_event != "workflow_run":
        return {"status": "ignored", "reason": f"unsupported_event:{x_github_event}"}

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid JSON payload: {exc}",
        ) from exc

    action = payload.get("action")
    workflow_run = payload.get("workflow_run") or {}
    repository = payload.get("repository") or {}

    if action != "completed" or workflow_run.get("conclusion") != "failure":
        return {"status": "ignored", "reason": "not_a_failed_workflow_run"}

    repo_name = repository.get("full_name", "")
    clone_url = repository.get("clone_url", "")
    sha = workflow_run.get("head_sha", "")
    branch = workflow_run.get("head_branch", "")
    run_id = int(workflow_run.get("id", 0))
    html_url = workflow_run.get("html_url", "")

    if not repo_name or not sha or not run_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing repository.full_name, workflow_run.head_sha, or workflow_run.id.",
        )

    if is_bot_branch(branch):
        logger.info("Ignored bot branch failure", extra={"repo": repo_name, "sha": sha, "branch": branch})
        return {"status": "ignored", "reason": "bot_branch_loop_guard", "branch": branch}

    if not acquire_dedupe_lock(redis_client, repo_name, sha):
        logger.info("Ignored duplicate CI failure", extra={"repo": repo_name, "sha": sha})
        return {"status": "ignored", "reason": "duplicate_failure", "repo": repo_name, "sha": sha}

    if not acquire_repo_cooldown(redis_client, repo_name):
        release_dedupe_lock(redis_client, repo_name, sha)
        logger.info("Ignored failure due to repo cooldown", extra={"repo": repo_name, "sha": sha})
        return {"status": "ignored", "reason": "repo_cooldown", "repo": repo_name, "sha": sha}

    job_data = CIJobPayload(
        repo=repo_name,
        clone_url=clone_url,
        sha=sha,
        branch=branch,
        run_id=run_id,
        html_url=html_url,
    )

    try:
        job = job_queue.enqueue(WORKER_TASK_PATH, job_data.model_dump(), job_timeout=300)
        set_job_status(
            redis_client,
            repo=repo_name,
            sha=sha,
            status="queued",
            branch=branch,
            details={"job_id": job.id, "run_id": run_id},
        )
        logger.info(
            "Enqueued CI failure job",
            extra={"repo": repo_name, "sha": sha, "branch": branch, "job_id": job.id, "run_id": run_id},
        )
    except Exception as exc:
        release_dedupe_lock(redis_client, repo_name, sha)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to enqueue job: {exc}",
        ) from exc

    return {
        "status": "queued",
        "job_id": job.id,
        "repo": repo_name,
        "sha": sha,
        "branch": branch,
    }
