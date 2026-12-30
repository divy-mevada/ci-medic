"""Unit tests for workspace file tools, SandboxSession, and ToolExecutor."""
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.sandbox.models import SandboxResult
from app.tools.file_tools import list_files, read_file, resolve_safe_path
from app.tools.registry import TOOL_SCHEMAS, ToolExecutor
from app.tools.sandbox_tools import SandboxSession

DEMO_ROOT = Path(__file__).parent.parent / "demo-repos" / "ci-medic-demo"


def test_list_files_lists_repo_contents():
    output = list_files(DEMO_ROOT / "working")
    assert "src/calculator.py" in output
    assert "tests/test_calculator.py" in output
    assert "requirements.txt" in output


def test_read_file_returns_numbered_lines():
    output = read_file(DEMO_ROOT / "broken-import", "src/calculator.py", start_line=1, end_line=5)
    assert "1: " in output
    assert "4: from math import non_existent_math_function" in output


def test_path_traversal_is_blocked():
    with pytest.raises(ValueError, match="escapes workspace root"):
        resolve_safe_path(DEMO_ROOT / "working", "../../.env")


def test_sandbox_session_applies_patch_and_resets_cleanly():
    mock_runner = MagicMock()
    mock_runner.run_tests.return_value = SandboxResult(exit_code=0, stdout="4 passed")

    with SandboxSession(DEMO_ROOT / "broken-import", runner=mock_runner) as session:
        executor = ToolExecutor(session)

        # Bad patch should return an error without crashing
        bad_out, is_err = executor.execute("apply_patch", {"patch": "not a valid diff"})
        assert is_err is True
        assert "Patch failed" in bad_out

        # Valid patch should apply cleanly and update work_dir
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
        ok_out, is_err = executor.execute("apply_patch", {"patch": fix_patch})
        assert is_err is False
        assert "Patch applied cleanly" in ok_out
        assert session.current_patch is not None

        # read_file inside session should now reflect the patched code
        patched_file, is_err = executor.execute("read_file", {"file_path": "src/calculator.py"})
        assert is_err is False
        assert "non_existent_math_function" not in patched_file

        # run_in_sandbox should mark verified_for_current_patch = True on passing result
        run_out, is_err = executor.execute("run_in_sandbox", {})
        assert is_err is False
        assert "passed: True" in run_out
        assert session.verified_for_current_patch is True


def test_tool_executor_handles_bad_tool_inputs():
    mock_runner = MagicMock()
    with SandboxSession(DEMO_ROOT / "working", runner=mock_runner) as session:
        executor = ToolExecutor(session)

        out, is_err = executor.execute("nonexistent_tool", {})
        assert is_err is True
        assert "unknown tool" in out

        out, is_err = executor.execute("read_file", {})
        assert is_err is True
        assert "missing required parameter" in out

        out, is_err = executor.execute("read_file", {"file_path": "../../secret.txt"})
        assert is_err is True
        assert "escapes workspace root" in out

        assert {t["name"] for t in TOOL_SCHEMAS} == {
            "list_files",
            "read_file",
            "search_code",
            "run_in_sandbox",
            "apply_patch",
        }


def test_sandbox_session_accepts_begin_patch_format():
    mock_runner = MagicMock()
    with SandboxSession(DEMO_ROOT / "broken-import", runner=mock_runner) as session:
        v4a_patch = (
            "*** Begin Patch\n"
            "*** Update File: src/calculator.py\n"
            "@@\n"
            ' """Basic calculator and pagination utility module with a broken import."""\n'
            " from typing import List, Any, Dict\n"
            "-# BROKEN: Import non-existent helper function\n"
            "-from math import non_existent_math_function\n"
            "*** End Patch"
        )
        msg = session.apply_patch(v4a_patch)
        assert "Patch applied cleanly" in msg
        assert session.current_patch is not None
        assert "-from math import non_existent_math_function" in session.current_patch
        assert "non_existent_math_function" not in (session.work_dir / "src/calculator.py").read_text()
