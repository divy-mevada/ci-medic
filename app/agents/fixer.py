"""Fixer agent: turns a RootCauseHypothesis (and optional verifier feedback) into a patch."""
from typing import Any, Dict, List, Optional, Tuple

from app.agents.llm_client import BaseLLMClient, create_llm_client
from app.agents.models import RootCauseHypothesis
from app.tools.registry import TOOL_SCHEMAS, ToolExecutor
from app.tools.sandbox_tools import SandboxSession

FIXER_SYSTEM_PROMPT = """You are the CI-Medic Fixer Agent.
Your ONLY job is to apply a minimal, accurate patch to fix the diagnosed bug.
1. Use `read_file` if you need exact line numbers before editing.
2. Call `apply_patch` with a clean minimal patch (do not rewrite docstrings or unrelated lines).
3. Once `apply_patch` succeeds, immediately call `submit_patch` with a short 1-2 sentence summary.
Do NOT try to run tests yourself—you do not have a test-runner tool. The Verifier will run tests in Docker right after you call `submit_patch`."""

SUBMIT_PATCH_SCHEMA: Dict[str, Any] = {
    "name": "submit_patch",
    "description": "Finalize your applied patch so the Verifier can run tests in Docker.",
    "input_schema": {
        "type": "object",
        "properties": {
            "summary": {"type": "string", "description": "Short summary of the change made."},
        },
        "required": ["summary"],
    },
}

FIXER_TOOLS = [t for t in TOOL_SCHEMAS if t["name"] in ("read_file", "apply_patch")]


def run_fixer_agent(
    hypothesis: RootCauseHypothesis,
    session: SandboxSession,
    llm_client: Optional[BaseLLMClient] = None,
    verifier_feedback: str = "",
    attempt: int = 1,
    max_steps: int = 5,
    verbose: bool = True,
) -> Tuple[str, int, int]:
    """
    Generate and apply a candidate patch into `session`.

    Returns:
        (summary_text, input_tokens, output_tokens)
    """
    client = llm_client or create_llm_client(role="fixer")
    executor = ToolExecutor(session)
    tools = [*FIXER_TOOLS, SUBMIT_PATCH_SCHEMA]

    feedback_section = (
        f"\n\nPrevious attempt FAILED verification in Docker:\n{verifier_feedback}\n"
        "Inspect the failure carefully and apply a corrected patch."
        if verifier_feedback
        else ""
    )

    messages: List[Dict[str, Any]] = [
        {
            "role": "user",
            "content": (
                f"Attempt #{attempt}: Apply a patch to resolve this root cause:\n"
                f"- Root cause: {hypothesis.root_cause}\n"
                f"- Affected files: {hypothesis.affected_files}\n"
                f"- Fix plan: {hypothesis.fix_plan}"
                f"{feedback_section}"
            ),
        }
    ]

    total_in = 0
    total_out = 0
    summary = hypothesis.fix_plan

    for step in range(1, max_steps + 1):
        resp = client.chat(system_prompt=FIXER_SYSTEM_PROMPT, messages=messages, tools=tools)
        total_in += resp.input_tokens
        total_out += resp.output_tokens

        messages.append({"role": "assistant", "text": resp.text, "tool_calls": resp.tool_calls})

        if not resp.tool_calls:
            if session.current_patch:
                return resp.text.strip() or summary, total_in, total_out
            messages.append({"role": "user", "content": "Call `apply_patch` to apply your fix, then `submit_patch`."})
            continue

        tool_results: List[Dict[str, Any]] = []
        done = False

        for tc in resp.tool_calls:
            if tc.name == "submit_patch":
                if not session.current_patch:
                    output, is_err = "Cannot submit: no patch has been applied yet. Call `apply_patch` first.", True
                else:
                    summary = str(tc.arguments.get("summary", summary))
                    output, is_err = "Patch submitted for sandbox verification.", False
                    done = True
            elif tc.name in ("read_file", "apply_patch"):
                output, is_err = executor.execute(tc.name, tc.arguments)
            else:
                output, is_err = f"Tool '{tc.name}' is not available to Fixer.", True

            if verbose:
                preview = output.replace("\n", " ")[:140]
                print(f"[Fixer #{attempt}.{step}] {tc.name} -> [{'ERR' if is_err else 'OK'}] {preview}")

            tool_results.append({
                "tool_call_id": tc.id,
                "name": tc.name,
                "content": output,
                "is_error": is_err,
            })

        messages.append({"role": "tool_results", "results": tool_results})

        if done:
            return summary, total_in, total_out

    return summary, total_in, total_out
