"""Tests for Docker sandbox runner."""
import shutil
import subprocess
from pathlib import Path
import pytest
from app.sandbox.runner import DockerSandboxRunner

pytestmark = pytest.mark.docker

DEMO_ROOT = Path(__file__).parent.parent / "demo-repos" / "ci-medic-demo"


def test_sandbox_runs_passing_tests():
    """Verify that a healthy codebase passes in the sandbox."""
    runner = DockerSandboxRunner()
    working_dir = DEMO_ROOT / "working"
    
    result = runner.run_tests(working_dir)
    assert result.passed is True
    assert result.exit_code == 0
    assert "passed" in result.stdout.lower()
    assert result.timed_out is False


def test_sandbox_catches_broken_import():
    """Verify that an import error is captured with non-zero exit code and traceback."""
    runner = DockerSandboxRunner()
    broken_dir = DEMO_ROOT / "broken-import"

    result = runner.run_tests(broken_dir)
    assert result.passed is False
    assert result.exit_code != 0
    # Traceback should mention the non-existent function
    combined_output = (result.stdout + result.stderr).lower()
    assert "importerror" in combined_output or "cannot import name" in combined_output


def test_sandbox_catches_off_by_one_logic_bug():
    """Verify that an assertion failure is caught."""
    runner = DockerSandboxRunner()
    broken_dir = DEMO_ROOT / "broken-off-by-one"

    result = runner.run_tests(broken_dir)
    assert result.passed is False
    assert result.exit_code != 0
    combined_output = (result.stdout + result.stderr).lower()
    assert "assert" in combined_output or "failed" in combined_output


def test_sandbox_verifies_patch():
    """Verify that applying a patch fixes a broken codebase inside the container."""
    runner = DockerSandboxRunner()
    broken_dir = DEMO_ROOT / "broken-import"

    # Patch that removes the broken import lines from src/calculator.py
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

    result = runner.run_tests(broken_dir, patch=fix_patch)
    assert result.passed is True
    assert result.exit_code == 0
    assert result.patch_applied is True


def test_sandbox_kills_runaway_container_on_timeout():
    """Verify that runaway processes exceeding timeout_seconds are killed."""
    runner = DockerSandboxRunner(timeout_seconds=2)
    working_dir = DEMO_ROOT / "working"

    result = runner.run_tests(
        working_dir,
        command=["python", "-c", "import time; time.sleep(15)"],
    )
    assert result.passed is False
    assert result.timed_out is True
    assert result.exit_code == -1


def test_sandbox_handles_missing_repo_path(tmp_path: Path):
    """Verify that a nonexistent repo path returns a clean error result."""
    runner = DockerSandboxRunner()
    result = runner.run_tests(tmp_path / "does_not_exist")
    assert result.passed is False
    assert result.exit_code == -1
    assert result.error_message is not None


def test_sandbox_rejects_invalid_patch():
    """Verify that a malformed/non-matching patch fails cleanly without running tests."""
    runner = DockerSandboxRunner()
    broken_dir = DEMO_ROOT / "broken-import"
    bad_patch = (
        "diff --git a/src/calculator.py b/src/calculator.py\n"
        "--- a/src/calculator.py\n"
        "+++ b/src/calculator.py\n"
        "@@ -1,3 +1,2 @@\n"
        " this line does not exist in the file\n"
        "-another missing line\n"
    )

    result = runner.run_tests(broken_dir, patch=bad_patch)
    assert result.passed is False
    assert result.exit_code != 0
    assert result.patch_applied is True
    assert "patch" in result.stderr.lower()


def test_sandbox_runs_from_git_repo_and_sha(tmp_path: Path):
    """Verify cloning a git repo and checking out a specific commit SHA and branch."""
    git_repo = tmp_path / "sample-repo"
    git_repo.mkdir()

    def git(*args: str) -> str:
        res = subprocess.run(
            ["git", *args], cwd=git_repo, check=True, capture_output=True, text=True
        )
        return res.stdout.strip()

    git("init", "-b", "main")
    git("config", "user.name", "CI Medic Test")
    git("config", "user.email", "test@ci-medic.local")

    # Commit 1: passing baseline
    shutil.copytree(DEMO_ROOT / "working", git_repo, dirs_exist_ok=True)
    git("add", ".")
    git("commit", "-m", "Working baseline")
    passing_sha = git("rev-parse", "HEAD")

    # Commit 2: broken branch
    git("checkout", "-b", "broken-branch")
    shutil.copytree(DEMO_ROOT / "broken-import", git_repo, dirs_exist_ok=True)
    git("add", ".")
    git("commit", "-m", "Introduce broken import")

    runner = DockerSandboxRunner()

    # Running against the exact passing SHA must pass even though HEAD is broken-branch
    pass_result = runner.run_from_repo(str(git_repo), ref=passing_sha)
    assert pass_result.passed is True
    assert pass_result.exit_code == 0

    # Running against broken-branch must fail
    fail_result = runner.run_from_repo(str(git_repo), ref="broken-branch")
    assert fail_result.passed is False
    assert fail_result.exit_code != 0
