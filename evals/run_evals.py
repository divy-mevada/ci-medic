"""Automated evaluation harness and Markdown scorecard generator for CI-Medic."""
import argparse
import json
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from pydantic import BaseModel

from app.agents.orchestrator import run_multi_agent
from app.agents.single_agent import run_single_agent
from app.sandbox.runner import DockerSandboxRunner
from evals.dataset import EVAL_CASES, EvalCase, materialize_case


class EvalCaseResult(BaseModel):
    """Recorded metrics for one benchmark case."""

    case_id: str
    category: str
    difficulty: str
    fixed: bool
    attempts_used: int
    duration_seconds: float
    input_tokens: int
    output_tokens: int
    total_tokens: int
    estimated_cost_usd: float
    stopped_reason: str
    error_message: Optional[str] = None


def estimate_cost_usd(
    input_tokens: int,
    output_tokens: int,
    input_price_per_m: float = 0.15,
    output_price_per_m: float = 0.60,
) -> float:
    """Compute estimated USD cost given per-million-token pricing."""
    cost = (input_tokens / 1_000_000) * input_price_per_m + (
        output_tokens / 1_000_000
    ) * output_price_per_m
    return round(cost, 6)


def format_markdown_report(results: List[EvalCaseResult]) -> str:
    """Format aggregate stats, per-category accuracy, and per-case table in Markdown."""
    total = len(results)
    fixed_count = sum(1 for r in results if r.fixed)
    fix_rate = (fixed_count / total * 100.0) if total else 0.0
    avg_attempts = (sum(r.attempts_used for r in results) / total) if total else 0.0
    avg_duration = (sum(r.duration_seconds for r in results) / total) if total else 0.0
    avg_tokens = (sum(r.total_tokens for r in results) / total) if total else 0.0
    avg_cost = (sum(r.estimated_cost_usd for r in results) / total) if total else 0.0

    by_cat: Dict[str, List[EvalCaseResult]] = defaultdict(list)
    for item in results:
        by_cat[item.category].append(item)

    lines = [
        "## CI-Medic Evaluation Scorecard",
        "",
        f"**Overall:** Fixes **{fixed_count}/{total} ({fix_rate:.1f}%)** | "
        f"Avg Attempts: **{avg_attempts:.2f}** | "
        f"Avg Time: **{avg_duration:.1f}s** | "
        f"Avg Tokens: **{avg_tokens:.0f}** | "
        f"Avg Est. Cost: **${avg_cost:.4f}**",
        "",
        "### Breakdown by Category",
        "",
        "| Category | Passed | Total | Fix Rate | Avg Attempts | Avg Time (s) |",
        "|---|---:|---:|---:|---:|---:|",
    ]

    for cat in sorted(by_cat):
        items = by_cat[cat]
        c_fixed = sum(1 for i in items if i.fixed)
        c_rate = c_fixed / len(items) * 100.0
        c_att = sum(i.attempts_used for i in items) / len(items)
        c_dur = sum(i.duration_seconds for i in items) / len(items)
        lines.append(
            f"| `{cat}` | {c_fixed} | {len(items)} | {c_rate:.0f}% | {c_att:.2f} | {c_dur:.1f} |"
        )

    lines.extend(
        [
            "",
            "### Per-Case Results",
            "",
            "| Case | Category | Fixed | Attempts | Time (s) | Tokens | Est. Cost | Reason |",
            "|---|---|---|---:|---:|---:|---:|---|",
        ]
    )

    for r in results:
        mark = "PASS" if r.fixed else "FAIL"
        lines.append(
            f"| `{r.case_id}` | `{r.category}` | {mark} | {r.attempts_used} | "
            f"{r.duration_seconds:.1f} | {r.total_tokens} | ${r.estimated_cost_usd:.4f} | {r.stopped_reason} |"
        )

    return "\n".join(lines)


