"""Unit tests for the single-agent loop, guardrails, and structured output."""
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock

from app.agents.llm_client import BaseLLMClient, LLMResponse, LLMToolCall
from app.agents.single_agent import run_single_agent
from app.sandbox.models import SandboxResult

DEMO_ROOT = Path(__file__).parent.parent / "demo-repos" / "ci-medic-demo"


class ScriptedLLMClient(BaseLLMClient):
    """Deterministic fake LLM that replays scripted turns without calling any API."""

    def __init__(self, responses: List[LLMResponse]):
        self._responses = list(responses)
        self.calls = 0

    def chat(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
    ) -> LLMResponse:
        self.calls += 1
        if not self._responses:
            return LLMResponse(text="Out of scripted turns.", input_tokens=10, output_tokens=5)
        return self._responses.pop(0)


def test_single_agent_solves_and_verifies_fix():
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

    mock_runner = MagicMock()
    # First sandbox call fails (reproduces bug); second passes (after patch)
    mock_runner.run_tests.side_effect = [
        SandboxResult(exit_code=2, stdout="ImportError: cannot import name 'non_existent_math_function'"),
        SandboxResult(exit_code=0, stdout="4 passed"),
    ]

    llm = ScriptedLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    LLMToolCall(id="1", name="run_in_sandbox", arguments={}),
                    LLMToolCall(id="2", name="list_files", arguments={}),
                ],
                input_tokens=100,
                output_tokens=30,
            ),
            LLMResponse(
                tool_calls=[
                    LLMToolCall(id="3", name="read_file", arguments={"file_path": "src/calculator.py"}),
                ],
                input_tokens=150,
                output_tokens=20,
            ),
            LLMResponse(
                tool_calls=[
                    LLMToolCall(id="4", name="apply_patch", arguments={"patch": fix_patch}),
                ],
                input_tokens=200,
                output_tokens=40,
            ),
            LLMResponse(
                tool_calls=[
                    LLMToolCall(id="5", name="run_in_sandbox", arguments={}),
                ],
                input_tokens=220,
                output_tokens=20,
            ),
            LLMResponse(
                tool_calls=[
                    LLMToolCall(
                        id="6",
                        name="submit_diagnosis",
                        arguments={
                            "root_cause": "Invalid import of non_existent_math_function from math.",
                            "summary": "Removed the invalid import line in src/calculator.py.",
                            "confidence": 0.98,
                        },
                    )
                ],
                input_tokens=240,
                output_tokens=35,
            ),
        ]
    )

    diagnosis = run_single_agent(
        DEMO_ROOT / "broken-import",
        llm_client=llm,
        runner=mock_runner,
        verbose=False,
    )

    assert diagnosis.verified is True
    assert diagnosis.stopped_reason == "completed"
    assert diagnosis.steps_used == 5
    assert diagnosis.confidence == 0.98
    assert "non_existent_math_function" in diagnosis.patch
    assert len(diagnosis.reasoning_trail) == 6


def test_single_agent_blocks_unverified_submission_and_enforces_max_steps():
    mock_runner = MagicMock()
    mock_runner.run_tests.return_value = SandboxResult(exit_code=1, stdout="FAILED")

    # LLM tries to submit immediately without verifying any fix
    llm = ScriptedLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    LLMToolCall(
                        id="1",
                        name="submit_diagnosis",
                        arguments={"root_cause": "guess", "summary": "guess", "confidence": 0.5},
                    )
                ],
                input_tokens=50,
                output_tokens=20,
            ),
            LLMResponse(
                tool_calls=[LLMToolCall(id="2", name="run_in_sandbox", arguments={})],
                input_tokens=50,
                output_tokens=20,
            ),
        ]
    )

    diagnosis = run_single_agent(
        DEMO_ROOT / "broken-import",
        llm_client=llm,
        runner=mock_runner,
        max_steps=2,
        verbose=False,
    )

    assert diagnosis.verified is False
    assert diagnosis.stopped_reason == "max_steps"
    assert diagnosis.reasoning_trail[0].is_error is True
    assert "Cannot submit diagnosis yet" in diagnosis.reasoning_trail[0].output_preview


def test_single_agent_enforces_token_budget():
    mock_runner = MagicMock()
    llm = ScriptedLLMClient(
        [
            LLMResponse(
                tool_calls=[LLMToolCall(id="1", name="list_files", arguments={})],
                input_tokens=900,
                output_tokens=200,
            ),
            LLMResponse(
                tool_calls=[LLMToolCall(id="2", name="list_files", arguments={})],
                input_tokens=900,
                output_tokens=200,
            ),
        ]
    )

    diagnosis = run_single_agent(
        DEMO_ROOT / "working",
        llm_client=llm,
        runner=mock_runner,
        max_steps=10,
        max_tokens=1000,
        verbose=False,
    )

    assert diagnosis.stopped_reason == "max_tokens"
    assert diagnosis.steps_used == 1
    assert llm.calls == 1
