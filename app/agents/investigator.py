"""Investigator agent: inspects repository files (read-only) to build a root-cause hypothesis."""
from typing import Any, Dict, List, Optional, Tuple

from pydantic import ValidationError

from app.agents.llm_client import BaseLLMClient, create_llm_client
from app.agents.models import RootCauseHypothesis, TriageReport, parse_json_model
from app.tools.registry import TOOL_SCHEMAS, ToolExecutor
from app.tools.sandbox_tools import SandboxSession

INVESTIGATOR_SYSTEM_PROMPT = """You are the CI-Medic Investigator Agent.
Given a triage summary of a CI failure, inspect the codebase using `list_files`, `search_code`, and `read_file` to pinpoint the exact root cause and line numbers.
Check both application/test code AND CI/CD or config files (`.github/workflows/*.yml`, `pyproject.toml`, `requirements.txt`, `Dockerfile`) when relevant.
Do NOT write patches yet—when you understand the bug, call `submit_hypothesis` with the root cause, affected files, and a precise fix plan for the Fixer agent."""

SUBMIT_HYPOTHESIS_SCHEMA: Dict[str, Any] = {
    "name": "submit_hypothesis",
    "description": "Submit the root-cause diagnosis and concrete fix plan.",
    "input_schema": {
        "type": "object",
        "properties": {
            "root_cause": {"type": "string", "description": "Exact root cause with file names and line numbers."},
            "affected_files": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Files that need edits.",
            },
            "fix_plan": {"type": "string", "description": "Exact step-by-step code/dependency change needed."},
            "install_deps_needed": {
                "type": "boolean",
                "description": "True if requirements.txt must be edited and installed.",
            },
            "confidence": {"type": "number", "description": "Confidence from 0.0 to 1.0."},
        },
        "required": ["root_cause", "affected_files", "fix_plan"],
    },
}

READ_ONLY_TOOLS = [t for t in TOOL_SCHEMAS if t["name"] in ("list_files", "read_file", "search_code")]


def run_investigator_agent(
    triage: TriageReport,
    session: SandboxSession,
    llm_client: Optional[BaseLLMClient] = None,
    max_steps: int = 6,
    verbose: bool = True,
) -> Tuple[RootCauseHypothesis, int, int]:
    """
    Inspect repository files and return (RootCauseHypothesis, input_tokens, output_tokens).
    """
    client = llm_client or create_llm_client(role="investigator")
    executor = ToolExecutor(session)
    tools = [*READ_ONLY_TOOLS, SUBMIT_HYPOTHESIS_SCHEMA]

    messages: List[Dict[str, Any]] = [
        {
            "role": "user",
            "content": (
                "Investigate this triaged CI failure and produce a fix plan:\n"
                f"- Error type: {triage.error_type}\n"
                f"- Failing test: {triage.failing_test}\n"
                f"- Relevant files: {triage.relevant_files}\n"
                f"- Extracted error:\n{triage.extracted_error}"
            ),
        }
    ]

    total_in = 0
    total_out = 0

    for step in range(1, max_steps + 1):
        resp = client.chat(system_prompt=INVESTIGATOR_SYSTEM_PROMPT, messages=messages, tools=tools)
        total_in += resp.input_tokens
        total_out += resp.output_tokens

        messages.append({"role": "assistant", "text": resp.text, "tool_calls": resp.tool_calls})

        if not resp.tool_calls:
            parsed = parse_json_model(resp.text, RootCauseHypothesis)
            if parsed is not None:
                if verbose:
                    print(f"[Investigator] Hypothesis: {parsed.root_cause}")
                return parsed, total_in, total_out
            messages.append({"role": "user", "content": "Call `submit_hypothesis` once you finish reading files."})
            continue

        tool_results: List[Dict[str, Any]] = []
        hypothesis: Optional[RootCauseHypothesis] = None

        for tc in resp.tool_calls:
            if tc.name == "submit_hypothesis":
                if "_json_error" in tc.arguments:
                    output, is_err = f"Tool error: {tc.arguments['_json_error']}", True
                else:
                    try:
                        hypothesis = RootCauseHypothesis.model_validate(tc.arguments)
                        output, is_err = "Hypothesis accepted.", False
                    except ValidationError as exc:
                        output, is_err = f"Tool error: {exc}", True
            elif tc.name in ("list_files", "read_file", "search_code"):
                output, is_err = executor.execute(tc.name, tc.arguments)
            else:
                output, is_err = f"Tool '{tc.name}' is not available to Investigator.", True

            if verbose:
                preview = output.replace("\n", " ")[:140]
                print(f"[Investigator Step {step}] {tc.name} -> [{'ERR' if is_err else 'OK'}] {preview}")

            tool_results.append({
                "tool_call_id": tc.id,
                "name": tc.name,
                "content": output,
                "is_error": is_err,
            })

        messages.append({"role": "tool_results", "results": tool_results})

        if hypothesis is not None:
            return hypothesis, total_in, total_out

    return (
        RootCauseHypothesis(
            root_cause=triage.extracted_error[:400],
            affected_files=triage.relevant_files,
            fix_plan="Fix the error identified in triage.",
            install_deps_needed=triage.install_deps_needed,
            confidence=0.4,
        ),
        total_in,
        total_out,
    )
