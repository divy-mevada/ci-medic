"""High-level GitHub tools (`get_logs`, `open_pr`) used by Phase 4 agents and orchestrator."""
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

from github import Github

from app.core.config import settings
from app.core.github import (
    authenticated_clone_url,
    comment_on_pull_request,
    create_pull_request,
    fetch_workflow_logs,
)


def get_logs(repo_full_name: str, run_id: int, token: Optional[str] = None) -> str:
    """Fetch and unpack CI workflow logs from GitHub Actions."""
    return fetch_workflow_logs(repo_full_name=repo_full_name, run_id=run_id, token=token)


def format_pr_body(
    root_cause: str,
    summary: str,
    test_evidence: str,
    attempts_used: int = 1,
    run_url: str = "",
) -> str:
    """Build a clear markdown Pull Request description with sandbox proof."""
    evidence_tail = test_evidence.strip()[-2500:] if test_evidence else "(no stdout captured)"
    run_ref = f"- **Failing CI Run:** {run_url}\n" if run_url else ""

    return (
        "## CI-Medic Automated Fix\n\n"
        f"{run_ref}"
        f"- **Fix Attempts:** {attempts_used}\n\n"
        "### Root Cause\n"
        f"{root_cause}\n\n"
        "### Changes Made\n"
        f"{summary}\n\n"
        "### Sandbox Verification Proof\n"
        "The patch above was applied inside an isolated `ci-medic-sandbox` Docker container "
        "(`--network none`, non-root user) and passed the test suite:\n\n"
        "```text\n"
        f"{evidence_tail}\n"
        "```\n"
    )


def open_pr(
    repo_dir: Path,
    repo_full_name: str,
    clone_url: str,
    base_branch: str,
    sha: str,
    patch: str,
    root_cause: str,
    summary: str,
    test_evidence: str,
    attempts_used: int = 1,
    run_url: str = "",
    token: Optional[str] = None,
    github_client: Optional[Github] = None,
    push_changes: bool = True,
) -> Dict[str, Any]:
    """
    Create a dedicated bot branch, commit the verified patch, push, and open a GitHub PR.

    Never pushes directly to `base_branch`—always creates `ci-medic/fix-<short_sha>`.
    """
    if not patch or not patch.strip():
        raise ValueError("Cannot open PR with an empty patch.")

    short_sha = sha[:7] if sha else "patch"
    fix_branch = f"{settings.BOT_BRANCH_PREFIX}{short_sha}"

    if fix_branch == base_branch or not fix_branch.startswith(settings.BOT_BRANCH_PREFIX):
        raise ValueError(f"Unsafe target branch '{fix_branch}'; refusing to push.")

    def _run_git(args: list[str]) -> None:
        subprocess.run(
            ["git", *args],
            cwd=repo_dir,
            check=True,
            capture_output=True,
            text=True,
        )

    _run_git(["config", "user.name", "ci-medic-bot"])
    _run_git(["config", "user.email", "ci-medic-bot@users.noreply.github.com"])
    _run_git(["checkout", "-B", fix_branch])

    patch_file = repo_dir / ".ci_medic_pr.patch"
    normalized = patch.replace("\r\n", "\n")
    if not normalized.endswith("\n"):
        normalized += "\n"
    patch_file.write_bytes(normalized.encode("utf-8"))
    try:
        try:
            _run_git(["apply", "--recount", "--whitespace=fix", str(patch_file)])
        except subprocess.CalledProcessError:
            patch_file.write_bytes(normalized.replace("\n", "\r\n").encode("utf-8"))
            _run_git(["apply", "--recount", str(patch_file)])
    finally:
        patch_file.unlink(missing_ok=True)

    _run_git(["add", "-A"])
    _run_git(["commit", "-m", f"fix(ci): resolve failure on {short_sha}"])

    if push_changes:
        api_token = token or settings.GITHUB_TOKEN
        auth_url = authenticated_clone_url(clone_url, api_token)
        try:
            subprocess.run(
                ["git", "push", "-f", auth_url, f"{fix_branch}:{fix_branch}"],
                cwd=repo_dir,
                check=True,
                capture_output=True,
                text=True,
            )
        except subprocess.CalledProcessError as exc:
            err = exc.stderr or str(exc)
            if api_token:
                err = err.replace(api_token, "***")
            raise RuntimeError(f"Failed to push fix branch '{fix_branch}': {err}") from exc

    pr_title = f"fix(ci): auto-fix failing tests on {base_branch} ({short_sha})"
    pr_body = format_pr_body(
        root_cause=root_cause,
        summary=summary,
        test_evidence=test_evidence,
        attempts_used=attempts_used,
        run_url=run_url,
    )
    try:
        result = create_pull_request(
            repo_full_name=repo_full_name,
            title=pr_title,
            body=pr_body,
            head_branch=fix_branch,
            base_branch=base_branch,
            github_client=github_client,
        )
        return {"branch": fix_branch, **result}
    except Exception as exc:
        if "not permitted to create or approve pull requests" in str(exc):
            compare_url = f"https://github.com/{repo_full_name}/compare/{base_branch}...{fix_branch}?expand=1"
            print(
                f"[CI-Medic] Fix branch '{fix_branch}' was pushed, but GitHub blocked PR creation (403).\n"
                "Enable: Settings -> Actions -> General -> 'Allow GitHub Actions to create and approve pull requests'.\n"
                f"One-click PR link: {compare_url}"
            )
            return {"branch": fix_branch, "pr_number": None, "pr_url": compare_url}
        raise


def format_pr_comment(
    root_cause: str,
    summary: str,
    patch: str,
    test_evidence: str,
    pr_url: str = "",
) -> str:
    """Format a concise comment for an existing failing Pull Request."""
    evidence_tail = test_evidence.strip()[-1500:] if test_evidence else "(verified)"
    fix_link = f"\n**Verified Fix PR:** {pr_url}\n" if pr_url else ""
    return (
        "## CI-Medic Automated Diagnosis & Verified Fix\n"
        f"{fix_link}\n"
        "### Root Cause\n"
        f"{root_cause}\n\n"
        "### Summary\n"
        f"{summary}\n\n"
        "<details>\n<summary>Verified Patch & Sandbox Test Proof</summary>\n\n"
        "```diff\n"
        f"{patch.strip()}\n"
        "```\n\n"
        "```text\n"
        f"{evidence_tail}\n"
        "```\n"
        "</details>\n"
    )


def post_pr_comment(
    repo_full_name: str,
    root_cause: str,
    summary: str,
    patch: str,
    test_evidence: str,
    branch: str = "",
    pr_number: Optional[int] = None,
    pr_url: str = "",
    github_client: Optional[Github] = None,
) -> Optional[Dict[str, Any]]:
    """Post a verified fix comment onto an open PR if one exists for the failing branch."""
    body = format_pr_comment(
        root_cause=root_cause,
        summary=summary,
        patch=patch,
        test_evidence=test_evidence,
        pr_url=pr_url,
    )
    return comment_on_pull_request(
        repo_full_name=repo_full_name,
        body=body,
        branch=branch,
        pr_number=pr_number,
        github_client=github_client,
    )
