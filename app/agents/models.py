"""Pydantic data models for agent tool-calling traces and multi-agent handoffs."""
import json
from typing import Any, Dict, List, Optional, Type, TypeVar
from pydantic import BaseModel, Field, ValidationError

TModel = TypeVar("TModel", bound=BaseModel)


def parse_json_model(text: str, model_cls: Type[TModel]) -> Optional[TModel]:
    """Parse raw JSON (optionally wrapped in markdown code fences) into a Pydantic model."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        cleaned = "\n".join(line for line in lines if not line.strip().startswith("```")).strip()
    if not cleaned.startswith("{"):
        return None
    try:
        return model_cls.model_validate(json.loads(cleaned))
    except (json.JSONDecodeError, ValidationError):
        return None


class ToolCallRecord(BaseModel):
    """Single step in the agent's reasoning and execution trail."""

    step: int = Field(description="1-based loop iteration number.")
    tool_name: str = Field(description="Name of the tool invoked by the LLM.")
    tool_input: Dict[str, Any] = Field(default_factory=dict, description="Arguments passed to the tool.")
    output_preview: str = Field(default="", description="Truncated tool output for readable logs.")
    is_error: bool = Field(default=False, description="Whether the tool returned an error.")


class DiagnosisSubmission(BaseModel):
    """Structured schema enforced when the single agent submits its final diagnosis."""

    root_cause: str = Field(description="Clear explanation of what caused the CI test failure.")
    summary: str = Field(description="Concise summary of the fix applied and verified.")
    confidence: float = Field(ge=0.0, le=1.0, description="Confidence score between 0.0 and 1.0.")


class AgentDiagnosis(BaseModel):
    """Final structured output returned by the Phase 2 single debugging agent."""

    root_cause: str = Field(description="Identified root cause of the failure.")
    patch: str = Field(default="", description="Unified diff patch produced by the agent.")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="Model confidence (0.0-1.0).")
    summary: str = Field(default="", description="Human-readable summary of the resolution.")
    verified: bool = Field(
        default=False,
        description="True only if DockerSandboxRunner confirmed tests pass after the patch.",
    )
    steps_used: int = Field(default=0, description="Number of LLM turns taken.")
    input_tokens: int = Field(default=0, description="Total prompt tokens consumed.")
    output_tokens: int = Field(default=0, description="Total completion tokens consumed.")
    stopped_reason: str = Field(
        default="completed",
        description="Why the loop terminated: completed, max_steps, max_tokens, no_tool_calls, or error.",
    )
    reasoning_trail: List[ToolCallRecord] = Field(
        default_factory=list,
        description="Ordered log of every tool call executed during the run.",
    )
    error_message: Optional[str] = Field(default=None, description="Error details if run aborted.")


class TriageReport(BaseModel):
    """Output of the Triage agent: the real error extracted from noisy CI logs."""

    error_type: str = Field(description="Exception or failure category (e.g. ImportError, AssertionError).")
    failing_test: str = Field(default="", description="Failing test file or test name.")
    relevant_files: List[str] = Field(default_factory=list, description="Source/test files mentioned in error.")
    extracted_error: str = Field(description="Core traceback/error snippet extracted from logs.")
    install_deps_needed: bool = Field(
        default=False,
        description="True if logs indicate a missing third-party Python package or ModuleNotFoundError.",
    )


class RootCauseHypothesis(BaseModel):
    """Output of the Investigator agent: diagnosis and targeted fix plan."""

    root_cause: str = Field(description="Exact root cause in the code or dependencies.")
    affected_files: List[str] = Field(default_factory=list, description="Files that need changes.")
    fix_plan: str = Field(description="Specific editing instructions for the Fixer agent.")
    install_deps_needed: bool = Field(
        default=False,
        description="True if requirements.txt changes require pip install during sandbox verification.",
    )
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)


class MultiAgentResult(BaseModel):
    """Final output of the Phase 4 multi-agent orchestrator."""

    verified: bool = Field(default=False)
    triage: Optional[TriageReport] = None
    hypothesis: Optional[RootCauseHypothesis] = None
    patch: str = Field(default="")
    summary: str = Field(default="")
    attempts_used: int = Field(default=0)
    test_evidence: str = Field(default="")
    pr_url: str = Field(default="")
    pr_branch: str = Field(default="")
    total_input_tokens: int = Field(default=0)
    total_output_tokens: int = Field(default=0)
    stopped_reason: str = Field(default="completed")
    error_message: Optional[str] = None
