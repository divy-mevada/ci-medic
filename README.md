# CI-Medic

> **Autonomous CI failure triage, Docker sandbox reproduction, multi-agent repair, and verified PR creation.**

Most AI code tools only guess fixes and leave review comments. **CI-Medic proves its fixes work before opening a Pull Request**—reproducing failing builds inside throwaway, network-isolated Docker containers, iterating on patches when tests still fail, and opening a PR only after the test suite turns green.

---

## Architecture

```text
GitHub Actions Failure
        │  POST /webhook (X-Hub-Signature-256 HMAC verified)
        ▼
┌───────────────────┐     SET NX EX dedupe & cooldown     ┌─────────────────┐
│   FastAPI Server  │ ──────────────────────────────────► │      Redis      │
│    (app/api/)     │     Enqueue job + status="queued"   │  + RQ Job Queue │
└───────────────────┘                                     └────────┬────────┘
                                                                   │
                                                                   ▼
┌───────────────────────────────────────────────────────────────────────────┐
│  RQ WORKER & MULTI-AGENT PIPELINE (app/worker/ + app/agents/)             │
│                                                                           │
│  1. Triage Agent (fast/cheap model)                                       │
│     └─ Unpacks GitHub Actions zip logs & isolates the real traceback      │
│                                                                           │
│  2. Investigator Agent (read-only tools: list_files, read_file)           │
│     └─ Inspects codebase & outputs structured RootCauseHypothesis         │
│                                                                           │
│  3. Fixer Agent ◄──────────────────────────┐                              │
│     └─ Generates minimal patch             │ Retry loop (max 3 attempts)  │
│                                            │ with exact test error trace  │
│  4. Deterministic Verifier (Docker SDK) ───┘                              │
│     └─ Runs pytest in ci-medic-sandbox (--network none, non-root, capped) │
│                                                                           │
│  5. open_pr Tool (only when verified green)                               │
│     └─ Commits to ci-medic/fix-<sha> branch & opens PR with test proof    │
└───────────────────────────────────────────────────────────────────────────┘
```

---

## Key Engineering Highlights

* **Closed-Loop Verification:** A deterministic Docker Verifier (not an LLM) executes `pytest` against the patched repo before any PR is opened. Failed runs feed exact `exit_code`, `stdout`, and `stderr` back to the Fixer (up to 3 attempts).
* **Hermetic Docker Sandbox:** Runs untrusted code in ephemeral `ci-medic-sandbox:local` containers with `512m` memory cap, `1.0` CPU cap, `60s` timeout kill switch, non-root `sandboxuser`, and `--network none` during test execution (with an optional pre-install step when `requirements.txt` changes).
* **Provider-Agnostic + Cost-Aware Routing:** Supports **Groq**, **Google Gemini**, **OpenRouter**, **Ollama**, and **Anthropic** behind one adapter, with role-based model routing (`LLM_TRIAGE_MODEL` vs `LLM_INVESTIGATOR_MODEL` / `LLM_FIXER_MODEL`) and automatic `429` rate-limit backoff.
* **Production Webhook & Queue Guardrails:** Constant-time HMAC-SHA256 verification, atomic Redis `SET NX EX` deduplication per `repo:sha`, per-repo cooldowns, `ci-medic/fix-` branch loop prevention, and live status tracking (`queued`, `running`, `fixed`, `failed`).
* **Docker-out-of-Docker Archive Transport:** When the worker runs inside Docker, workspaces stream over the Docker socket via `put_archive` (`SANDBOX_USE_ARCHIVE=true`), avoiding host bind-mount path mismatches.

---

## Quick Start (Local Development)

