"""Unit tests for Phase 4 multi-agent pipeline, retry loop, and cost-aware routing."""
from pathlib import Path
from unittest.mock import MagicMock

from app.agents.llm_client import LLMResponse, LLMToolCall, OpenAICompatibleClient, create_llm_client
from app.agents.orchestrator import run_multi_agent
from app.core.config import Settings
from app.sandbox.models import SandboxResult
from tests.test_single_agent import ScriptedLLMClient

DEMO_ROOT = Path(__file__).parent.parent / "demo-repos" / "ci-medic-demo"


def test_role_based_model_routing():
    cfg = Settings(
        LLM_PROVIDER="groq",
        LLM_API_KEY="gsk-test-key",
        LLM_MODEL="openai/gpt-oss-120b",
        LLM_TRIAGE_MODEL="openai/gpt-oss-20b",
        LLM_INVESTIGATOR_MODEL="",
        LLM_FIXER_MODEL="openai/gpt-oss-120b",
    )
    triage_client = create_llm_client(cfg, role="triage")
    investigator_client = create_llm_client(cfg, role="investigator")
    fixer_client = create_llm_client(cfg, role="fixer")

    assert isinstance(triage_client, OpenAICompatibleClient)
    assert triage_client.model == "openai/gpt-oss-20b"
    assert isinstance(investigator_client, OpenAICompatibleClient)
    assert investigator_client.model == "openai/gpt-oss-120b"
    assert isinstance(fixer_client, OpenAICompatibleClient)
    assert fixer_client.model == "openai/gpt-oss-120b"


def test_multi_agent_retries_after_verifier_failure_and_succeeds():
    wrong_patch = (
        "*** Begin Patch\n"
        "*** Update File: src/calculator.py\n"
        "@@\n"
        "-from math import non_existent_math_function\n"
        "+from math import also_missing\n"
        "*** End Patch"
    )
    right_patch = (
        "*** Begin Patch\n"
        "*** Update File: src/calculator.py\n"
        "@@\n"
        "-# BROKEN: Import non-existent helper function\n"
        "-from math import non_existent_math_function\n"
        "*** End Patch"
    )

    triage_llm = ScriptedLLMClient([
        LLMResponse(
            tool_calls=[
                LLMToolCall(
                    id="t1",
                    name="submit_triage",
                    arguments={
                        "error_type": "ImportError",
                        "failing_test": "tests/test_calculator.py",
                        "relevant_files": ["src/calculator.py"],
                        "extracted_error": "ImportError: cannot import name 'non_existent_math_function'",
                        "install_deps_needed": False,
                    },
                )
            ],
            input_tokens=80,
            output_tokens=40,
        )
    ])

    investigator_llm = ScriptedLLMClient([
        LLMResponse(
            tool_calls=[LLMToolCall(id="i1", name="read_file", arguments={"file_path": "src/calculator.py"})],
            input_tokens=120,
            output_tokens=20,
        ),
        LLMResponse(
            tool_calls=[
                LLMToolCall(
                    id="i2",
                    name="submit_hypothesis",
                    arguments={
                        "root_cause": "Line 4 imports non_existent_math_function from math.",
                        "affected_files": ["src/calculator.py"],
                        "fix_plan": "Remove lines 3-4 from src/calculator.py.",
                        "install_deps_needed": False,
                        "confidence": 0.95,
                    },
                )
            ],
            input_tokens=160,
            output_tokens=45,
        ),
    ])

    fixer_llm = ScriptedLLMClient([
        # Attempt 1: bad fix -> verifier will fail and feed error back
        LLMResponse(
            tool_calls=[LLMToolCall(id="f1", name="apply_patch", arguments={"patch": wrong_patch})],
            input_tokens=140,
            output_tokens=30,
        ),
        LLMResponse(
            tool_calls=[LLMToolCall(id="f2", name="submit_patch", arguments={"summary": "Tried replacing import"})],
            input_tokens=150,
            output_tokens=15,
        ),
        # Attempt 2: corrected fix -> verifier passes
        LLMResponse(
            tool_calls=[LLMToolCall(id="f3", name="apply_patch", arguments={"patch": right_patch})],
            input_tokens=200,
            output_tokens=30,
        ),
        LLMResponse(
            tool_calls=[LLMToolCall(id="f4", name="submit_patch", arguments={"summary": "Removed invalid import"})],
            input_tokens=210,
            output_tokens=15,
        ),
    ])

    mock_runner = MagicMock()
    mock_runner.run_tests.side_effect = [
        SandboxResult(exit_code=2, stdout="ImportError: cannot import name 'also_missing'"),
        SandboxResult(exit_code=0, stdout="4 passed in 0.14s"),
    ]

    result = run_multi_agent(
        repo_path=DEMO_ROOT / "broken-import",
        ci_logs="=== test/Run pytest.txt ===\nImportError: cannot import name 'non_existent_math_function'",
        runner=mock_runner,
        triage_client=triage_llm,
        investigator_client=investigator_llm,
        fixer_client=fixer_llm,
        max_attempts=3,
        verbose=False,
    )

    assert result.verified is True
    assert result.attempts_used == 2
    assert result.stopped_reason == "completed"
    assert "4 passed" in result.test_evidence
    assert "-from math import non_existent_math_function" in result.patch
    assert result.total_input_tokens == 1060


def test_multi_agent_stops_at_max_attempts():
    bad_patch = (
        "*** Begin Patch\n"
        "*** Update File: src/calculator.py\n"
        "@@\n"
        "-from math import non_existent_math_function\n"
        "+from math import still_broken\n"
        "*** End Patch"
    )

    triage_llm = ScriptedLLMClient([
        LLMResponse(tool_calls=[LLMToolCall(id="t1", name="submit_triage", arguments={
            "error_type": "ImportError", "extracted_error": "bad import"
        })])
    ])
    investigator_llm = ScriptedLLMClient([
        LLMResponse(tool_calls=[LLMToolCall(id="i1", name="submit_hypothesis", arguments={
            "root_cause": "bad import", "affected_files": ["src/calculator.py"], "fix_plan": "remove it"
        })])
    ])
    # Script 3 failed attempts
    fixer_llm = ScriptedLLMClient([
        LLMResponse(tool_calls=[LLMToolCall(id="f1", name="apply_patch", arguments={"patch": bad_patch})]),
        LLMResponse(tool_calls=[LLMToolCall(id="f2", name="submit_patch", arguments={"summary": "attempt 1"})]),
        LLMResponse(tool_calls=[LLMToolCall(id="f3", name="apply_patch", arguments={"patch": bad_patch})]),
        LLMResponse(tool_calls=[LLMToolCall(id="f4", name="submit_patch", arguments={"summary": "attempt 2"})]),
        LLMResponse(tool_calls=[LLMToolCall(id="f5", name="apply_patch", arguments={"patch": bad_patch})]),
        LLMResponse(tool_calls=[LLMToolCall(id="f6", name="submit_patch", arguments={"summary": "attempt 3"})]),
    ])

    mock_runner = MagicMock()
    mock_runner.run_tests.return_value = SandboxResult(exit_code=2, stdout="ImportError: still_broken")

    result = run_multi_agent(
        repo_path=DEMO_ROOT / "broken-import",
        ci_logs="ImportError",
        runner=mock_runner,
        triage_client=triage_llm,
        investigator_client=investigator_llm,
        fixer_client=fixer_llm,
        max_attempts=3,
        verbose=False,
    )

    assert result.verified is False
    assert result.attempts_used == 3
    assert result.stopped_reason == "max_attempts"
