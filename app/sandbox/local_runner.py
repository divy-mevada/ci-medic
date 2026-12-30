"""Local subprocess sandbox runner for GitHub Actions runners (no nested Docker required)."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import List, Optional

from app.core.config import settings
from app.sandbox.models import SandboxResult


class LocalSandboxRunner:
    """
    Executes tests/checks in an isolated temporary directory directly on the host/CI runner.

    Used inside GitHub Actions (where the job already runs inside an isolated VM) so users
    can run `ci-medic` without Docker-in-Docker setup.
    """

    def __init__(self, timeout_seconds: int = settings.SANDBOX_TIMEOUT_SECONDS):
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def _apply_patch(workspace: Path, patch: str) -> Optional[str]:
        patch_file = workspace / "proposed_fix.patch"
        normalized = patch.replace("\r\n", "\n")
        if not normalized.endswith("\n"):
            normalized += "\n"
        patch_file.write_bytes(normalized.encode("utf-8"))
        try:
            proc = subprocess.run(
                ["git", "-c", "safe.directory=*", "apply", "--recount", "--whitespace=fix", str(patch_file)],
                cwd=workspace,
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                patch_file.write_bytes(normalized.replace("\n", "\r\n").encode("utf-8"))
                proc2 = subprocess.run(
                    ["git", "-c", "safe.directory=*", "apply", "--recount", str(patch_file)],
                    cwd=workspace,
                    capture_output=True,
                    text=True,
                )
                if proc2.returncode != 0:
                    return proc.stderr or proc2.stderr or "Patch failed to apply."
            return None
        finally:
            patch_file.unlink(missing_ok=True)

    def run_tests(
        self,
        repo_path: str | Path,
        patch: Optional[str] = None,
        command: Optional[List[str]] = None,
        install_deps: bool = False,
    ) -> SandboxResult:
        """Copy repo_path to a disposable temp folder, apply optional patch, and run command."""
        repo_path = Path(repo_path).resolve()
        if not repo_path.exists():
            return SandboxResult(
                exit_code=-1,
                error_message=f"Repository path does not exist: {repo_path}",
            )

        if command is None:
            command = [sys.executable, "-m", "pytest", "-v"]

        start_time = time.time()
        with tempfile.TemporaryDirectory(
            prefix="ci_medic_local_", ignore_cleanup_errors=True
        ) as temp_dir:
            workspace = Path(temp_dir) / "workspace"
            shutil.copytree(repo_path, workspace, dirs_exist_ok=True)

            patch_applied = bool(patch and patch.strip())
            if patch_applied and patch is not None:
                patch_err = self._apply_patch(workspace, patch)
                if patch_err:
                    return SandboxResult(
                        exit_code=1,
                        stderr=patch_err,
                        duration_seconds=round(time.time() - start_time, 2),
                        patch_applied=True,
                    )

            env = dict(os.environ)
            python_paths = [str(workspace)]

            if install_deps and (workspace / "requirements.txt").exists():
                deps_dir = workspace / ".ci_medic_deps"
                install_proc = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "pip",
                        "install",
                        "--no-cache-dir",
                        "-q",
                        "-r",
                        "requirements.txt",
                        "--target",
                        str(deps_dir),
                    ],
                    cwd=workspace,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_seconds,
                )
                if install_proc.returncode != 0:
                    return SandboxResult(
                        exit_code=install_proc.returncode,
                        stdout=install_proc.stdout,
                        stderr=install_proc.stderr,
                        duration_seconds=round(time.time() - start_time, 2),
                        patch_applied=patch_applied,
                    )
                python_paths.append(str(deps_dir))

            if env.get("PYTHONPATH"):
                python_paths.append(env["PYTHONPATH"])
            env["PYTHONPATH"] = os.pathsep.join(python_paths)

            try:
                proc = subprocess.run(
                    command,
                    cwd=workspace,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_seconds,
                )
                return SandboxResult(
                    exit_code=proc.returncode,
                    stdout=proc.stdout,
                    stderr=proc.stderr,
                    duration_seconds=round(time.time() - start_time, 2),
                    timed_out=False,
                    patch_applied=patch_applied,
                )
            except subprocess.TimeoutExpired as exc:
                stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
                stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
                return SandboxResult(
                    exit_code=-1,
                    stdout=stdout,
                    stderr=stderr,
                    duration_seconds=round(time.time() - start_time, 2),
                    timed_out=True,
                    patch_applied=patch_applied,
                )
