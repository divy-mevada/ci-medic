"""Unit tests for public CLI, GitHub Actions event parsing, and PR commenting."""
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.cli import apply_patch_to_workspace, extract_github_event_context, parse_verify_command
from app.core.github import comment_on_pull_request
from app.tools.github_tools import format_pr_comment, post_pr_comment

DEMO_ROOT = Path(__file__).parent.parent / "demo-repos" / "ci-medic-demo"


def test_parse_verify_command():
    assert parse_verify_command(None) is None
    assert parse_verify_command("python -m pytest -v") == ["python", "-m", "pytest", "-v"]
    assert parse_verify_command("ruff check app && python -m pytest") == [
        "/bin/bash",
        "-c",
        "ruff check app && python -m pytest",
    ]


def test_extract_github_event_context_from_workflow_run(tmp_path: Path):
    event_file = tmp_path / "event.json"
    event_file.write_text(
        json.dumps(
            {
                "repository": {
                    "full_name": "divy/my-app",
                    "clone_url": "https://github.com/divy/my-app.git",
                },
                "workflow_run": {
                    "id": 778899,
                    "head_branch": "feature/login",
                    "head_sha": "deadbeef123",
                    "html_url": "https://github.com/divy/my-app/actions/runs/778899",
                    "pull_requests": [{"number": 14}],
                },
            }
        ),
        encoding="utf-8",
    )

    ctx = extract_github_event_context(event_file)
    assert ctx["repo"] == "divy/my-app"
    assert ctx["run_id"] == 778899
    assert ctx["branch"] == "feature/login"
    assert ctx["sha"] == "deadbeef123"
    assert ctx["pr_number"] == 14


def test_comment_on_pull_request_and_format():
    comment_text = format_pr_comment(
        root_cause="Bad import",
        summary="Removed bad import",
        patch="--- a/x.py\n+++ b/x.py\n",
        test_evidence="4 passed",
        pr_url="https://github.com/divy/my-app/pull/15",
    )
    assert "Verified Fix PR:" in comment_text
    assert "4 passed" in comment_text

    mock_pr = MagicMock()
    mock_pr.number = 14
    mock_pr.create_issue_comment.return_value = SimpleNamespace(
        html_url="https://github.com/divy/my-app/pull/14#issuecomment-1"
    )
    mock_repo = MagicMock()
    mock_repo.get_pulls.return_value = [mock_pr]
    mock_gh = MagicMock()
    mock_gh.get_repo.return_value = mock_repo

    res = post_pr_comment(
        repo_full_name="divy/my-app",
        root_cause="Bad import",
        summary="Removed bad import",
        patch="diff",
        test_evidence="4 passed",
        branch="feature/login",
        github_client=mock_gh,
    )
    assert res == {
        "pr_number": 14,
        "comment_url": "https://github.com/divy/my-app/pull/14#issuecomment-1",
    }

    # Explicit PR number path
    mock_repo.get_pull.return_value = mock_pr
    res2 = comment_on_pull_request("divy/my-app", "hello", pr_number=14, github_client=mock_gh)
    assert res2 is not None
    assert res2["pr_number"] == 14


def test_apply_patch_to_workspace_modifies_local_repo(tmp_path: Path):
    repo = tmp_path / "repo"
    shutil.copytree(DEMO_ROOT / "broken-import", repo)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)

    fix_patch = (
        "diff --git a/src/calculator.py b/src/calculator.py\n"
        "--- a/src/calculator.py\n"
        "+++ b/src/calculator.py\n"
        "@@ -1,7 +1,5 @@\n"
        ' """Basic calculator and pagination utility module with a broken import."""\n'
        " from typing import List, Any, Dict\n"
        "-# BROKEN: Import non-existent helper function\n"
        "-from math import non_existent_math_function\n"
        " \n"
        " \n"
        " def add(a: float, b: float) -> float:\n"
    )

    apply_patch_to_workspace(repo, fix_patch)
    assert "non_existent_math_function" not in (repo / "src/calculator.py").read_text()
