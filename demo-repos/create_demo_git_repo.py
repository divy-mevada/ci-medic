"""Script to initialize a local git repository representing `ci-medic-demo` with the 3 broken branches."""
import os
import shutil
import subprocess
from pathlib import Path

DEMO_ROOT = Path(__file__).parent.resolve()
DEMO_SOURCES = DEMO_ROOT / "ci-medic-demo"
TARGET_REPO = DEMO_ROOT / "demo-git-repo"

BRANCHES = [
    ("main", DEMO_SOURCES / "working"),
    ("broken-import", DEMO_SOURCES / "broken-import"),
    ("broken-off-by-one", DEMO_SOURCES / "broken-off-by-one"),
    ("broken-missing-dep", DEMO_SOURCES / "broken-missing-dep"),
]


def run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["git"] + args, cwd=cwd, check=True, capture_output=True, text=True)


def main():
    if TARGET_REPO.exists():
        print(f"Cleaning existing target repo at {TARGET_REPO}")
        shutil.rmtree(TARGET_REPO)

    TARGET_REPO.mkdir(parents=True)
    print(f"Initializing demo git repo at: {TARGET_REPO}")
    run_git(["init", "-b", "main"], cwd=TARGET_REPO)
    run_git(["config", "user.name", "CI Medic Bot"], cwd=TARGET_REPO)
    run_git(["config", "user.email", "bot@ci-medic.local"], cwd=TARGET_REPO)

    # Initial main commit
    shutil.copytree(DEMO_SOURCES / "working", TARGET_REPO, dirs_exist_ok=True)
    run_git(["add", "."], cwd=TARGET_REPO)
    run_git(["commit", "-m", "Initial commit: working test baseline"], cwd=TARGET_REPO)
    print("✓ Created 'main' branch with passing tests")

    # Create the broken branches
    for branch_name, source_dir in BRANCHES[1:]:
        run_git(["checkout", "main"], cwd=TARGET_REPO)
        run_git(["checkout", "-b", branch_name], cwd=TARGET_REPO)

        # Clear working files except .git
        for item in TARGET_REPO.iterdir():
            if item.name == ".git":
                continue
            if item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()

        # Copy broken files
        shutil.copytree(source_dir, TARGET_REPO, dirs_exist_ok=True)
        run_git(["add", "."], cwd=TARGET_REPO)
        run_git(["commit", "-m", f"Simulate failure: {branch_name}"], cwd=TARGET_REPO)
        print(f"✓ Created branch '{branch_name}'")

    run_git(["checkout", "main"], cwd=TARGET_REPO)
    print("\nAll branches created successfully in demo-repos/demo-git-repo!")


if __name__ == "__main__":
    main()
