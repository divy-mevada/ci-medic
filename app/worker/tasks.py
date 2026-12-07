"""RQ background job handlers for reproducing, fixing, and opening PRs for failed CI runs."""
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from app.agents.models import MultiAgentResult
from app.agents.orchestrator import run_multi_agent
from app.core.config import settings
from app.core.github import authenticated_clone_url
from app.core.logging import bind_log_context, clear_log_context, get_logger
from app.core.redis import JobStatus, get_redis_client, set_job_status
from app.tools.github_tools import get_logs

logger = get_logger("worker.tasks")


def _has_real_github_token() -> bool:
    token = settings.GITHUB_TOKEN.strip()
    return bool(token and not token.startswith("your_"))


def clone_repo_at_sha(clone_url: str, sha: str, dest_dir: Path) -> None:
    """Clone a repository and checkout the exact failing commit SHA."""
    auth_url = authenticated_clone_url(clone_url, settings.GITHUB_TOKEN)
    try:
        subprocess.run(
            ["git", "clone", auth_url, str(dest_dir)],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            ["git", "checkout", sha],
            cwd=dest_dir,
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        err_text = exc.stderr or str(exc)
        if settings.GITHUB_TOKEN:
            err_text = err_text.replace(settings.GITHUB_TOKEN, "***")
        raise RuntimeError(f"Git clone/checkout failed for {clone_url}@{sha}: {err_text}") from exc


def process_ci_failure(
    job_payload: Dict[str, Any],
    redis_client: Optional[Any] = None,
    orchestrator_fn: Callable[..., MultiAgentResult] = run_multi_agent,
    clone_fn: Callable[[str, str, Path], None] = clone_repo_at_sha,
    logs_fn: Callable[[str, int], str] = get_logs,
) -> Dict[str, Any]:
    """
    RQ worker entrypoint:
      1. Mark job 'running' in Redis
      2. Clone repository at the exact failing SHA
      3. Fetch GitHub Actions logs (if GITHUB_TOKEN is configured)
      4. Run Phase 4 Multi-Agent pipeline (Triage -> Investigator -> Fixer <-> Verifier -> open_pr)
      5. Persist final status ('fixed' or 'failed') in Redis
    """
    repo = str(job_payload["repo"])
    clone_url = str(job_payload["clone_url"])
    sha = str(job_payload["sha"])
    branch = str(job_payload.get("branch", ""))
    run_id = int(job_payload.get("run_id", 0))
    html_url = str(job_payload.get("html_url", ""))

    r = redis_client or get_redis_client(decode_responses=True)
    ctx_token = bind_log_context(repo=repo, sha=sha, run_id=run_id, branch=branch)
    set_job_status(
        r,
        repo=repo,
        sha=sha,
        status="running",
        branch=branch,
        details={"run_id": run_id},
    )
    logger.info("Started processing CI failure job")

    try:
        ci_logs: Optional[str] = None
        if _has_real_github_token() and run_id > 0:
            try:
                ci_logs = logs_fn(repo, run_id)
            except Exception as log_exc:
                logger.warning(
                    "Could not fetch GitHub Actions logs; falling back to sandbox reproduction",
                    extra={"error": str(log_exc)},
                )

        open_pr_config: Optional[Dict[str, Any]] = None
        if _has_real_github_token() and clone_url.startswith("https://") and branch:
            open_pr_config = {
                "repo_full_name": repo,
                "clone_url": clone_url,
                "base_branch": branch,
                "sha": sha,
                "run_url": html_url,
            }

        with tempfile.TemporaryDirectory(
            prefix="ci_medic_job_", ignore_cleanup_errors=True
        ) as temp_dir:
            repo_dir = Path(temp_dir) / "repo"
            clone_fn(clone_url, sha, repo_dir)

            result = orchestrator_fn(
                repo_path=repo_dir,
                ci_logs=ci_logs,
                install_deps=True,
                open_pr_config=open_pr_config,
                verbose=True,
            )

        final_status: JobStatus = "fixed" if result.verified else "failed"
        details = {
            "run_id": run_id,
            "verified": result.verified,
            "stopped_reason": result.stopped_reason,
            "attempts_used": result.attempts_used,
            "root_cause": result.hypothesis.root_cause if result.hypothesis else "",
            "summary": result.summary,
            "tokens_used": result.total_input_tokens + result.total_output_tokens,
            "patch": result.patch,
            "pr_url": result.pr_url,
            "pr_branch": result.pr_branch,
            "error_message": result.error_message,
        }
        set_job_status(
            r,
            repo=repo,
            sha=sha,
            status=final_status,
            branch=branch,
            details=details,
        )
        logger.info(
            "Finished CI failure job",
            extra={
                "status": final_status,
                "verified": result.verified,
                "attempts_used": result.attempts_used,
                "tokens_used": details["tokens_used"],
                "pr_url": result.pr_url,
            },
        )
        return {"status": final_status, "repo": repo, "sha": sha, **details}

    except Exception as exc:
        logger.exception("CI failure job crashed", extra={"error": str(exc)})
        set_job_status(
            r,
            repo=repo,
            sha=sha,
            status="failed",
            branch=branch,
            details={"run_id": run_id, "error_message": str(exc)},
        )
        return {"status": "failed", "repo": repo, "sha": sha, "error_message": str(exc)}
    finally:
        clear_log_context(ctx_token)
