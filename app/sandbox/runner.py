"""Docker sandbox runner for executing tests safely in disposable containers."""
import argparse
import io
import os
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import docker
from docker.errors import APIError, DockerException, NotFound

from app.core.config import settings
from app.sandbox.models import SandboxResult


class DockerSandboxRunner:
    """Manages isolated test execution in throwaway Docker containers."""

    def __init__(
        self,
        image_name: str = settings.SANDBOX_IMAGE,
        user: Optional[str] = settings.SANDBOX_USER,
        timeout_seconds: int = settings.SANDBOX_TIMEOUT_SECONDS,
        memory_limit: str = settings.SANDBOX_MEMORY_LIMIT,
        cpu_limit: float = settings.SANDBOX_CPU_LIMIT,
        use_archive: bool = settings.SANDBOX_USE_ARCHIVE,
    ):
        self.image_name = image_name
        self.user = user
        self.timeout_seconds = timeout_seconds
        self.memory_limit = memory_limit
        self.cpu_limit = cpu_limit
        self.use_archive = use_archive
        self._client: Optional[docker.DockerClient] = None

    @property
    def client(self) -> docker.DockerClient:
        """Lazily initialize Docker client."""
        if self._client is None:
            try:
                self._client = docker.from_env()
                self._client.ping()
            except DockerException as e:
                raise RuntimeError(
                    f"Failed to connect to Docker daemon: {e}. Is Docker Desktop running?"
                ) from e
        return self._client

    @staticmethod
    def _build_workspace_tar(workspace: Path) -> bytes:
        """Package workspace contents into an in-memory tar stream for container.put_archive."""
        def _own_by_sandbox(info: tarfile.TarInfo) -> tarfile.TarInfo:
            info.uid = 1000
            info.gid = 1000
            info.uname = "sandboxuser"
            info.gname = "sandboxuser"
            return info

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for item in workspace.iterdir():
                tar.add(item, arcname=item.name, filter=_own_by_sandbox)
        buf.seek(0)
        return buf.read()

    @staticmethod
    def _extract_archive_subdir(container: Any, container_path: str, dest: Path) -> None:
        """Copy a directory back out of a container into dest (used in archive mode)."""
        stream, _ = container.get_archive(container_path)
        buf = io.BytesIO(b"".join(stream))
        with tarfile.open(fileobj=buf, mode="r") as tar:
            tar.extractall(path=dest)

    def _run_container(
        self,
        workspace: Path,
        shell_script: str,
        network_mode: str = "none",
        environment: Optional[Dict[str, str]] = None,
        sync_back_subpath: Optional[str] = None,
    ) -> tuple[int, str, str, bool, Optional[str]]:
        """Execute a bash script inside a resource-capped disposable container."""
        container = None
        nano_cpus = int(self.cpu_limit * 1_000_000_000)
        env = {"PYTHONPATH": "/workspace"}
        if environment:
            env.update(environment)

        try:
            run_kwargs: dict = {
                "image": self.image_name,
                "command": ["/bin/bash", "-c", shell_script],
                "working_dir": "/workspace",
                "environment": env,
                "mem_limit": self.memory_limit,
                "nano_cpus": nano_cpus,
                "network_mode": network_mode,
                "detach": True,
            }
            if self.user:
                run_kwargs["user"] = self.user

            if self.use_archive:
                # Tar-stream mode avoids host bind-mount path issues when worker runs inside Docker
                container = self.client.containers.create(**run_kwargs)
                container.put_archive("/workspace", self._build_workspace_tar(workspace))
                container.start()
            else:
                run_kwargs["volumes"] = {
                    str(workspace.resolve()): {
                        "bind": "/workspace",
                        "mode": "rw",
                    }
                }
                container = self.client.containers.run(**run_kwargs)

            try:
                wait_res = container.wait(timeout=self.timeout_seconds)
                exit_code = wait_res.get("StatusCode", -1)
                timed_out = False
            except Exception:
                timed_out = True
                exit_code = -1
                try:
                    container.kill()
                except (NotFound, APIError):
                    pass

            if self.use_archive and sync_back_subpath and exit_code == 0 and not timed_out:
                self._extract_archive_subdir(container, f"/workspace/{sync_back_subpath}", workspace)

            stdout = container.logs(stdout=True, stderr=False).decode("utf-8", errors="replace")
            stderr = container.logs(stdout=False, stderr=True).decode("utf-8", errors="replace")
            return exit_code, stdout, stderr, timed_out, None

        except DockerException as e:
            return -1, "", "", False, f"Docker execution error: {e}"
        finally:
            if container is not None:
                try:
                    container.remove(force=True)
                except (NotFound, APIError):
                    pass

    @staticmethod
    def _ensure_sandbox_writable(workspace: Path) -> None:
        """Make disposable workspace readable/writable by non-root container UIDs on Linux."""
        if os.name == "nt":
            return
        os.chmod(workspace.parent, 0o755)
        for root, dirs, files in os.walk(workspace):
            os.chmod(root, 0o777)
            for d in dirs:
                dp = os.path.join(root, d)
                if not os.path.islink(dp):
                    os.chmod(dp, 0o777)
            for f in files:
                fp = os.path.join(root, f)
                if not os.path.islink(fp):
                    os.chmod(fp, os.stat(fp).st_mode | 0o666)

    @staticmethod
    def _write_patch_file(workspace: Path, patch: str) -> None:
        """Write patch with UNIX LF line endings to avoid Windows CRLF translation."""
        patch_content = patch.replace("\r\n", "\n")
        if not patch_content.endswith("\n"):
            patch_content += "\n"
        (workspace / "proposed_fix.patch").write_bytes(patch_content.encode("utf-8"))

    @staticmethod
    def _apply_patch_cmd() -> str:
        """Shell snippet that applies proposed_fix.patch with CRLF fallback."""
        return (
            "(git -c safe.directory='*' apply --recount --whitespace=fix proposed_fix.patch "
            "|| (sed -i 's/$/\\r/' proposed_fix.patch && "
            "git -c safe.directory='*' apply --recount proposed_fix.patch))"
        )

    def run_tests(
        self,
        repo_path: str | Path,
        patch: Optional[str] = None,
        command: Optional[List[str]] = None,
        install_deps: bool = False,
    ) -> SandboxResult:
        """
        Run tests for a local directory inside an isolated container.

        Args:
            repo_path: Local path to the repository or directory containing tests.
            patch: Optional unified diff patch string to apply before running tests.
            command: Command to execute (defaults to ["python", "-m", "pytest", "-v"]).
            install_deps: If True and requirements.txt exists, install dependencies in a
                pre-step before running tests with network disabled.

        Returns:
            SandboxResult with exit code, outputs, and status.
        """
        repo_path = Path(repo_path).resolve()
        if not repo_path.exists():
            return SandboxResult(
                exit_code=-1,
                error_message=f"Repository path does not exist: {repo_path}",
            )

        if command is None:
            command = ["python", "-m", "pytest", "-v"]

        start_time = time.time()

        with tempfile.TemporaryDirectory(
            prefix="ci_medic_sandbox_", ignore_cleanup_errors=True
        ) as temp_dir:
            temp_workspace = Path(temp_dir) / "workspace"
            shutil.copytree(repo_path, temp_workspace, dirs_exist_ok=True)

            patch_applied = bool(patch and patch.strip())
            if patch_applied and patch is not None:
                self._write_patch_file(temp_workspace, patch)

            if not self.use_archive:
                self._ensure_sandbox_writable(temp_workspace)

            test_cmd_str = shlex.join(command)

            # When installing deps, apply patch offline first, install deps with network,
            # then run tests completely offline (--network none).
            if install_deps and (temp_workspace / "requirements.txt").exists():
                if patch_applied:
                    exit_code, stdout, stderr, timed_out, err = self._run_container(
                        temp_workspace, self._apply_patch_cmd(), network_mode="none"
                    )
                    if err or timed_out or exit_code != 0:
                        return SandboxResult(
                            exit_code=exit_code,
                            stdout=stdout,
                            stderr=stderr,
                            duration_seconds=round(time.time() - start_time, 2),
                            timed_out=timed_out,
                            patch_applied=patch_applied,
                            error_message=err,
                        )

                install_cmd = (
                    "python -m pip install --no-cache-dir -q "
                    "-r requirements.txt --target /workspace/.ci_medic_deps"
                )
                exit_code, stdout, stderr, timed_out, err = self._run_container(
                    temp_workspace,
                    install_cmd,
                    network_mode="bridge",
                    sync_back_subpath=".ci_medic_deps",
                )
                if err or timed_out or exit_code != 0:
                    return SandboxResult(
                        exit_code=exit_code,
                        stdout=stdout,
                        stderr=stderr,
                        duration_seconds=round(time.time() - start_time, 2),
                        timed_out=timed_out,
                        patch_applied=patch_applied,
                        error_message=err,
                    )

                env = {"PYTHONPATH": "/workspace:/workspace/.ci_medic_deps"}
                exit_code, stdout, stderr, timed_out, err = self._run_container(
                    temp_workspace, test_cmd_str, network_mode="none", environment=env
                )
            else:
                if patch_applied:
                    shell_script = f"{self._apply_patch_cmd()} && {test_cmd_str}"
                else:
                    shell_script = test_cmd_str

                exit_code, stdout, stderr, timed_out, err = self._run_container(
                    temp_workspace, shell_script, network_mode="none"
                )

            return SandboxResult(
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                duration_seconds=round(time.time() - start_time, 2),
                timed_out=timed_out,
                patch_applied=patch_applied,
                error_message=err,
            )

    def run_from_repo(
        self,
        repo_source: str,
        ref: str = "HEAD",
        patch: Optional[str] = None,
        command: Optional[List[str]] = None,
        install_deps: bool = False,
    ) -> SandboxResult:
        """
        Clone a git repository (URL or local path), checkout a commit SHA/branch, and run tests.

        Args:
            repo_source: Git repository URL or local git repository path.
            ref: Branch name, tag, or commit SHA to checkout (defaults to "HEAD").
            patch: Optional unified diff patch string to apply before running tests.
            command: Command to execute (defaults to ["python", "-m", "pytest", "-v"]).
            install_deps: If True, install requirements.txt before running tests.
        """
        with tempfile.TemporaryDirectory(
            prefix="ci_medic_clone_", ignore_cleanup_errors=True
        ) as temp_dir:
            clone_dir = Path(temp_dir) / "repo"
            try:
                subprocess.run(
                    ["git", "clone", repo_source, str(clone_dir)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                if ref and ref != "HEAD":
                    subprocess.run(
                        ["git", "checkout", ref],
                        cwd=clone_dir,
                        check=True,
                        capture_output=True,
                        text=True,
                    )
            except subprocess.CalledProcessError as e:
                return SandboxResult(
                    exit_code=-1,
                    stderr=e.stderr or "",
                    error_message=f"Git clone/checkout failed for {repo_source}@{ref}: {e.stderr or e}",
                )

            return self.run_tests(
                repo_path=clone_dir,
                patch=patch,
                command=command,
                install_deps=install_deps,
            )


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run tests inside an isolated ci-medic Docker sandbox."
    )
    parser.add_argument(
        "repo",
        nargs="?",
        default="demo-repos/ci-medic-demo/working",
        help="Local directory, local git repo, or git clone URL.",
    )
    parser.add_argument(
        "sha",
        nargs="?",
        default=None,
        help="Optional git commit SHA or branch name (triggers git clone + checkout).",
    )
    parser.add_argument(
        "--patch",
        type=Path,
        default=None,
        help="Path to a unified diff patch file to apply before running tests.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=settings.SANDBOX_TIMEOUT_SECONDS,
        help="Container timeout in seconds.",
    )
    parser.add_argument(
        "--install-deps",
        action="store_true",
        help="Install requirements.txt before locking down network access.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print result as JSON.",
    )
    return parser


def main() -> int:
    args = _build_arg_parser().parse_args()

    patch_text: Optional[str] = None
    if args.patch is not None:
        patch_text = args.patch.read_text(encoding="utf-8")

    runner = DockerSandboxRunner(timeout_seconds=args.timeout)

    is_git_url = args.repo.startswith(("http://", "https://", "git@", "file://"))
    if args.sha is not None or is_git_url:
        res = runner.run_from_repo(
            repo_source=args.repo,
            ref=args.sha or "HEAD",
            patch=patch_text,
            install_deps=args.install_deps,
        )
    else:
        res = runner.run_tests(
            repo_path=args.repo,
            patch=patch_text,
            install_deps=args.install_deps,
        )

    if args.as_json:
        print(res.model_dump_json(indent=2))
    else:
        target_label = f"{args.repo}@{args.sha}" if args.sha else args.repo
        print(f"--- Running sandbox against: {target_label} ---")
        print(f"Passed: {res.passed}")
        print(f"Exit Code: {res.exit_code}")
        print(f"Timed Out: {res.timed_out}")
        print(f"Patch Applied: {res.patch_applied}")
        print(f"Duration: {res.duration_seconds}s")
        if res.stdout:
            print(f"STDOUT:\n{res.stdout}")
        if res.stderr:
            print(f"STDERR:\n{res.stderr}")
        if res.error_message:
            print(f"ERROR: {res.error_message}")

    return 0 if res.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
