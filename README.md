# ci-medic

Autonomous CI failure triage, sandbox reproduction, automated fix, and verified PR bot.

## Overview
Unlike standard AI code reviewers that comment passively on pull requests, `ci-medic` is a closed-loop engineering system:
1. **Detects & Triages:** Ingests failed GitHub Actions workflows, isolates real root-cause errors from noisy logs.
2. **Reproduces:** Clones and runs the failing test suite inside an isolated, resource-constrained Docker container (`ci-medic-sandbox:local`).
3. **Fixes:** Forms a hypothesis and writes targeted code patches.
4. **Verifies in Sandbox:** Applies the patch (`git apply`) and re-runs pytest in the container. If tests fail, error output feeds back to the fixer (up to 3 retries).
5. **Opens PR:** Only when the build is proven green does it commit and open a pull request with the diagnostic logs and proof.

## Project Structure
```
ci-medic/
├── app/
│   ├── api/            # FastAPI webhook receiver (HMAC verification)
│   ├── worker/         # RQ worker & job handlers
│   ├── agents/         # Triage, Investigator, Fixer
│   ├── tools/          # read_file, run_in_sandbox, apply_patch, open_pr
│   ├── sandbox/        # Docker SDK container runner & isolation
│   └── core/           # Settings, Redis client, GitHub client
├── sandbox-images/     # Dockerfiles for sandbox test images
├── demo-repos/         # Demo project with 3 failing branches (import, off-by-one, missing-dep)
├── evals/              # Benchmark evaluation testbed
├── tests/              # Unit & integration tests
├── docker-compose.yml  # Local services (Redis, API, Worker)
└── pyproject.toml      # Python dependencies & configuration
```

## Setup & Prerequisites
- Python 3.12
- Docker Desktop (with `ci-medic-sandbox:local` image)
- Redis (`docker compose up -d redis`)
- LLM API key (Groq, Google Gemini, OpenRouter, or Anthropic)

## Security Notes: Running the Sandbox from Inside Docker
In `docker-compose.yml`, the `worker` service mounts the host Docker socket (`/var/run/docker.sock`) so it can spawn sibling `ci-medic-sandbox:local` containers (Docker-out-of-Docker) and streams workspaces via Docker's archive API (`SANDBOX_USE_ARCHIVE=true`).

**Tradeoff:** Access to `/var/run/docker.sock` gives the worker container root-equivalent control over the host Docker daemon. While the *untrusted code* inside each sandbox container runs with `--network none`, non-root `sandboxuser`, CPU/memory caps, and no mounted secrets, a compromised worker process could abuse the socket. In production, isolate the Docker daemon using rootless Docker, a socket proxy (limiting allowed Docker API endpoints), or dedicated microVMs (e.g., Firecracker/Fly Machines).
