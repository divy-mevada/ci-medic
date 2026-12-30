"""Public CLI for running CI-Medic locally or inside GitHub Actions workflows."""
import argparse
import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.agents.llm_client import list_available_models
from app.agents.orchestrator import run_multi_agent
from app.core.config import settings
from app.core.logging import setup_logging
from app.sandbox.local_runner import LocalSandboxRunner
from app.sandbox.runner import DockerSandboxRunner
from app.tools.github_tools import get_logs, post_pr_comment


def parse_verify_command(raw_cmd: Optional[str]) -> Optional[List[str]]:
    """Convert a CLI verify-command string into an argv list (handling chained shell commands)."""
    if not raw_cmd or not raw_cmd.strip():
        return None
    if any(op in raw_cmd for op in ("&&", "||", ";", "|")):
        return ["/bin/bash", "-c", raw_cmd]
    return shlex.split(raw_cmd)


def extract_github_event_context(event_path: Optional[Path] = None) -> Dict[str, Any]:
    """Read failing workflow/PR metadata from GitHub Actions' GITHUB_EVENT_PATH JSON."""
    target = event_path or (Path(os.environ["GITHUB_EVENT_PATH"]) if os.environ.get("GITHUB_EVENT_PATH") else None)
    if target is None or not target.exists():
        return {}

    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}

    ctx: Dict[str, Any] = {}
    repo = (data.get("repository") or {}).get("full_name") or os.environ.get("GITHUB_REPOSITORY", "")
    clone_url = (data.get("repository") or {}).get("clone_url") or (
        f"https://github.com/{repo}.git" if repo else ""
    )
    if repo:
        ctx["repo"] = repo
        ctx["clone_url"] = clone_url

    workflow_run = data.get("workflow_run")
    if isinstance(workflow_run, dict):
        ctx["run_id"] = int(workflow_run.get("id") or 0)
        ctx["branch"] = str(workflow_run.get("head_branch") or "")
        ctx["sha"] = str(workflow_run.get("head_sha") or "")
        ctx["html_url"] = str(workflow_run.get("html_url") or "")
        prs = workflow_run.get("pull_requests") or []
        if prs and isinstance(prs[0], dict) and prs[0].get("number"):
            ctx["pr_number"] = int(prs[0]["number"])
        return ctx

    pull_request = data.get("pull_request")
    if isinstance(pull_request, dict):
        ctx["pr_number"] = int(pull_request.get("number") or 0)
        head = pull_request.get("head") or {}
        ctx["branch"] = str(head.get("ref") or "")
        ctx["sha"] = str(head.get("sha") or "")
        return ctx

    return ctx


