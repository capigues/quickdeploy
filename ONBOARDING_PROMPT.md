# ONBOARDING_PROMPT.md — Copy-Paste Prompts for AI Agents

Hand one of these prompts to any AI coding agent working inside a project repository to prepare it for `quickdeploy` (and optionally deploy it live).

---

## Option 1: Prepare Repo Only (Review Before Live Deploy)

Use this when you want an agent to make the codebase deploy-ready, scaffold `ship.json`, verify `quickdeploy doctor`, and stop before deploying live.

```text
Prepare the project at <PROJECT_DIR> to be onboarded onto quickdeploy (located at <QUICKDEPLOY_DIR>).

1. Read <QUICKDEPLOY_DIR>/AGENT_RUNBOOK.md first and follow all of its invariants.
2. Audit <PROJECT_DIR> for deployment readiness and fix any gaps without breaking existing functionality or tests:
   - Server binding: ensure every web/API service binds to `0.0.0.0` and listens on the `PORT` environment variable.
   - Health check: ensure every public web/API service has an HTTP 200 route (prefer `/health`, or document `/` if static).
   - Buildability: ensure each service has either a clean production `Dockerfile` + `.dockerignore`, or a standard language manifest (`package.json`, `requirements.txt`, `pyproject.toml`, `go.mod`, etc.) with a clear start command.
   - Database & migrations (if the app uses a DB): ensure it connects via `DATABASE_URL`, runs schema migrations cleanly on startup/deploy (e.g., `prisma migrate deploy`, `alembic upgrade head`, or equivalent), and does not rely on local ephemeral SQLite files for persistent production data.
   - Object storage (if the app handles file/media uploads or streaming): use S3-compatible env vars (`R2_ENDPOINT`, `R2_BUCKET`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_PUBLIC_URL`) instead of writing uploads to the container filesystem.
   - Secrets safety: verify no real secrets are hardcoded or committed and `.env.prod` is in `.gitignore`.
3. Scaffold quickdeploy config into <PROJECT_DIR>:
   `python3 <QUICKDEPLOY_DIR>/bin/quickdeploy init <monolith|microservices> --dir <PROJECT_DIR> --name <APP_NAME> --domain <BASE_DOMAIN>`
4. Customize `<PROJECT_DIR>/ship.json` and `<PROJECT_DIR>/.env.prod.example`:
   - Set the real GitHub `owner/repo` (`<GITHUB_OWNER>/<REPO_NAME>`) and branch.
   - Remove unused services (e.g., `postgres` or `redis` if not needed).
   - If using Postgres, keep `"volumeMountPath": "/var/lib/postgresql/data"` and `"PGDATA": "/var/lib/postgresql/data/pgdata"`.
   - Set `rootDirectory`, `startCommand`, `healthcheckPath`, `sleepApplication`, and `variables` accurately for each service.
   - List every required secret key (with placeholder values) in `.env.prod.example`.
5. Run existing project tests and verify:
   - `python3 <QUICKDEPLOY_DIR>/bin/quickdeploy validate --config <PROJECT_DIR>/ship.json`
   - `python3 <QUICKDEPLOY_DIR>/bin/quickdeploy deploy --config <PROJECT_DIR>/ship.json --dry-run`
6. Stop before running a live deploy. Report:
   - What code/Docker changes you made
   - Which secrets I need to fill into `<PROJECT_DIR>/.env.prod`
   - Any manual prerequisites remaining (e.g., git push, GitHub App access, R2 bucket creation)
```

---

## Option 2: Full End-to-End Onboard & Live Deploy

Use this when `~/.quickdeploy.env` is already configured and you want the agent to prepare the repo, push to GitHub, run `doctor`, and ship live.

```text
Onboard and deploy the project at <PROJECT_DIR> using quickdeploy (located at <QUICKDEPLOY_DIR>).

1. Read <QUICKDEPLOY_DIR>/AGENT_RUNBOOK.md first and follow all of its invariants.
2. Audit <PROJECT_DIR> and make it production-ready without breaking existing tests:
   - Bind web/API services to `0.0.0.0` and read `PORT` from the environment.
   - Ensure a working HTTP 200 `/health` route (or `/`).
   - Add or verify production `Dockerfile` + `.dockerignore` (or auto-detectable manifest).
   - If stateful (Postgres/Redis): wire via `DATABASE_URL` / `REDIS_URL`, run DB migrations on startup, and ensure Postgres has `"volumeMountPath": "/var/lib/postgresql/data"` + `"PGDATA": "/var/lib/postgresql/data/pgdata"` in `ship.json`.
   - If handling media/file uploads: wire via S3/R2 env vars (never local container disk).
3. Run `quickdeploy init <monolith|microservices> --dir <PROJECT_DIR> --name <APP_NAME> --domain <BASE_DOMAIN>` and customize `ship.json` + `.env.prod.example` for `<GITHUB_OWNER>/<REPO_NAME>`.
4. Run local tests, verify `quickdeploy validate`, and commit & push the changes to GitHub.
5. Load credentials (`source ~/.quickdeploy.env`) and run:
   - `python3 <QUICKDEPLOY_DIR>/bin/quickdeploy doctor --config <PROJECT_DIR>/ship.json`
   - If any check fails or `.env.prod` needs secrets I haven't provided yet, STOP and tell me exactly what is needed.
6. Run live deploy and wait until deployment, TLS certificate, and HTTPS health checks are all UP:
   - `python3 <QUICKDEPLOY_DIR>/bin/quickdeploy deploy --config <PROJECT_DIR>/ship.json --env-file <PROJECT_DIR>/.env.prod --wait --wait-timeout 0`
7. Confirm the live HTTPS URL(s) return HTTP 200 and summarize any gaps or friction encountered.
```