def run_eval_case(
    case: EvalCase,
    mode: str = "multi",
    max_attempts: int = 3,
    input_price_per_m: float = 0.15,
    output_price_per_m: float = 0.60,
    runner: Optional[DockerSandboxRunner] = None,
    multi_agent_fn: Callable[..., Any] = run_multi_agent,
    single_agent_fn: Callable[..., Any] = run_single_agent,
) -> EvalCaseResult:
    """Materialize one broken repo in a temp folder and score CI-Medic on it."""
    start = time.time()
    with tempfile.TemporaryDirectory(prefix=f"eval_{case.case_id}_", ignore_cleanup_errors=True) as tmp:
        repo_dir = materialize_case(case, Path(tmp) / case.case_id)

        if mode == "single":
            diag = single_agent_fn(
                repo_path=repo_dir,
                runner=runner,
                install_deps=case.install_deps,
                verbose=False,
            )
            fixed = diag.verified
            attempts_used = diag.steps_used
            in_tok = diag.input_tokens
            out_tok = diag.output_tokens
            stopped_reason = diag.stopped_reason
            error_msg = diag.error_message
        else:
            res = multi_agent_fn(
                repo_path=repo_dir,
                runner=runner,
                max_attempts=max_attempts,
                install_deps=case.install_deps,
                verbose=False,
            )
            fixed = res.verified
            attempts_used = res.attempts_used
            in_tok = res.total_input_tokens
            out_tok = res.total_output_tokens
            stopped_reason = res.stopped_reason
            error_msg = res.error_message

    duration = round(time.time() - start, 2)
    return EvalCaseResult(
        case_id=case.case_id,
        category=case.category,
        difficulty=case.difficulty,
        fixed=fixed,
        attempts_used=attempts_used,
        duration_seconds=duration,
        input_tokens=in_tok,
        output_tokens=out_tok,
        total_tokens=in_tok + out_tok,
        estimated_cost_usd=estimate_cost_usd(in_tok, out_tok, input_price_per_m, output_price_per_m),
        stopped_reason=stopped_reason,
        error_message=error_msg,
    )


def score_eval_suite(
    cases: List[EvalCase],
    mode: str = "multi",
    max_attempts: int = 3,
    input_price_per_m: float = 0.15,
    output_price_per_m: float = 0.60,
    runner: Optional[DockerSandboxRunner] = None,
    multi_agent_fn: Callable[..., Any] = run_multi_agent,
    single_agent_fn: Callable[..., Any] = run_single_agent,
    verbose: bool = True,
) -> List[EvalCaseResult]:
    """Run and score every case in `cases` sequentially."""
    results: List[EvalCaseResult] = []
    for idx, case in enumerate(cases, start=1):
        if verbose:
            print(f"[{idx}/{len(cases)}] Evaluating {case.case_id} ({case.category})...")
        item = run_eval_case(
            case=case,
            mode=mode,
            max_attempts=max_attempts,
            input_price_per_m=input_price_per_m,
            output_price_per_m=output_price_per_m,
            runner=runner,
            multi_agent_fn=multi_agent_fn,
            single_agent_fn=single_agent_fn,
        )
        results.append(item)
        if verbose:
            status = "PASS" if item.fixed else "FAIL"
            print(
                f"    -> [{status}] attempts={item.attempts_used} "
                f"time={item.duration_seconds}s tokens={item.total_tokens} "
                f"reason={item.stopped_reason}"
            )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Run CI-Medic Phase 6 benchmark evaluation suite.")
    parser.add_argument("--mode", choices=["multi", "single"], default="multi", help="Agent mode to evaluate.")
    parser.add_argument("--category", default=None, help="Filter cases by category.")
    parser.add_argument("--case", default=None, help="Run only one specific case_id.")
    parser.add_argument("--limit", type=int, default=None, help="Cap number of cases to run.")
    parser.add_argument("--max-attempts", type=int, default=3, help="Max Fixer->Verifier retries.")
    parser.add_argument("--input-price-per-m", type=float, default=0.15, help="USD per 1M input tokens.")
    parser.add_argument("--output-price-per-m", type=float, default=0.60, help="USD per 1M output tokens.")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("evals/results/latest.json"),
        help="Path to write JSON eval results.",
    )
    args = parser.parse_args()

    selected = list(EVAL_CASES)
    if args.category:
        selected = [c for c in selected if c.category == args.category]
    if args.case:
        selected = [c for c in selected if c.case_id == args.case]
    if args.limit is not None:
        selected = selected[: args.limit]

    if not selected:
        print("No matching eval cases found.")
        return 1

    print(f"=== Running {len(selected)} CI-Medic eval case(s) in '{args.mode}' mode ===")
    results = score_eval_suite(
        cases=selected,
        mode=args.mode,
        max_attempts=args.max_attempts,
        input_price_per_m=args.input_price_per_m,
        output_price_per_m=args.output_price_per_m,
        verbose=True,
    )

    markdown = format_markdown_report(results)
    print("\n" + markdown)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps([r.model_dump() for r in results], indent=2),
        encoding="utf-8",
    )
    print(f"\nSaved JSON report to: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
