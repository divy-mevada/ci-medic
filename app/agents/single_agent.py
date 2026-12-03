"""Phase 2 single-agent debugging loop with tool calling, guardrails, and structured output."""
import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import ValidationError

from app.agents.llm_client import BaseLLMClient, create_llm_client
from app.agents.models import AgentDiagnosis, DiagnosisSubmission, ToolCallRecord
from app.sandbox.runner import DockerSandboxRunner
from app.tools.registry import TOOL_SCHEMAS, ToolExecutor
from app.tools.sandbox_tools import SandboxSession

SYSTEM_PROMPT = """You are CI-Medic, an autonomous software debugging agent.
Your job is to investigate a failing test suite, find the root cause, write a minimal patch, verify in the Docker sandbox that all tests pass, and then submit your diagnosis.

Follow this workflow strictly:
1. Call `run_in_sandbox` to observe the exact failing output, and `list_files` to inspect the repository layout.
2. Read the relevant source, test, and dependency files using `read_file` (pay attention to the 1-based line numbers).
3. Write a unified diff (`git diff` format with `--- a/...` and `+++ b/...`) and apply it using `apply_patch`.
4. Call `run_in_sandbox` after applying your patch to verify that tests pass (`passed: True`). If you modified `requirements.txt`, pass `install_deps: true`.
5. Only after `run_in_sandbox` confirms `passed: True`, call `submit_diagnosis` with the root cause, summary, and confidence.

Never guess file contents or line numbers—always read files first. Keep patches minimal and focused on fixing the failure; do not rewrite docstrings or unrelated lines."""

SUBMIT_DIAGNOSIS_SCHEMA: Dict[str, Any] = {
    "name": "submit_diagnosis",
    "description": (
        "Submit the final structured diagnosis after `run_in_sandbox` has confirmed tests pass."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "root_cause": {
                "type": "string",
                "description": "Concise explanation of the underlying bug.",
            },
            "summary": {
                "type": "string",
                "description": "What was changed and verified to fix the failure.",
            },
            "confidence": {
                "type": "number",
                "description": "Confidence between 0.0 and 1.0.",
            },
        },
        "required": ["root_cause", "summary", "confidence"],
    },
}


