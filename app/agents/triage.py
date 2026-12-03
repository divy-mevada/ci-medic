"""Triage agent: extracts the real root error from noisy CI logs using a fast/cheap model."""
from typing import Any, Dict, Optional, Tuple

from pydantic import ValidationError

from app.agents.llm_client import BaseLLMClient, create_llm_client
from app.agents.models import TriageReport, parse_json_model

TRIAGE_SYSTEM_PROMPT = """You are the CI-Medic Triage Agent.
You will receive raw CI logs (which often include checkout, pip install noise, and generic final summaries like '1 failed in 0.2s').
Your job is to find the REAL underlying failure traceback, failing test name, and implicated file paths.
Call `submit_triage` with your structured extraction."""

SUBMIT_TRIAGE_SCHEMA: Dict[str, Any] = {
    "name": "submit_triage",
    "description": "Submit the extracted failure details from the CI log.",
    "input_schema": {
        "type": "object",
        "properties": {
            "error_type": {
                "type": "string",
                "description": "Short exception or failure category, e.g. ImportError, AssertionError, ModuleNotFoundError.",
            },
            "failing_test": {
                "type": "string",
                "description": "Failing test file or function name if present.",
            },
            "relevant_files": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Repository file paths mentioned in the traceback.",
            },
            "extracted_error": {
                "type": "string",
                "description": "The core error/traceback lines, excluding setup noise.",
            },
            "install_deps_needed": {
                "type": "boolean",
                "description": "True if the error is a missing third-party package (e.g. ModuleNotFoundError for a non-repo module).",
            },
        },
        "required": ["error_type", "extracted_error"],
    },
}


def run_triage_agent(
    ci_logs: str,
    llm_client: Optional[BaseLLMClient] = None,
    verbose: bool = True,
) -> Tuple[TriageReport, int, int]:
    """
    Analyze raw CI logs and return (TriageReport, input_tokens, output_tokens).
    """
    client = llm_client or create_llm_client(role="triage")
    trimmed_logs = ci_logs[-12_000:] if len(ci_logs) > 12_000 else ci_logs

    messages: list[Dict[str, Any]] = [
        {
            "role": "user",
            "content": f"Extract the real failure from these CI logs:\n\n{trimmed_logs}",
        }
    ]

    total_in = 0
    total_out = 0

    for attempt in range(2):
        resp = client.chat(
            system_prompt=TRIAGE_SYSTEM_PROMPT,
            messages=messages,
            tools=[SUBMIT_TRIAGE_SCHEMA],
        )
        total_in += resp.input_tokens
        total_out += resp.output_tokens

        for tc in resp.tool_calls:
            if tc.name == "submit_triage" and "_json_error" not in tc.arguments:
                try:
                    report = TriageReport.model_validate(tc.arguments)
                    if verbose:
                        print(f"[Triage] {report.error_type} | test={report.failing_test} | files={report.relevant_files}")
                    return report, total_in, total_out
                except ValidationError as exc:
                    messages.append({"role": "assistant", "text": resp.text, "tool_calls": resp.tool_calls})
                    messages.append({
                        "role": "tool_results",
                        "results": [{"tool_call_id": tc.id, "name": tc.name, "content": f"Validation error: {exc}", "is_error": True}],
                    })
                    break
        else:
            parsed = parse_json_model(resp.text, TriageReport)
            if parsed is not None:
                if verbose:
                    print(f"[Triage] {parsed.error_type} | test={parsed.failing_test} | files={parsed.relevant_files}")
                return parsed, total_in, total_out

            if attempt == 0:
                messages.append({"role": "assistant", "text": resp.text, "tool_calls": []})
                messages.append({"role": "user", "content": "Call `submit_triage` now with the extracted error."})

    # Safe fallback if model could not structure output
    fallback = TriageReport(
        error_type="UnknownError",
        extracted_error=trimmed_logs[-1500:],
    )
    return fallback, total_in, total_out
