"""Data models for sandbox execution results."""
from pydantic import BaseModel, Field


class SandboxResult(BaseModel):
    """Structured result returned from executing a command inside the Docker sandbox."""

    exit_code: int = Field(description="Process exit code. 0 indicates tests passed.")
    stdout: str = Field(default="", description="Standard output from the test runner.")
    stderr: str = Field(default="", description="Standard error / traceback.")
    duration_seconds: float = Field(default=0.0, description="Total execution time in seconds.")
    timed_out: bool = Field(default=False, description="Whether the container was killed due to a timeout.")
    patch_applied: bool = Field(default=False, description="Whether a patch was applied prior to test execution.")
    error_message: str | None = Field(default=None, description="Internal error message if runner failed to start.")

    @property
    def passed(self) -> bool:
        """Helper property to quickly check if the run succeeded."""
        return self.exit_code == 0 and not self.timed_out
