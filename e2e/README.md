# Teamloom Playwright E2E Suite

Isolated end-to-end tests running against a dedicated Docker Compose stack (`docker-compose.e2e.yml`) with its own PostgreSQL database, Redis, and Mailpit SMTP sink.

## One-Command Run (Windows)

```powershell
powershell -ExecutionPolicy Bypass -File scripts/run_e2e.ps1
```

This command:
1. Installs Playwright & Chromium if missing.
2. Rebuilds (using Docker layer cache) and starts the isolated `teamloom-e2e` Docker stack (Postgres on internal network, Mailpit on `18025`, API on `18000`, Frontend on `15173`). Pass `-NoBuild` to skip rebuilding when no app/frontend files changed.
3. Runs all Playwright flows (`e2e/tests/teamloom.spec.js`).
4. Tears down the stack and removes E2E volumes (`down -v`) on completion or failure.

Screenshots and traces are saved automatically on failure under `e2e/test-results/`.
