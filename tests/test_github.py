"""Unit tests for GitHub log extraction and verified PR creation tools."""
import io
import shutil
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.core.github import extract_logs_from_zip
from app.tools.github_tools import format_pr_body, open_pr

DEMO_ROOT = Path(__file__).parent.parent / "demo-repos" / "ci-medic-demo"


def test_extract_logs_from_zip_cleans_ansi_and_orders_steps():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("test/1_Checkout.txt", "Checked out repo")
        zf.writestr("test/2_Pytest.txt", "\x1b[31mImportError: bad import\x1b[0m")

    logs = extract_logs_from_zip(buf.getvalue())
    assert "=== test/1_Checkout.txt ===" in logs
    assert "=== test/2_Pytest.txt ===" in logs
    assert "ImportError: bad import" in logs
    assert "\x1b[31m" not in logs


def test_format_pr_body_includes_root_cause_and_proof():
    body = format_pr_body(
        root_cause="Invalid math import",
        summary="Removed unused import",
        test_evidence="4 passed in 0.12s",
        attempts_used=2,
        run_url="https://github.com/divy/demo/actions/runs/1",
    )
    assert "Invalid math import" in body
    assert "Removed unused import" in body
    assert "4 passed in 0.12s" in body
    assert "Fix Attempts:** 2" in body


def test_open_pr_commits_patch_on_bot_branch_and_creates_pr(tmp_path: Path):
    repo_dir = tmp_path / "repo"
    shutil.copytree(DEMO_ROOT / "broken-import", repo_dir)

    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "t@test.local"], cwd=repo_dir, check=True)
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", "broken commit"], cwd=repo_dir, check=True)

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

    mock_repo = MagicMock()
    mock_repo.create_pull.return_value = SimpleNamespace(
        number=7, html_url="https://github.com/divy/demo/pull/7"
    )
    mock_gh = MagicMock()
    mock_gh.get_repo.return_value = mock_repo

    res = open_pr(
        repo_dir=repo_dir,
        repo_full_name="divy/demo",
        clone_url="https://github.com/divy/demo.git",
        base_branch="main",
        sha="1234567890abcdef",
        patch=fix_patch,
        root_cause="Broken import in calculator.py",
        summary="Removed invalid import",
        test_evidence="4 passed in 0.15s",
        attempts_used=1,
        github_client=mock_gh,
        push_changes=False,
    )

    assert res["branch"] == "ci-medic/fix-1234567"
    assert res["pr_number"] == 7
    assert res["pr_url"] == "https://github.com/divy/demo/pull/7"

    # Confirm the commit was created on the bot branch, not main
    head_branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert head_branch == "ci-medic/fix-1234567"
    mock_repo.create_pull.assert_called_once()


def test_open_pr_rejects_empty_patch(tmp_path: Path):
    with pytest.raises(ValueError, match="empty patch"):
        open_pr(
            repo_dir=tmp_path,
            repo_full_name="divy/demo",
            clone_url="https://github.com/divy/demo.git",
            base_branch="main",
            sha="abcdef1",
            patch="",
            root_cause="none",
            summary="none",
            test_evidence="",
            push_changes=False,
        )
