# Deploying CI-Medic

Never commit `.env` or API secrets to Git. Always inject `LLM_API_KEY`, `GITHUB_TOKEN`, and `GITHUB_WEBHOOK_SECRET` from your server's environment or platform secret store.

---

## Option 1: Ubuntu VPS with Docker Compose + GHCR

1. **Pre-pull the sandbox image & app image** published by `.github/workflows/ci.yml`:
   ```bash
   export GITHUB_OWNER=<your-github-username>
   docker pull ghcr.io/$GITHUB_OWNER/ci-medic:latest
   docker pull ghcr.io/$GITHUB_OWNER/ci-medic-sandbox:latest
   ```

2. **Set runtime secrets on the VPS** (or in a `0600`-permission `.env` outside Git):
   ```bash
   export LLM_PROVIDER=groq
   export LLM_API_KEY=...
   export LLM_MODEL=openai/gpt-oss-120b
   export LLM_TRIAGE_MODEL=openai/gpt-oss-20b
   export GITHUB_TOKEN=ghp_...
   export GITHUB_WEBHOOK_SECRET=<random-32-byte-hex>
   ```

3. **Start the production stack** behind a TLS reverse proxy (Caddy or Nginx terminating HTTPS on port 443 -> `127.0.0.1:8000`):
   ```bash
   docker compose -f deploy/docker-compose.prod.yml up -d
   curl http://localhost:8000/health
   ```

---

## Option 2: Local End-to-End Webhook Testing (`smee.io` / `ngrok`)

To test real GitHub Actions failures against your local Docker Compose stack:
1. Run `docker compose up -d --build`.
2. Expose `http://localhost:8000/webhook` with `ngrok http 8000` (or `npx smee-client --url https://smee.io/<channel> --target http://localhost:8000/webhook`).
3. On your target test repository (**Settings → Webhooks → Add webhook**):
   - **Payload URL:** `https://<your-domain-or-ngrok>/webhook`
   - **Content type:** `application/json`
   - **Secret:** must match `GITHUB_WEBHOOK_SECRET` in `.env`
   - **Events:** select **Workflow runs** (`workflow_run`)

---

## Option 3: Managed PaaS (Fly.io / Cloud Run) Note

* Deploy the `api` container from `ghcr.io/<owner>/ci-medic:latest` with `/health` configured as the HTTP health check and secrets stored via `fly secrets set`.
* Because `worker` spawns sibling Docker containers (`ci-medic-sandbox`), run the worker on a VM/host with Docker available (or a dedicated Fly Machine / Docker host), connected to managed Redis (e.g., Upstash Redis).
