"""Safe workspace file inspection tools for AI agents."""
import re
from pathlib import Path
from typing import Optional

IGNORED_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".venv",
    "venv",
    "myenv",
    ".ci_medic_deps",
}

MAX_LIST_FILES = 200
MAX_READ_LINES = 200


def resolve_safe_path(workspace_root: Path, relative_path: str) -> Path:
    """Resolve a relative path and verify it stays strictly inside workspace_root."""
    root = workspace_root.resolve()
    candidate = (root / relative_path).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError(f"Access denied: '{relative_path}' escapes workspace root.")
    return candidate


def list_files(workspace_root: Path, directory: str = ".") -> str:
    """List repository files inside workspace_root, skipping build/cache/venv directories."""
    target_dir = resolve_safe_path(workspace_root, directory)
    if not target_dir.exists():
        raise FileNotFoundError(f"Directory does not exist: {directory}")
    if not target_dir.is_dir():
        raise NotADirectoryError(f"Path is not a directory: {directory}")

    root = workspace_root.resolve()
    files: list[str] = []

    for path in sorted(target_dir.rglob("*")):
        if any(part in IGNORED_DIRS for part in path.relative_to(root).parts):
            continue
        if path.is_file():
            files.append(path.relative_to(root).as_posix())
            if len(files) >= MAX_LIST_FILES:
                files.append(f"... (truncated at {MAX_LIST_FILES} files)")
                break

    if not files:
        return "(no files found)"
    return "\n".join(files)


def read_file(
    workspace_root: Path,
    file_path: str,
    start_line: int = 1,
    end_line: Optional[int] = None,
) -> str:
    """Read a file with 1-based line numbers so the agent can write accurate patches."""
    if start_line < 1:
        raise ValueError("start_line must be >= 1")
    if end_line is not None and end_line < start_line:
        raise ValueError("end_line must be >= start_line")

    target = resolve_safe_path(workspace_root, file_path)
    if not target.exists():
        raise FileNotFoundError(f"File not found: {file_path}")
    if not target.is_file():
        raise IsADirectoryError(f"Path is a directory, not a file: {file_path}")

    content = target.read_text(encoding="utf-8", errors="replace")
    lines = content.splitlines()
    total_lines = len(lines)

    if total_lines == 0:
        return f"{file_path} (empty file)"

    effective_end = end_line if end_line is not None else min(total_lines, start_line + MAX_READ_LINES - 1)
    effective_end = min(effective_end, total_lines)

    numbered = [
        f"{idx}: {lines[idx - 1]}"
        for idx in range(start_line, effective_end + 1)
    ]
    header = f"--- {file_path} (lines {start_line}-{effective_end} of {total_lines}) ---"
    return header + "\n" + "\n".join(numbered)


MAX_SEARCH_MATCHES = 50
MAX_SEARCH_FILE_BYTES = 512_000


def search_code(
    workspace_root: Path,
    query: str,
    directory: str = ".",
    max_matches: int = MAX_SEARCH_MATCHES,
) -> str:
    """Search repository text files for a regex or literal string inside workspace_root."""
    if not query or not query.strip():
        raise ValueError("Search query must be non-empty.")

    target_dir = resolve_safe_path(workspace_root, directory)
    if not target_dir.exists():
        raise FileNotFoundError(f"Directory does not exist: {directory}")
    if not target_dir.is_dir():
        raise NotADirectoryError(f"Path is not a directory: {directory}")

    query_lower = query.lower()
    try:
        pattern = re.compile(query, re.IGNORECASE)
    except re.error:
        pattern = re.compile(re.escape(query), re.IGNORECASE)

    root = workspace_root.resolve()
    matches: list[str] = []

    for path in sorted(target_dir.rglob("*")):
        if any(part in IGNORED_DIRS for part in path.relative_to(root).parts):
            continue
        if not path.is_file():
            continue
        try:
            if path.stat().st_size > MAX_SEARCH_FILE_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        rel = path.relative_to(root).as_posix()
        for line_no, line in enumerate(text.splitlines(), start=1):
            if query_lower in line.lower() or pattern.search(line):
                matches.append(f"{rel}:{line_no}: {line.strip()[:200]}")
                if len(matches) >= max_matches:
                    matches.append(f"... (truncated at {max_matches} matches)")
                    return "\n".join(matches)

    if not matches:
        return f"No matches found for '{query}'."
    return "\n".join(matches)
