"""Multi-agent orchestrator: Triage -> Investigator -> Fixer <-> Verifier loop -> open_pr."""
import argparse
import shlex
from pathlib import Path
from typing import Any, List, Optional

from app.agents.fixer import run_fixer_agent
from app.agents.investigator import run_investigator_agent
from app.agents.llm_client import BaseLLMClient
from app.agents.models import MultiAgentResult
from app.agents.triage import run_triage_agent
from app.sandbox.models import SandboxResult
from app.tools.github_tools import open_pr
from app.tools.sandbox_tools import SandboxSession


def verify_in_sandbox(
    session: SandboxSession,
    install_deps: bool = False,
    command: Optional[List[str]] = None,
) -> SandboxResult:
    """
    Deterministic Verifier: run tests/checks against the current session workspace.
    """
    result = session.runner.run_tests(
        session.work_dir,
        command=command,
        install_deps=install_deps,
    )
    session.last_result = result
    session.verified_for_current_patch = bool(result.passed and session.current_patch)
    return result


def run_multi_agent(
    repo_path: str | Path,
    ci_logs: Optional[str] = None,
    runner: Optional[Any] = None,
    triage_client: Optional[BaseLLMClient] = None,
    investigator_client: Optional[BaseLLMClient] = None,
    fixer_client: Optional[BaseLLMClient] = None,
    max_attempts: int = 3,
    install_deps: bool = False,
    verify_command: Optional[List[str]] = None,
    open_pr_config: Optional[dict] = None,
    verbose: bool = True,
) -> MultiAgentResult:
    """
    Run the full Phase 4 pipeline:
      1. Capture/load CI logs
      2. Triage Agent extracts real error
      3. Investigator Agent builds RootCauseHypothesis
      4. Fixer <-> Verifier retry loop (up to `max_attempts`, default 3)
      5. Optional `open_pr` once verified green
    """
    total_in = 0
    total_out = 0

    with SandboxSession(repo_path, runner=runner) as session:
        # Step 1: If no GitHub CI logs provided (e.g., local CLI run), reproduce failure in sandbox
        if not ci_logs or not ci_logs.strip():
            if verbose:
                print("[Orchestrator] No external CI logs provided; reproducing failure in sandbox...")
            repro = verify_in_sandbox(session, install_deps=False, command=verify_command)
            ci_logs = f"EXIT_CODE={repro.exit_code}\nSTDOUT:\n{repro.stdout}\nSTDERR:\n{repro.stderr}"

        # Step 2: Triage Agent
        triage, in_tok, out_tok = run_triage_agent(ci_logs, llm_client=triage_client, verbose=verbose)
        total_in += in_tok
        total_out += out_tok

        # Step 3: Investigator Agent
        hypothesis, in_tok, out_tok = run_investigator_agent(
            triage, session, llm_client=investigator_client, verbose=verbose
        )
        total_in += in_tok
        total_out += out_tok

        need_deps = install_deps or triage.install_deps_needed or hypothesis.install_deps_needed

        # Step 4: Fixer <-> Verifier retry loop
        feedback = ""
        summary = ""
        last_verify: Optional[SandboxResult] = None
        attempts_used = 0

        for attempt in range(1, max_attempts + 1):
            attempts_used = attempt
            summary, in_tok, out_tok = run_fixer_agent(
                hypothesis=hypothesis,
                session=session,
                llm_client=fixer_client,
                verifier_feedback=feedback,
                attempt=attempt,
                verbose=verbose,
            )
            total_in += in_tok
            total_out += out_tok

            if not session.current_patch:
                feedback = "Fixer did not apply any patch. You must call `apply_patch`."
                if verbose:
                    print(f"[Verifier #{attempt}] FAILED: no patch applied.")
                continue

            # If Fixer modified requirements.txt, ensure install_deps runs for verification
            if "requirements.txt" in session.current_patch:
                need_deps = True

            last_verify = verify_in_sandbox(session, install_deps=need_deps, command=verify_command)
            if verbose:
                print(
                    f"[Verifier #{attempt}] passed={last_verify.passed} "
                    f"exit_code={last_verify.exit_code} duration={last_verify.duration_seconds}s"
                )

            if last_verify.passed:
                evidence = (last_verify.stdout or last_verify.stderr).strip()
                pr_url = ""
                pr_branch = ""
                if open_pr_config:
                    pr_res = open_pr(
                        repo_dir=Path(repo_path),
                        repo_full_name=open_pr_config["repo_full_name"],
                        clone_url=open_pr_config["clone_url"],
                        base_branch=open_pr_config["base_branch"],
                        sha=open_pr_config["sha"],
                        patch=session.current_patch,
                        root_cause=hypothesis.root_cause,
                        summary=summary,
                        test_evidence=evidence,
                        attempts_used=attempts_used,
                        run_url=open_pr_config.get("run_url", ""),
                    )
                    pr_url = pr_res.get("pr_url", "")
                    pr_branch = pr_res.get("branch", "")

                return MultiAgentResult(
                    verified=True,
                    triage=triage,
                    hypothesis=hypothesis,
                    patch=session.current_patch,
                    summary=summary,
                    attempts_used=attempts_used,
                    test_evidence=evidence,
                    pr_url=pr_url,
                    pr_branch=pr_branch,
                    total_input_tokens=total_in,
                    total_output_tokens=total_out,
                    stopped_reason="completed",
                )

            feedback = (
                f"exit_code={last_verify.exit_code}\n"
                f"STDOUT:\n{last_verify.stdout[-2500:]}\n"
                f"STDERR:\n{last_verify.stderr[-1500:]}"
            )

        return MultiAgentResult(
            verified=False,
            triage=triage,
            hypothesis=hypothesis,
            patch=session.current_patch or "",
            summary=summary,
            attempts_used=attempts_used,
            test_evidence=(last_verify.stdout if last_verify else ""),
            total_input_tokens=total_in,
            total_output_tokens=total_out,
            stopped_reason="max_attempts",
            error_message="Verifier did not pass within max retry attempts.",
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Phase 4 CI-Medic multi-agent pipeline locally.")
    parser.add_argument(
        "repo_path",
        nargs="?",
        default="demo-repos/ci-medic-demo/broken-import",
        help="Path to broken repository directory.",
    )
    parser.add_argument("--max-attempts", type=int, default=3, help="Max Fixer->Verifier retries.")
    parser.add_argument("--install-deps", action="store_true", help="Enable requirements.txt install.")
    parser.add_argument(
        "--verify-cmd",
        default=None,
        help="Optional command to verify fixes (e.g. 'ruff check app tests' or 'python -m pytest -v').",
    )
    args = parser.parse_args()

    verify_cmd = shlex.split(args.verify_cmd) if args.verify_cmd else None

    print(f"=== CI-Medic Multi-Agent Pipeline: {args.repo_path} ===")
    res = run_multi_agent(
        repo_path=args.repo_path,
        max_attempts=args.max_attempts,
        install_deps=args.install_deps,
        verify_command=verify_cmd,
        verbose=True,
    )
    print("\n=== Multi-Agent Result ===")
    print(f"Verified Passing: {res.verified}")
    print(f"Attempts Used:    {res.attempts_used}")
    print(f"Stopped Reason:   {res.stopped_reason}")
    print(f"Total Tokens:     {res.total_input_tokens + res.total_output_tokens}")
    if res.hypothesis:
        print(f"Root Cause:       {res.hypothesis.root_cause}")
    if res.summary:
        print(f"Summary:          {res.summary}")
    if res.patch:
        print(f"\n--- Verified Patch ---\n{res.patch}")
    return 0 if res.verified else 1


if __name__ == "__main__":
    raise SystemExit(main())
