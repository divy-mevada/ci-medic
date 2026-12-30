"""Anthropic tool schemas and safe execution dispatcher."""
from typing import Any, Dict, List

from app.tools.file_tools import list_files, read_file, search_code
from app.tools.sandbox_tools import SandboxSession

TOOL_SCHEMAS: List[Dict[str, Any]] = [
    {
        "name": "list_files",
        "description": (
            "List files in the repository workspace. Use this first to discover source files, "
            "tests, and dependency manifests like requirements.txt."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "directory": {
                    "type": "string",
                    "description": "Relative directory path inside the repo (defaults to '.').",
                }
            },
            "required": [],
        },
    },
    {
        "name": "read_file",
        "description": (
            "Read a file from the repository with 1-based line numbers. "
            "Always read a file before writing a patch for it."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Relative path to the file (e.g. 'src/calculator.py').",
                },
                "start_line": {
                    "type": "integer",
                    "description": "1-based start line number (default 1).",
                },
                "end_line": {
                    "type": "integer",
                    "description": "Optional inclusive end line number.",
                },
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "search_code",
        "description": (
            "Search repository source, test, and CI/CD config files (.github/workflows, Dockerfile, etc.) "
            "for a symbol name, error string, or regex pattern."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Text or regex pattern to search for.",
                },
                "directory": {
                    "type": "string",
                    "description": "Optional subdirectory to restrict the search (defaults to '.').",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "run_in_sandbox",
        "description": (
            "Run the project's test suite (pytest) inside an isolated Docker sandbox. "
            "Set install_deps=true if requirements.txt was updated or dependencies need installation."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "install_deps": {
                    "type": "boolean",
                    "description": "Install requirements.txt before running tests offline (default false).",
                }
            },
            "required": [],
        },
    },
    {
        "name": "apply_patch",
        "description": (
            "Apply a unified diff patch (git diff format with --- a/... and +++ b/... headers) "
            "to the working copy. Each call resets to the clean baseline before applying, "
            "so always provide the complete fix diff."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "patch": {
                    "type": "string",
                    "description": "Unified diff patch text.",
                }
            },
            "required": ["patch"],
        },
    },
]


class ToolExecutor:
    """Dispatches LLM tool calls to concrete functions with defensive error handling."""

    def __init__(self, session: SandboxSession):
        self.session = session

    @property
    def schemas(self) -> List[Dict[str, Any]]:
        return TOOL_SCHEMAS

    def execute(self, tool_name: str, tool_input: Dict[str, Any]) -> tuple[str, bool]:
        """
        Execute a named tool with JSON-deserialized arguments.

        Returns:
            (result_text, is_error): Errors are returned as readable strings so the LLM
            can inspect what went wrong and self-correct instead of crashing the loop.
        """
        if not isinstance(tool_input, dict):
            return f"Tool error: expected object arguments, got {type(tool_input).__name__}", True

        try:
            if tool_name == "list_files":
                directory = str(tool_input.get("directory", "."))
                return list_files(self.session.work_dir, directory=directory), False

            if tool_name == "read_file":
                if "file_path" not in tool_input:
                    return "Tool error: missing required parameter 'file_path'.", True
                file_path = str(tool_input["file_path"])
                start_line = int(tool_input.get("start_line", 1))
                raw_end = tool_input.get("end_line")
                end_line = int(raw_end) if raw_end is not None else None
                return (
                    read_file(
                        self.session.work_dir,
                        file_path=file_path,
                        start_line=start_line,
                        end_line=end_line,
                    ),
                    False,
                )

            if tool_name == "search_code":
                if "query" not in tool_input:
                    return "Tool error: missing required parameter 'query'.", True
                query = str(tool_input["query"])
                directory = str(tool_input.get("directory", "."))
                return search_code(self.session.work_dir, query=query, directory=directory), False

            if tool_name == "run_in_sandbox":
                install_deps = bool(tool_input.get("install_deps", False))
                return self.session.run_in_sandbox(install_deps=install_deps), False

            if tool_name == "apply_patch":
                if "patch" not in tool_input:
                    return "Tool error: missing required parameter 'patch'.", True
                patch_str = str(tool_input["patch"])
                output = self.session.apply_patch(patch_str)
                is_err = output.startswith("Patch failed to apply:")
                return output, is_err

            return f"Tool error: unknown tool '{tool_name}'.", True

        except (ValueError, TypeError, FileNotFoundError, IsADirectoryError, NotADirectoryError) as e:
            return f"Tool error ({type(e).__name__}): {e}", True
        except Exception as e:
            return f"Unexpected tool error ({type(e).__name__}): {e}", True
