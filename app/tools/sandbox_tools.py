"""Sandbox execution and patch-management session tools for AI agents."""
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Optional

from app.sandbox.models import SandboxResult
from app.sandbox.runner import DockerSandboxRunner
from app.tools.file_tools import resolve_safe_path


class SandboxSession:
    """
    Isolated working session for one agent debugging run.

    Copies the target repository into a disposable git-backed temp directory so:
    - The original repository on disk is never modified.
    - Each `apply_patch` resets to the clean baseline before applying, avoiding cumulative diff errors.
    - `run_in_sandbox` runs tests in Docker against the current working state.
    """

    def __init__(
        self,
        repo_path: str | Path,
        runner: Optional[DockerSandboxRunner] = None,
    ):
        self.source_repo = Path(repo_path).resolve()
        if not self.source_repo.exists():
            raise FileNotFoundError(f"Repository path does not exist: {self.source_repo}")

        self.runner = runner or DockerSandboxRunner()
        self._temp_dir = tempfile.TemporaryDirectory(
            prefix="ci_medic_agent_", ignore_cleanup_errors=True
        )
        self.work_dir = Path(self._temp_dir.name) / "repo"
        shutil.copytree(
            self.source_repo,
            self.work_dir,
            ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"),
        )
        self._init_baseline_git()

        self.current_patch: Optional[str] = None
        self.last_result: Optional[SandboxResult] = None
        self.verified_for_current_patch: bool = False

    def _init_baseline_git(self) -> None:
        """Initialize a clean git baseline in work_dir for reliable patch reset/apply."""
        self._git(["init"])
        self._git(["config", "user.name", "ci-medic"])
        self._git(["config", "user.email", "bot@ci-medic.local"])
        self._git(["add", "."])
        self._git(["commit", "-m", "baseline"])

    def _git(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=self.work_dir,
            check=True,
            capture_output=True,
            text=True,
        )

    def reset_to_baseline(self) -> None:
        """Restore work_dir back to the original unmodified baseline."""
        self._git(["reset", "--hard", "HEAD"])
        self._git(["clean", "-fd"])
        self.current_patch = None
        self.verified_for_current_patch = False

    @staticmethod
    def _find_sublist(haystack: list[str], needle: list[str]) -> int:
        """Return the start index of needle inside haystack, or -1 if not found."""
        if not needle:
            return 0
        limit = len(haystack) - len(needle) + 1
        for idx in range(limit):
            if haystack[idx : idx + len(needle)] == needle:
                return idx
        return -1

    def _apply_begin_patch(self, patch_text: str) -> Optional[str]:
        """
        Parse and apply OpenAI-style '*** Begin Patch' format inside work_dir.

        Returns None on success, or an error string on failure.
        """
        lines = patch_text.replace("\r\n", "\n").splitlines()
        i = 0
        applied_any = False

        while i < len(lines):
            line = lines[i]
            if line in ("*** Begin Patch", "*** End Patch") or not line.strip():
                i += 1
                continue

            if line.startswith("*** Delete File: "):
                rel_path = line.removeprefix("*** Delete File: ").strip()
                target = resolve_safe_path(self.work_dir, rel_path)
                if not target.exists():
                    return f"Patch failed to apply: file not found '{rel_path}'"
                target.unlink()
                applied_any = True
                i += 1
                continue

            if line.startswith("*** Add File: "):
                rel_path = line.removeprefix("*** Add File: ").strip()
                target = resolve_safe_path(self.work_dir, rel_path)
                target.parent.mkdir(parents=True, exist_ok=True)
                i += 1
                new_lines: list[str] = []
                while i < len(lines) and not lines[i].startswith("*** "):
                    if lines[i].startswith("+"):
                        new_lines.append(lines[i][1:])
                    else:
                        new_lines.append(lines[i])
                    i += 1
                target.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
                applied_any = True
                continue

            if line.startswith("*** Update File: "):
                rel_path = line.removeprefix("*** Update File: ").strip()
                target = resolve_safe_path(self.work_dir, rel_path)
                if not target.exists():
                    return f"Patch failed to apply: file not found '{rel_path}'"

                raw = target.read_text(encoding="utf-8")
                eol = "\r\n" if "\r\n" in raw else "\n"
                file_lines = raw.replace("\r\n", "\n").splitlines()
                i += 1

                while i < len(lines) and not lines[i].startswith("*** "):
                    if not lines[i].startswith("@@"):
                        i += 1
                        continue
                    i += 1
                    old_block: list[str] = []
                    new_block: list[str] = []
                    while i < len(lines) and not lines[i].startswith(("@@", "*** ")):
                        hline = lines[i]
                        if hline.startswith("-"):
                            old_block.append(hline[1:])
                        elif hline.startswith("+"):
                            new_block.append(hline[1:])
                        elif hline.startswith(" "):
                            old_block.append(hline[1:])
                            new_block.append(hline[1:])
                        else:
                            old_block.append(hline)
                            new_block.append(hline)
                        i += 1

                    pos = self._find_sublist(file_lines, old_block)
                    if pos == -1:
                        return f"Patch failed to apply: context/lines not found in '{rel_path}'"
                    file_lines = file_lines[:pos] + new_block + file_lines[pos + len(old_block) :]
                    applied_any = True

                target.write_bytes((eol.join(file_lines) + eol).encode("utf-8"))
                continue

            return f"Patch failed to apply: unrecognized directive '{line}'"

        if not applied_any:
            return "Patch failed to apply: no file changes found in patch."
        return None

    def apply_patch(self, patch: str) -> str:
        """
        Validate and apply a unified diff (or *** Begin Patch) against the clean baseline.

        Returns a status message for the agent (never raises on invalid patch syntax).
        """
        if not patch or not patch.strip():
            self.reset_to_baseline()
            return "Workspace reset to clean baseline (empty patch)."

        self.reset_to_baseline()

        if "*** Begin Patch" in patch or "*** Update File:" in patch:
            try:
                err = self._apply_begin_patch(patch)
            except ValueError as e:
                self.reset_to_baseline()
                return f"Patch failed to apply: {e}"
            if err:
                self.reset_to_baseline()
                return err
            self._git(["add", "-N", "."])
            diff_proc = self._git(["diff"])
            self.current_patch = diff_proc.stdout
            self.verified_for_current_patch = False
            return "Patch applied cleanly to working copy."

        patch_file = self.work_dir / ".ci_medic_candidate.patch"
        normalized = patch.replace("\r\n", "\n")
        if not normalized.endswith("\n"):
            normalized += "\n"
        patch_file.write_bytes(normalized.encode("utf-8"))

        try:
            apply_proc = subprocess.run(
                ["git", "apply", "--recount", "--whitespace=fix", str(patch_file)],
                cwd=self.work_dir,
                capture_output=True,
                text=True,
            )
            if apply_proc.returncode != 0:
                # Retry with CRLF in case target file uses Windows line endings
                patch_file.write_bytes(normalized.replace("\n", "\r\n").encode("utf-8"))
                apply_proc_crlf = subprocess.run(
                    ["git", "apply", "--recount", str(patch_file)],
                    cwd=self.work_dir,
                    capture_output=True,
                    text=True,
                )
                if apply_proc_crlf.returncode != 0:
                    self.reset_to_baseline()
                    return f"Patch failed to apply:\n{apply_proc.stderr.strip()}"

            patch_file.unlink(missing_ok=True)
            diff_proc = self._git(["diff"])
            self.current_patch = diff_proc.stdout
            self.verified_for_current_patch = False
            return "Patch applied cleanly to working copy."
        finally:
            patch_file.unlink(missing_ok=True)

    def run_in_sandbox(self, install_deps: bool = False) -> str:
        """Execute pytest inside the Docker sandbox against the current work_dir state."""
        result = self.runner.run_tests(self.work_dir, install_deps=install_deps)
        self.last_result = result
        self.verified_for_current_patch = bool(result.passed and self.current_patch)

        output_parts = [
            f"passed: {result.passed}",
            f"exit_code: {result.exit_code}",
            f"timed_out: {result.timed_out}",
            f"duration_seconds: {result.duration_seconds}",
        ]
        if result.error_message:
            output_parts.append(f"error_message: {result.error_message}")
        if result.stdout:
            output_parts.append(f"--- STDOUT ---\n{result.stdout[-4000:]}")
        if result.stderr:
            output_parts.append(f"--- STDERR ---\n{result.stderr[-2000:]}")
        return "\n".join(output_parts)

    def close(self) -> None:
        """Clean up the temporary session workspace."""
        self._temp_dir.cleanup()

    def __enter__(self) -> "SandboxSession":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