def _try_parse_diagnosis_json(text: str) -> Optional[DiagnosisSubmission]:
    """Parse structured DiagnosisSubmission if the model emitted raw JSON text."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        cleaned = "\n".join(line for line in lines if not line.strip().startswith("```")).strip()
    if not cleaned.startswith("{"):
        return None
    try:
        return DiagnosisSubmission.model_validate(json.loads(cleaned))
    except (json.JSONDecodeError, ValidationError):
        return None


def run_single_agent(
    repo_path: str | Path,
    llm_client: Optional[BaseLLMClient] = None,
    runner: Optional[DockerSandboxRunner] = None,
    max_steps: int = 12,
    max_tokens: int = 60_000,
    install_deps: bool = False,
    verbose: bool = True,
) -> AgentDiagnosis:
    """
    Run the single-agent tool-calling loop against a broken repository.

    Args:
        repo_path: Path to the broken repository directory.
        llm_client: Optional pre-configured LLM adapter (defaults to settings).
        runner: Optional DockerSandboxRunner instance.
        max_steps: Hard cap on LLM iterations to prevent infinite loops.
        max_tokens: Hard cap on total tokens (input + output) per run.
        install_deps: Hint to the agent whether dependencies may need installation.
        verbose: Print step-by-step reasoning trail to stdout.
    """
    client = llm_client or create_llm_client()
    all_tools = [*TOOL_SCHEMAS, SUBMIT_DIAGNOSIS_SCHEMA]

    reasoning_trail: List[ToolCallRecord] = []
    total_in = 0
    total_out = 0

    with SandboxSession(repo_path, runner=runner) as session:
        executor = ToolExecutor(session)
        dep_note = (
            " Note: if you modify requirements.txt or see missing packages, pass install_deps=true to run_in_sandbox."
            if install_deps
            else ""
        )
        messages: List[Dict[str, Any]] = [
            {
                "role": "user",
                "content": (
                    "The CI test suite in this repository is failing. "
                    "Reproduce the failure, diagnose the root cause, fix it with a patch, "
                    "verify tests pass in the sandbox, and submit your diagnosis." + dep_note
                ),
            }
        ]

        nudged_without_tools = False

        for step in range(1, max_steps + 1):
            if total_in + total_out >= max_tokens:
                return AgentDiagnosis(
                    root_cause="Token budget exceeded before completion.",
                    patch=session.current_patch or "",
                    verified=session.verified_for_current_patch,
                    steps_used=step - 1,
                    input_tokens=total_in,
                    output_tokens=total_out,
                    stopped_reason="max_tokens",
                    reasoning_trail=reasoning_trail,
                )

            try:
                response = client.chat(
                    system_prompt=SYSTEM_PROMPT,
                    messages=messages,
                    tools=all_tools,
                )
            except Exception as e:
                return AgentDiagnosis(
                    root_cause="LLM call failed.",
                    patch=session.current_patch or "",
                    verified=session.verified_for_current_patch,
                    steps_used=step - 1,
                    input_tokens=total_in,
                    output_tokens=total_out,
                    stopped_reason="error",
                    reasoning_trail=reasoning_trail,
                    error_message=str(e),
                )

            total_in += response.input_tokens
            total_out += response.output_tokens

            if verbose and response.text.strip():
                print(f"[Step {step} Thought] {response.text.strip()[:300]}")

            messages.append(
                {
                    "role": "assistant",
                    "text": response.text,
                    "tool_calls": response.tool_calls,
                }
            )

            if not response.tool_calls:
                if session.verified_for_current_patch:
                    parsed = _try_parse_diagnosis_json(response.text)
                    if parsed is not None:
                        return AgentDiagnosis(
                            root_cause=parsed.root_cause,
                            patch=session.current_patch or "",
                            confidence=parsed.confidence,
                            summary=parsed.summary,
                            verified=True,
                            steps_used=step,
                            input_tokens=total_in,
                            output_tokens=total_out,
                            stopped_reason="completed",
                            reasoning_trail=reasoning_trail,
                        )

                if not nudged_without_tools:
                    nudged_without_tools = True
                    nudge_msg = (
                        "Tests already passed in the sandbox for your current patch. "
                        "Do not re-run tests; call `submit_diagnosis` now."
                        if session.verified_for_current_patch
                        else "You did not call any tool. Continue investigating using your tools, "
                        "or call `submit_diagnosis` once `run_in_sandbox` confirms tests pass."
                    )
                    messages.append({"role": "user", "content": nudge_msg})
                    continue

                return AgentDiagnosis(
                    root_cause=response.text.strip() or "Agent stopped without submitting diagnosis.",
                    patch=session.current_patch or "",
                    verified=session.verified_for_current_patch,
                    steps_used=step,
                    input_tokens=total_in,
                    output_tokens=total_out,
                    stopped_reason="no_tool_calls",
                    reasoning_trail=reasoning_trail,
                )

            nudged_without_tools = False
            tool_results: List[Dict[str, Any]] = []
            submitted: Optional[DiagnosisSubmission] = None

            for tc in response.tool_calls:
                if "_json_error" in tc.arguments:
                    output = f"Tool error: malformed JSON arguments ({tc.arguments['_json_error']}). Retry with valid JSON."
                    is_err = True
                elif tc.name == "submit_diagnosis":
                    if not session.verified_for_current_patch:
                        output = (
                            "Cannot submit diagnosis yet: `run_in_sandbox` has not confirmed "
                            "that tests pass after your latest patch. Apply a fix and run `run_in_sandbox` first."
                        )
                        is_err = True
                    else:
                        try:
                            submitted = DiagnosisSubmission(**tc.arguments)
                            output = "Diagnosis accepted."
                            is_err = False
                        except ValidationError as e:
                            output = f"Tool error: invalid diagnosis fields: {e}"
                            is_err = True
                else:
                    output, is_err = executor.execute(tc.name, tc.arguments)

                preview = output.replace("\n", " ")[:180]
                reasoning_trail.append(
                    ToolCallRecord(
                        step=step,
                        tool_name=tc.name,
                        tool_input=tc.arguments,
                        output_preview=preview,
                        is_error=is_err,
                    )
                )
                if verbose:
                    status = "ERR" if is_err else "OK"
                    print(f"[Step {step} Tool] {tc.name}({tc.arguments}) -> [{status}] {preview}")

                tool_results.append(
                    {
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": output,
                        "is_error": is_err,
                    }
                )

            messages.append({"role": "tool_results", "results": tool_results})

            if submitted is not None:
                return AgentDiagnosis(
                    root_cause=submitted.root_cause,
                    patch=session.current_patch or "",
                    confidence=submitted.confidence,
                    summary=submitted.summary,
                    verified=session.verified_for_current_patch,
                    steps_used=step,
                    input_tokens=total_in,
                    output_tokens=total_out,
                    stopped_reason="completed",
                    reasoning_trail=reasoning_trail,
                )

        return AgentDiagnosis(
            root_cause=(
                "Fix verified in sandbox, but step limit reached before formal submission."
                if session.verified_for_current_patch
                else "Reached maximum step limit before verifying a fix."
            ),
            patch=session.current_patch or "",
            verified=session.verified_for_current_patch,
            steps_used=max_steps,
            input_tokens=total_in,
            output_tokens=total_out,
            stopped_reason="max_steps",
            reasoning_trail=reasoning_trail,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run CI-Medic single agent on a broken repo.")
    parser.add_argument(
        "repo_path",
        nargs="?",
        default="demo-repos/ci-medic-demo/broken-import",
        help="Path to the broken repository folder.",
    )
    parser.add_argument("--max-steps", type=int, default=12, help="Maximum agent iterations.")
    parser.add_argument("--max-tokens", type=int, default=60_000, help="Token budget cap.")
    parser.add_argument(
        "--install-deps",
        action="store_true",
        help="Hint to install requirements.txt when testing in sandbox.",
    )
    args = parser.parse_args()

    print(f"=== CI-Medic Single Agent: {args.repo_path} ===")
    result = run_single_agent(
        repo_path=args.repo_path,
        max_steps=args.max_steps,
        max_tokens=args.max_tokens,
        install_deps=args.install_deps,
        verbose=True,
    )
    print("\n=== Final Diagnosis ===")
    print(f"Verified Passing: {result.verified}")
    print(f"Stopped Reason:   {result.stopped_reason}")
    print(f"Steps / Tokens:   {result.steps_used} steps | {result.input_tokens + result.output_tokens} tokens")
    print(f"Confidence:       {result.confidence}")
    print(f"Root Cause:       {result.root_cause}")
    if result.summary:
        print(f"Summary:          {result.summary}")
    if result.error_message:
        print(f"Error:            {result.error_message}")
    if result.patch:
        print(f"\n--- Verified Patch ---\n{result.patch}")

    return 0 if result.verified else 1


if __name__ == "__main__":
    raise SystemExit(main())