def apply_patch_to_workspace(repo_dir: Path, patch: str) -> None:
    """Apply a verified unified diff directly onto a local repository directory."""
    patch_file = repo_dir / ".ci_medic_local_apply.patch"
    normalized = patch.replace("\r\n", "\n")
    if not normalized.endswith("\n"):
        normalized += "\n"
    patch_file.write_bytes(normalized.encode("utf-8"))
    try:
        proc = subprocess.run(
            ["git", "apply", "--recount", "--whitespace=fix", str(patch_file)],
            cwd=repo_dir,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            patch_file.write_bytes(normalized.replace("\n", "\r\n").encode("utf-8"))
            subprocess.run(
                ["git", "apply", "--recount", str(patch_file)],
                cwd=repo_dir,
                check=True,
                capture_output=True,
                text=True,
            )
    finally:
        patch_file.unlink(missing_ok=True)


def _write_github_outputs(
    fixed: bool,
    pr_url: str,
    root_cause: str,
    summary: str,
    patch: str,
) -> None:
    """Populate GITHUB_OUTPUT and GITHUB_STEP_SUMMARY when running inside GitHub Actions."""
    output_file = os.environ.get("GITHUB_OUTPUT")
    if output_file:
        with open(output_file, "a", encoding="utf-8") as fh:
            fh.write(f"fixed={'true' if fixed else 'false'}\n")
            fh.write(f"pr-url={pr_url}\n")
            safe_rc = root_cause.replace("\n", " ").strip()
            fh.write(f"root-cause={safe_rc}\n")

    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as fh:
            fh.write("## CI-Medic Diagnosis\n\n")
            fh.write(f"- **Verified Fixed:** `{fixed}`\n")
            if pr_url:
                fh.write(f"- **Fix PR:** {pr_url}\n")
            if root_cause:
                fh.write(f"\n### Root Cause\n{root_cause}\n")
            if summary:
                fh.write(f"\n### Summary\n{summary}\n")
            if patch:
                fh.write(f"\n```diff\n{patch.strip()}\n```\n")


def _cmd_fix(args: argparse.Namespace) -> int:
    repo_dir = Path(args.repo_path).resolve()
    gh_ctx = extract_github_event_context() if args.from_github_event else {}

    gh_repo = args.github_repo or gh_ctx.get("repo") or os.environ.get("GITHUB_REPOSITORY", "")
    run_id = args.run_id if args.run_id is not None else int(gh_ctx.get("run_id") or 0)
    branch = args.branch or gh_ctx.get("branch") or os.environ.get("GITHUB_REF_NAME", "")
    sha = args.sha or gh_ctx.get("sha") or os.environ.get("GITHUB_SHA", "")
    pr_number = args.pr_number if args.pr_number is not None else gh_ctx.get("pr_number")
    clone_url = gh_ctx.get("clone_url") or (f"https://github.com/{gh_repo}.git" if gh_repo else "")
    run_url = gh_ctx.get("html_url", "")

    if branch and branch.startswith(settings.BOT_BRANCH_PREFIX):
        print(f"[CI-Medic] Skipping bot-created branch '{branch}' (loop guard).")
        return 0

    ci_logs: Optional[str] = None
    if args.ci_logs_file:
        ci_logs = Path(args.ci_logs_file).read_text(encoding="utf-8", errors="replace")
    elif gh_repo and run_id > 0 and settings.GITHUB_TOKEN and not settings.GITHUB_TOKEN.startswith("your_"):
        try:
            ci_logs = get_logs(gh_repo, run_id)
        except Exception as exc:
            print(f"[CI-Medic] Warning: could not download GitHub Actions logs ({exc}); reproducing locally.")

    runner = (
        LocalSandboxRunner(timeout_seconds=args.timeout)
        if args.runner == "local"
        else DockerSandboxRunner(timeout_seconds=args.timeout)
    )
    verify_cmd = parse_verify_command(args.verify_cmd)

    open_pr_config: Optional[Dict[str, Any]] = None
    if args.open_pr and gh_repo and branch and sha and clone_url:
        open_pr_config = {
            "repo_full_name": gh_repo,
            "clone_url": clone_url,
            "base_branch": branch,
            "sha": sha,
            "run_url": run_url,
        }

    result = run_multi_agent(
        repo_path=repo_dir,
        ci_logs=ci_logs,
        runner=runner,
        max_attempts=args.max_attempts,
        install_deps=args.install_deps,
        verify_command=verify_cmd,
        open_pr_config=open_pr_config,
        verbose=True,
    )

    if result.verified and args.apply_locally and result.patch:
        apply_patch_to_workspace(repo_dir, result.patch)
        print(f"\n[CI-Medic] Applied verified patch directly to {repo_dir}")

    if result.verified and args.comment_pr and gh_repo and (pr_number or branch):
        try:
            comment_res = post_pr_comment(
                repo_full_name=gh_repo,
                root_cause=result.hypothesis.root_cause if result.hypothesis else result.summary,
                summary=result.summary,
                patch=result.patch,
                test_evidence=result.test_evidence,
                branch=branch,
                pr_number=pr_number,
                pr_url=result.pr_url,
            )
            if comment_res:
                print(f"[CI-Medic] Posted diagnosis comment on PR #{comment_res['pr_number']}: {comment_res['comment_url']}")
        except Exception as exc:
            print(f"[CI-Medic] Warning: failed to post PR comment ({exc})")

    root_cause_text = result.hypothesis.root_cause if result.hypothesis else result.stopped_reason
    _write_github_outputs(
        fixed=result.verified,
        pr_url=result.pr_url,
        root_cause=root_cause_text,
        summary=result.summary,
        patch=result.patch,
    )

    print("\n=== CI-Medic Summary ===")
    print(f"Verified:   {result.verified}")
    print(f"Attempts:   {result.attempts_used}")
    print(f"Root Cause: {root_cause_text}")
    if result.pr_url:
        print(f"Fix PR:     {result.pr_url}")
    if result.patch:
        print(f"\n--- Verified Patch ---\n{result.patch}")

    return 0 if result.verified else 1


def main() -> int:
    setup_logging()
    parser = argparse.ArgumentParser(
        prog="ci-medic",
        description="Autonomous CI/CD failure triage, repair, and verification tool.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    fix_p = sub.add_parser("fix", help="Diagnose and fix a failing repository or CI run.")
    fix_p.add_argument("repo_path", nargs="?", default=".", help="Path to repository (default '.').")
    fix_p.add_argument("--runner", choices=["docker", "local"], default="docker", help="Execution backend.")
    fix_p.add_argument("--verify-cmd", default=None, help="Command to verify fixes (e.g. 'python -m pytest -v').")
    fix_p.add_argument("--ci-logs-file", default=None, help="Optional path to raw CI log text.")
    fix_p.add_argument("--install-deps", action="store_true", help="Install requirements.txt during verification.")
    fix_p.add_argument("--max-attempts", type=int, default=3, help="Max Fixer->Verifier retries.")
    fix_p.add_argument("--timeout", type=int, default=settings.SANDBOX_TIMEOUT_SECONDS, help="Timeout per check.")
    fix_p.add_argument("--apply-locally", action="store_true", help="Apply the verified patch to repo_path.")
    fix_p.add_argument("--from-github-event", action="store_true", help="Read repo/run_id/branch/PR from GITHUB_EVENT_PATH.")
    fix_p.add_argument("--github-repo", default=None, help="GitHub repository (owner/name).")
    fix_p.add_argument("--run-id", type=int, default=None, help="GitHub Actions workflow run ID.")
    fix_p.add_argument("--branch", default=None, help="Target branch name.")
    fix_p.add_argument("--sha", default=None, help="Failing commit SHA.")
    fix_p.add_argument("--pr-number", type=int, default=None, help="Open PR number to comment on.")
    fix_p.add_argument("--open-pr", action="store_true", help="Push fix branch and open a GitHub PR.")
    fix_p.add_argument("--comment-pr", action="store_true", help="Comment diagnosis/fix on matching open PR.")

    sub.add_parser("models", help="List available models for your configured LLM_PROVIDER.")

    args = parser.parse_args()
    if args.command == "models":
        print(f"Provider: {settings.LLM_PROVIDER}")
        for m in list_available_models():
            print(f"  - {m}")
        return 0

    return _cmd_fix(args)


if __name__ == "__main__":
    raise SystemExit(main())
