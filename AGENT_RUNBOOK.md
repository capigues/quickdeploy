# AGENT_RUNBOOK.md — Deterministic Execution Guide for AI Agents

This document is the authoritative, machine-executable runbook for deploying, updating, inspecting, and tearing down any project on **Railway + Cloudflare** using `quickdeploy`.

## 0. Invariants & Non-Negotiable Rules

1. **Zero external Python dependencies:** Always invoke `python3 bin/quickdeploy ...` (Python 3.9+ stdlib only).
2. **Per-project isolation:** Every project MUST be its own Railway Project with its own isolated database service(s). Never share a database across unrelated projects.
3. **Private internal networking:** Inter-service communication inside a Railway project MUST use `<service-name>.railway.internal:<port>` (never public URLs for DB/Redis).
4. **Cost control:** Set `"sleepApplication": true` on demo web/API services so idle demos scale to zero. Keep `"sleepApplication": false` on stateful DB/Redis and always-on workers.
5. **TLS issuance rule:** Keep `"cloudflareProxied": false` (DNS-only / gray cloud) on initial custom domain creation so Railway's Let's Encrypt validation succeeds immediately.
6. **Always validate + dry-run first:** Before any live `deploy` or `destroy`, run `validate` and `--dry-run`.

---

## 1. Environment Variables

| Variable | Required For | Description |
| :--- | :--- | :--- |
| `RAILWAY_API_TOKEN` | `deploy`, `env-sync`, `status`, `destroy` | Account API token from `https://railway.com/account/tokens`. Sent via `Authorization: Bearer`. |
| `CLOUDFLARE_API_TOKEN` | Optional (`deploy`, `destroy --delete-dns`) | Scoped Cloudflare token (`Zone:DNS:Edit`) to auto-create/delete `CNAME` records. |
| `CLOUDFLARE_ZONE_ID` | Optional (with `CLOUDFLARE_API_TOKEN`) | Cloudflare Zone ID for the target domain. |

**Pre-flight check (run before any live command):**
```bash
test -n "$RAILWAY_API_TOKEN" && echo "RAILWAY_ENV_OK" || echo "MISSING_RAILWAY_ENV"
```
If `MISSING_RAILWAY_ENV` is printed, **STOP** and ask the user to load `~/.quickdeploy.env` or set `RAILWAY_API_TOKEN`.

---

## 2. Manifest Schema (`ship.json`)

```json
{
  "project": "my-app",
  "environment": "production",
  "description": "Short description",
  "services": [
    {
      "name": "app",
      "source": { "repo": "owner/repo" },
      "branch": "main",
      "rootDirectory": "/",
      "healthcheckPath": "/health",
      "sleepApplication": true,
      "numReplicas": 1,
      "variables": {
        "NODE_ENV": "production"
      },
      "domains": [
        { "host": "my-app.demos.yourdomain.com", "cloudflareProxied": false }
      ]
    }
  ]
}
```

Validation rules enforced by `quickdeploy validate`:
- `project` and every `services[].name`: lowercase alphanumeric + hyphens (`^[a-z0-9][a-z0-9-]{0,62}$`), unique service names.
- `services[].source`: must set **either** `"repo": "owner/repo"` **or** `"image": "<docker-image>"` (not both).
- `services[].healthcheckPath`: optional string starting with `/`.
- `services[].volumeMountPath`: optional persistent Railway Volume mount path starting with `/` (e.g. `"/var/lib/postgresql/data"` for Postgres; pair with `"PGDATA": "/var/lib/postgresql/data/pgdata"` so ext4 `lost+found` doesn't block `initdb`).
- `services[].numReplicas`: optional integer `>= 1`.
- `services[].domains[].host`: valid hostname.

---

## 3. Procedure A — Onboard a New Codebase

1. Inspect `<TARGET_DIR>` to determine:
   - Architecture: `monolith` vs `microservices` (and monorepo subdirectories if any -> `rootDirectory`).
   - Whether it needs Postgres, Redis, or Cloudflare R2.
   - Start command / Dockerfile / healthcheck route (`/` or `/health`). Note: Railway auto-detects Node/Python/Go/Rust via Railpack/Nixpacks if no `Dockerfile` is present, or uses `Dockerfile` if present.
   - Ensure the app listens on `0.0.0.0` and respects the `PORT` env var that Railway injects.
2. Scaffold manifest:
   ```bash
   python3 bin/quickdeploy init <monolith|microservices> \
     --dir <TARGET_DIR> \
     --name <project-slug> \
     --domain <base-domain>
   ```
3. Customize `<TARGET_DIR>/ship.json` (set real `owner/repo`, `rootDirectory`, `healthcheckPath`, `variables`, and remove unused DB/Redis services).
4. Validate:
   ```bash
   python3 bin/quickdeploy validate --config <TARGET_DIR>/ship.json
   ```
   Expected exit code: `0`.

---

## 4. Procedure B — Deploy or Update a Project

1. Validate & dry-run:
   ```bash
   python3 bin/quickdeploy validate --config <TARGET_DIR>/ship.json
   python3 bin/quickdeploy deploy --config <TARGET_DIR>/ship.json --dry-run
   ```
2. Execute live deploy:
   ```bash
   python3 bin/quickdeploy deploy \
     --config <TARGET_DIR>/ship.json \
     --env-file <TARGET_DIR>/.env.prod \
     --wait
   ```
   *(Omit `--env-file` if no secret changes are needed.)*
3. Exit codes:
   - `0`: Deployed and (if `--wait` passed) all health checks returned HTTP 2xx/3xx.
   - `1`: Validation, configuration, or GraphQL/Cloudflare API error. Read `stderr` and fix before retrying.
   - `2`: Deploy triggered, but `--wait` health check timed out. Run `quickdeploy status` or `railway logs`.

---

## 5. Procedure C — Status, Env Sync, and Teardown

- **Check status:**
  ```bash
  python3 bin/quickdeploy status --config <TARGET_DIR>/ship.json
  ```
- **Sync secrets only:**
  ```bash
  python3 bin/quickdeploy env-sync --config <TARGET_DIR>/ship.json --env-file <TARGET_DIR>/.env.prod --service app
  ```
- **Teardown demo (irreversible — deletes project & volumes):**
  ```bash
  python3 bin/quickdeploy destroy --config <TARGET_DIR>/ship.json --delete-dns --dry-run
  python3 bin/quickdeploy destroy --config <TARGET_DIR>/ship.json --confirm --delete-dns
  ```

---

## 6. Troubleshooting Reference

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| `Railway GraphQL error: Not Authorized` | Wrong token type (e.g. Project token instead of Account token) or invalid token | Generate an **Account Token** at `https://railway.com/account/tokens`. |
| `502` / health check timeout | App not listening on `0.0.0.0:$PORT` | Bind server to `0.0.0.0` and `process.env.PORT` / `os.environ["PORT"]`. |
| Custom domain SSL stuck pending | Cloudflare orange-cloud proxy enabled before cert verification | Set `"cloudflareProxied": false`, re-run `deploy`, wait ~60s for Let's Encrypt. |
| Repo not found during build | GitHub repo not authorized in Railway GitHub App | Grant Railway access to the repo in GitHub `Settings -> Applications -> Railway`. |