### 1. Prerequisites
* Python 3.11+ (tested on 3.12 / 3.13)
* Docker Desktop running
* Free LLM API key ([Groq](https://console.groq.com/keys), [Google AI Studio](https://aistudio.google.com/apikey), or [OpenRouter](https://openrouter.ai/keys)) or Anthropic API key

### 2. Build the Sandbox Image & Install Dependencies

```bash
# Build the isolated Python test sandbox image
docker build -t ci-medic-sandbox:local sandbox-images/python-test

# Create & activate a virtual environment, then install dependencies
python -m venv .venv
# Windows CMD: .venv\Scripts\activate.bat | PowerShell: .\.venv\Scripts\Activate.ps1 | Linux/macOS: source .venv/bin/activate
pip install --upgrade pip setuptools wheel
pip install --no-build-isolation -e ".[dev]"
```

### 3. Configure `.env`

```bash
cp .env.example .env   # On Windows CMD: copy .env.example .env
```

Edit `.env` with your LLM provider and key (for example, free Groq):

```env
LLM_PROVIDER=groq
LLM_API_KEY=your_api_key_here
LLM_MODEL=openai/gpt-oss-120b
LLM_TRIAGE_MODEL=openai/gpt-oss-20b
```

Check which models are enabled on your API key:

```bash
python -m app.agents.llm_client
```

---

## Usage Examples

### Run the Docker Sandbox Runner Directly (No AI)

```bash
# Run tests on a local folder
python -m app.sandbox.runner demo-repos/ci-medic-demo/working
python -m app.sandbox.runner demo-repos/ci-medic-demo/broken-import

# Or initialize the multi-branch demo git repo and test by branch/commit SHA
python demo-repos/create_demo_git_repo.py
python -m app.sandbox.runner demo-repos/demo-git-repo broken-import
python -m app.sandbox.runner demo-repos/demo-git-repo broken-missing-dep --install-deps
```

### Run the AI Debugging Agents from CLI

```bash
# Multi-agent pipeline: Triage -> Investigator -> Fixer <-> Verifier
python -m app.agents.orchestrator demo-repos/ci-medic-demo/broken-import
python -m app.agents.orchestrator demo-repos/ci-medic-demo/broken-off-by-one
python -m app.agents.orchestrator demo-repos/ci-medic-demo/broken-missing-dep --install-deps

# Or Phase 2 single-agent tool-calling loop
python -m app.agents.single_agent demo-repos/ci-medic-demo/broken-import
```

### Use CI-Medic on Any GitHub Repo (Reusable GitHub Action)

Anyone can drop CI-Medic into their own repository—zero server hosting needed. Add `.github/workflows/ci-medic.yml` to any repo (replace `"CI"` with the name of your main test workflow), add `GROQ_API_KEY` (or `GEMINI_API_KEY`) to **Settings → Secrets and variables → Actions**, and enable **Settings → Actions → General → Allow GitHub Actions to create and approve pull requests**:

```yaml
name: CI-Medic Auto-Fix

on:
  workflow_run:
    workflows: ["CI"]
    types: [completed]

permissions:
  contents: write
  pull-requests: write
  actions: read

jobs:
  auto-fix:
    if: ${{ github.event.workflow_run.conclusion == 'failure' && !startsWith(github.event.workflow_run.head_branch, 'ci-medic/fix-') }}
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          ref: ${{ github.event.workflow_run.head_sha }}

      - uses: divy-mevada/ci-medic@main
        with:
          llm-provider: groq
          llm-api-key: ${{ secrets.GROQ_API_KEY }}
          llm-model: openai/gpt-oss-120b
          llm-triage-model: openai/gpt-oss-20b
          verify-command: "python -m pytest -v"
```

When a push or PR fails CI, CI-Medic will diagnose the logs, verify a fix on the runner, open a fix PR (`ci-medic/fix-<sha>`), and post the diagnosis + diff directly onto the failing PR.

### Run Locally on Any Repo via CLI

```bash
# Fix a local repo and apply the verified patch directly to your working tree
python -m app.cli fix /path/to/your-repo --apply-locally

# Fix a lint or custom check failure instead of default pytest
python -m app.cli fix /path/to/your-repo --verify-cmd "ruff check . && python -m pytest"
```

### Run the Full Docker Stack (`redis` + `api` + `worker`)

```bash
docker compose up -d --build
docker compose ps
curl http://localhost:8000/health
```

**API Endpoints:**
* `GET /health` — Verifies API and Redis connectivity.
* `POST /webhook` — Receives GitHub `workflow_run` webhooks (`X-Hub-Signature-256` verified).
* `GET /status/{owner}/{repo}/{sha}` — Inspects live job status (`queued`, `running`, `fixed`, `failed`) and diagnosis details.

### Run the Test Suite

```bash
python -m pytest -v
```

---

## Project Structure

```text
ci-medic/
├── app/
│   ├── api/            # FastAPI server, routes (/webhook, /status, /health), HMAC security
│   ├── worker/         # Cross-platform RQ worker launcher & background job handler
│   ├── agents/         # LLM adapter, Triage, Investigator, Fixer, Orchestrator & Single Agent
│   ├── tools/          # Safe file tools, SandboxSession, GitHub get_logs & open_pr
│   ├── sandbox/        # Docker SDK runner (limits, timeout kill, git apply, archive mode)
│   └── core/           # Pydantic Settings, Redis locks/status, GitHub API helpers
├── sandbox-images/     # Dockerfile for the non-root ci-medic-sandbox test image
├── demo-repos/         # Sample broken projects (import, off-by-one, missing-dep)
├── evals/              # 16-case benchmark dataset & automated scoring harness
├── deploy/             # Production Docker Compose & deployment guide
├── tests/              # Automated unit & Docker integration test suite
├── Dockerfile          # Multi-stage runtime image shared by api & worker
├── action.yml          # Reusable composite GitHub Action for public adoption
├── docker-compose.yml  # Local orchestration for Redis, API, and Worker
└── pyproject.toml      # Dependencies & pytest configuration
```

---

## Security Notes

* **Workspace Isolation:** Agents never edit your source directory directly; `SandboxSession` clones into a disposable temp folder and enforces path-traversal checks (`resolve_safe_path`).
* **Untrusted Code Execution:** Test containers run as non-root `sandboxuser` with `--network none`, capped memory/CPU, and hard execution timeouts.
* **Bot Branch Protection:** `open_pr` only commits to `ci-medic/fix-<short_sha>` branches and refuses empty patches or direct pushes to base branches.
* **Docker Socket Tradeoff (`/var/run/docker.sock`):** In `docker-compose.yml`, the `worker` container mounts `/var/run/docker.sock` so it can spawn sibling `ci-medic-sandbox:local` containers. Mounting the Docker socket grants root-equivalent control over the host Docker daemon—suitable for local development, whereas production deployments should isolate the daemon behind rootless Docker, a restricted socket proxy, or microVMs (e.g., Firecracker / Fly Machines).

---

## Evaluation Benchmark (Phase 6)

Measured with `python -m evals.run_evals` (multi-agent mode, Docker-verified):

* **Fix Rate:** **16 / 16 (100.0%)** across 6 failure categories (`import_error`, `logic_bug`, `edge_case`, `type_error`, `syntax_error`, `dependency_error`)
* **Avg Attempts:** **1.00** | **Avg Tokens:** **6,160** | **Avg Est. Cost:** **$0.0014** *(at $0.15/1M in, $0.60/1M out)* | **Avg Wall Time:** **33.0s** *(includes free-tier rate-limit backoff & `pip install` on dependency cases)*

| Case | Category | Fixed | Attempts | Time (s) | Tokens | Est. Cost | Reason |
|---|---|---|---:|---:|---:|---:|---|
| `01_bad_stdlib_import` | `import_error` | PASS | 1 | 15.9 | 5677 | $0.0012 | completed |
| `02_wrong_module_import_path` | `import_error` | PASS | 1 | 29.1 | 6626 | $0.0015 | completed |
| `03_missing_typing_import` | `import_error` | PASS | 1 | 31.5 | 6172 | $0.0013 | completed |
| `04_off_by_one_pagination` | `logic_bug` | PASS | 1 | 40.3 | 6293 | $0.0014 | completed |
| `05_percentage_discount_bug` | `logic_bug` | PASS | 1 | 31.8 | 6036 | $0.0013 | completed |
| `06_port_upper_boundary_bug` | `logic_bug` | PASS | 1 | 31.5 | 5659 | $0.0013 | completed |
| `07_slugify_formatting_bug` | `logic_bug` | PASS | 1 | 38.3 | 6487 | $0.0015 | completed |
| `08_empty_list_zero_division` | `edge_case` | PASS | 1 | 26.6 | 5705 | $0.0012 | completed |
| `09_missing_dict_key_error` | `edge_case` | PASS | 1 | 27.7 | 6003 | $0.0013 | completed |
| `10_none_input_attribute_error` | `edge_case` | PASS | 1 | 33.7 | 6921 | $0.0015 | completed |
| `11_str_int_concat_type_error` | `type_error` | PASS | 1 | 31.9 | 6381 | $0.0014 | completed |
| `12_mutable_default_argument` | `type_error` | PASS | 1 | 36.1 | 7356 | $0.0017 | completed |
| `13_lexicographic_age_sort` | `type_error` | PASS | 1 | 30.9 | 6542 | $0.0015 | completed |
| `14_missing_colon_syntax_error` | `syntax_error` | PASS | 1 | 21.2 | 5627 | $0.0012 | completed |
| `15_missing_return_statement` | `syntax_error` | PASS | 1 | 23.8 | 5501 | $0.0012 | completed |
| `16_missing_pyyaml_dependency` | `dependency_error` | PASS | 1 | 76.9 | 5580 | $0.0012 | completed |

---

## Roadmap

- [x] **Phase 0:** Repo scaffolding, settings, and 3 reproducible broken demo cases
- [x] **Phase 1:** Isolated Docker Sandbox Runner (CPU/RAM caps, timeout kill, `git apply`, commit SHA checkout)
- [x] **Phase 2:** Single-agent tool-calling loop, step/token budgets, and Pydantic structured outputs
- [x] **Phase 3:** FastAPI HMAC webhook server, Redis atomic dedupe/cooldown/status, RQ worker & Compose stack
- [x] **Phase 4:** Multi-agent split (`Triage` → `Investigator` → `Fixer ↔ Verifier`), cost-aware routing & `open_pr`
- [x] **Phase 5:** Self-CI (GitHub Actions with `ruff`, `mypy`, `pytest`), GHCR publishing, structured logging, `/health` & deployment blueprint
- [x] **Phase 6:** Evaluation harness & 16-case benchmark scorecard across 6 failure categories
