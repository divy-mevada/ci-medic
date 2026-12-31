"""GitHub API client helpers for downloading Actions logs and opening verified fix PRs."""
import io
import re
import zipfile
from typing import Any, Dict, Optional

import httpx
from github import Auth, Github

from app.core.config import settings

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[mK]")


def extract_logs_from_zip(zip_bytes: bytes, max_chars: int = 16_000) -> str:
    """
    Extract and concatenate step logs from a GitHub Actions log zip archive.

    Strips ANSI terminal codes and truncates oversized archives while keeping
    each step's filename header so the Triage agent can locate the failing step.
    """
    sections: list[str] = []
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for name in sorted(zf.namelist()):
            if name.endswith("/"):
                continue
            raw_text = zf.read(name).decode("utf-8", errors="replace")
            cleaned = ANSI_ESCAPE_RE.sub("", raw_text).strip()
            if cleaned:
                sections.append(f"=== {name} ===\n{cleaned}")

    combined = "\n\n".join(sections)
    if len(combined) > max_chars:
        return "... (earlier logs truncated) ...\n" + combined[-max_chars:]
    return combined


def fetch_workflow_logs(
    repo_full_name: str,
    run_id: int,
    token: Optional[str] = None,
    timeout: float = 30.0,
) -> str:
    """Download and extract logs for a GitHub Actions workflow run ID."""
    api_token = (token or settings.GITHUB_TOKEN).strip()
    if not api_token or api_token.startswith("your_"):
        raise ValueError("GITHUB_TOKEN is required to download GitHub Actions logs.")

    url = f"https://api.github.com/repos/{repo_full_name}/actions/runs/{run_id}/logs"
    headers = {
        "Authorization": f"Bearer {api_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        resp = client.get(url, headers=headers)
        if resp.status_code >= 400:
            raise RuntimeError(
                f"GitHub API error {resp.status_code} fetching logs for {repo_full_name}#{run_id}: {resp.text}"
            )
        return extract_logs_from_zip(resp.content)


def authenticated_clone_url(clone_url: str, token: str) -> str:
    """Inject GitHub token for private HTTPS clones without mutating non-GitHub URLs."""
    clean_token = token.strip()
    if clean_token and not clean_token.startswith("your_") and clone_url.startswith("https://github.com/"):
        return clone_url.replace("https://github.com/", f"https://x-access-token:{clean_token}@github.com/", 1)
    return clone_url


def get_github_client(token: Optional[str] = None) -> Github:
    """Create an authenticated PyGithub client."""
    api_token = (token or settings.GITHUB_TOKEN).strip()
    if not api_token or api_token.startswith("your_"):
        raise ValueError("GITHUB_TOKEN is required to interact with GitHub.")
    return Github(auth=Auth.Token(api_token))


def create_pull_request(
    repo_full_name: str,
    title: str,
    body: str,
    head_branch: str,
    base_branch: str,
    github_client: Optional[Github] = None,
) -> Dict[str, Any]:
    """Open a pull request on GitHub and return its number and URL."""
    gh = github_client or get_github_client()
    repo = gh.get_repo(repo_full_name)
    pr = repo.create_pull(
        title=title,
        body=body,
        head=head_branch,
        base=base_branch,
    )
    return {"pr_number": pr.number, "pr_url": pr.html_url}


def comment_on_pull_request(
    repo_full_name: str,
    body: str,
    branch: str = "",
    pr_number: Optional[int] = None,
    github_client: Optional[Github] = None,
) -> Optional[Dict[str, Any]]:
    """
    Post a diagnostic/fix comment on an existing open Pull Request.

    Finds the open PR matching `branch` when `pr_number` is not supplied.
    Returns None if no matching open PR exists.
    """
    gh = github_client or get_github_client()
    repo = gh.get_repo(repo_full_name)

    target_pr = None
    if pr_number is not None:
        target_pr = repo.get_pull(pr_number)
    elif branch:
        owner = repo_full_name.split("/")[0]
        pulls = list(repo.get_pulls(state="open", head=f"{owner}:{branch}"))
        if pulls:
            target_pr = pulls[0]

    if target_pr is None:
        return None

    comment = target_pr.create_issue_comment(body)
    return {"pr_number": target_pr.number, "comment_url": comment.html_url}
