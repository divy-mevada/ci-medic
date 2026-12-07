"""Unit tests for the Phase 6 evaluation dataset and scoring harness."""
from pathlib import Path

from app.agents.models import MultiAgentResult
from evals.dataset import EVAL_CASES, materialize_case
from evals.run_evals import estimate_cost_usd, format_markdown_report, score_eval_suite


def test_eval_dataset_has_16_unique_cases_and_materializes(tmp_path: Path):
    assert len(EVAL_CASES) == 16
    ids = [c.case_id for c in EVAL_CASES]
    assert len(ids) == len(set(ids))

    categories = {c.category for c in EVAL_CASES}
    assert {"import_error", "logic_bug", "edge_case", "type_error", "syntax_error", "dependency_error"} <= categories

    dest = materialize_case(EVAL_CASES[0], tmp_path / "case01")
    assert (dest / "src/math_ops.py").exists()
    assert (dest / "tests/test_math_ops.py").exists()


def test_estimate_cost_usd():
    # 1M input at $0.15 + 0.5M output at $0.60 = $0.45
    assert estimate_cost_usd(1_000_000, 500_000, 0.15, 0.60) == 0.45


def test_score_eval_suite_and_markdown_report():
    subset = EVAL_CASES[:3]

    def fake_multi_agent(repo_path: Path, **kwargs) -> MultiAgentResult:
        is_first_two = "03_missing_typing_import" not in str(repo_path)
        return MultiAgentResult(
            verified=is_first_two,
            attempts_used=1 if is_first_two else 3,
            total_input_tokens=4000,
            total_output_tokens=1000,
            stopped_reason="completed" if is_first_two else "max_attempts",
        )

    results = score_eval_suite(
        cases=subset,
        mode="multi",
        multi_agent_fn=fake_multi_agent,
        verbose=False,
    )

    assert len(results) == 3
    assert sum(1 for r in results if r.fixed) == 2

    md = format_markdown_report(results)
    assert "Fixes **2/3 (66.7%)**" in md
    assert "`01_bad_stdlib_import`" in md
    assert "PASS" in md
    assert "FAIL" in md
