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
├── tests/              # Automated unit & Docker integration test suite
├── Dockerfile          # Multi-stage runtime image shared by api & worker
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

## Roadmap

- [x] **Phase 0:** Repo scaffolding, settings, and 3 reproducible broken demo cases
- [x] **Phase 1:** Isolated Docker Sandbox Runner (CPU/RAM caps, timeout kill, `git apply`, commit SHA checkout)
- [x] **Phase 2:** Single-agent tool-calling loop, step/token budgets, and Pydantic structured outputs
- [x] **Phase 3:** FastAPI HMAC webhook server, Redis atomic dedupe/cooldown/status, RQ worker & Compose stack
- [x] **Phase 4:** Multi-agent split (`Triage` → `Investigator` → `Fixer ↔ Verifier`), cost-aware routing & `open_pr`
- [x] **Phase 5:** Self-CI (GitHub Actions with `ruff`, `mypy`, `pytest`), GHCR publishing, structured logging, `/health` & deployment blueprint
- [ ] **Phase 6:** Evaluation harness & benchmark scorecard across 15–20 diverse failure scenarios
