"""Unit tests for Phase 7 search_code tool, LocalSandboxRunner, and custom verify_command."""
from pathlib import Path

import pytest

from app.agents.llm_client import LLMResponse, LLMToolCall
from app.agents.orchestrator import run_multi_agent
from app.sandbox.local_runner import LocalSandboxRunner
from app.tools.file_tools import search_code
from app.tools.registry import TOOL_SCHEMAS
from tests.test_single_agent import ScriptedLLMClient

DEMO_ROOT = Path(__file__).parent.parent / "demo-repos" / "ci-medic-demo"


def test_search_code_finds_matches_and_blocks_traversal():
    out = search_code(DEMO_ROOT / "broken-off-by-one", "page_size + 1")
    assert "src/calculator.py:" in out
    assert "end_index = start_index + page_size + 1" in out

    assert "search_code" in {t["name"] for t in TOOL_SCHEMAS}

    with pytest.raises(ValueError, match="escapes workspace root"):
        search_code(DEMO_ROOT / "working", "secret", directory="../../")


def test_local_sandbox_runner_verifies_patch_and_timeout():
    runner = LocalSandboxRunner(timeout_seconds=10)

    # Healthy baseline passes
    pass_res = runner.run_tests(DEMO_ROOT / "working")
    assert pass_res.passed is True
    assert pass_res.exit_code == 0

    # Broken import fails, then passes with patch
    fail_res = runner.run_tests(DEMO_ROOT / "broken-import")
    assert fail_res.passed is False
    assert fail_res.exit_code != 0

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
    fixed_res = runner.run_tests(DEMO_ROOT / "broken-import", patch=fix_patch)
    assert fixed_res.passed is True
    assert fixed_res.patch_applied is True

    # Timeout kills runaway process cleanly
    fast_timeout_runner = LocalSandboxRunner(timeout_seconds=1)
    timeout_res = fast_timeout_runner.run_tests(
        DEMO_ROOT / "working",
        command=["python", "-c", "import time; time.sleep(10)"],
    )
    assert timeout_res.passed is False
    assert timeout_res.timed_out is True


def test_multi_agent_uses_local_runner_and_custom_verify_command():
    fix_patch = (
        "*** Begin Patch\n"
        "*** Update File: src/calculator.py\n"
        "@@\n"
        "-# BROKEN: Import non-existent helper function\n"
        "-from math import non_existent_math_function\n"
        "*** End Patch"
    )

    triage_llm = ScriptedLLMClient([
        LLMResponse(tool_calls=[LLMToolCall(id="t1", name="submit_triage", arguments={
            "error_type": "ImportError", "extracted_error": "cannot import name 'non_existent_math_function'"
        })])
    ])
    investigator_llm = ScriptedLLMClient([
        LLMResponse(tool_calls=[LLMToolCall(id="i1", name="search_code", arguments={"query": "non_existent_math_function"})]),
        LLMResponse(tool_calls=[LLMToolCall(id="i2", name="submit_hypothesis", arguments={
            "root_cause": "Bad import in src/calculator.py",
            "affected_files": ["src/calculator.py"],
            "fix_plan": "Remove bad import",
        })]),
    ])
    fixer_llm = ScriptedLLMClient([
        LLMResponse(tool_calls=[LLMToolCall(id="f1", name="apply_patch", arguments={"patch": fix_patch})]),
        LLMResponse(tool_calls=[LLMToolCall(id="f2", name="submit_patch", arguments={"summary": "Removed bad import"})]),
    ])

    result = run_multi_agent(
        repo_path=DEMO_ROOT / "broken-import",
        ci_logs="ImportError: cannot import name 'non_existent_math_function'",
        runner=LocalSandboxRunner(timeout_seconds=15),
        triage_client=triage_llm,
        investigator_client=investigator_llm,
        fixer_client=fixer_llm,
        verify_command=["python", "-m", "pytest", "-q"],
        verbose=False,
    )
    assert result.verified is True
    assert "passed" in result.test_evidence.lower()
