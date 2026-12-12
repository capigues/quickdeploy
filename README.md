# quickdeploy

A zero-dependency, API-driven deployment toolkit for shipping monoliths and microservices to **Railway** with automated **Cloudflare DNS** (`CNAME`) and **Cloudflare R2** media storage.

> **First-Time Setup:** Follow [`WALKTHROUGH.md`](./WALKTHROUGH.md) — you only touch the Railway web UI **once** to generate a single API token.
>
> **Onboarding Any Project with an AI Agent:** Copy-paste a prompt from [`ONBOARDING_PROMPT.md`](./ONBOARDING_PROMPT.md) into an agent working in your target repo.
>
> **AI Agents:** Read [`AGENT_RUNBOOK.md`](./AGENT_RUNBOOK.md) for deterministic execution rules, `ship.json` schema, exit codes, and troubleshooting.

---

## Why Railway + Cloudflare

- **Zero server maintenance:** No VPS patching, firewalls, disk pruning, or reverse proxy setup.
- **Isolated per-project stacks:** Every project gets its own private network (`*.railway.internal`) and isolated Postgres/Redis containers.
- **Scale-to-zero for idle demos:** `sleepApplication: true` automatically sleeps idle demo services and wakes them on HTTP requests.
- **Automatic custom domains + HTTPS:** `quickdeploy` attaches domains via Railway's GraphQL API, reads the exact CNAME target Railway returns, and writes the `CNAME` record into Cloudflare automatically.
- **\$0 media egress:** Pair media-heavy apps (uploads, audio/video streaming, large static assets) with **Cloudflare R2** (10 GB free, \$0 egress).

---

## Quick Start

```bash
# 1. Onboard any project (monolith or microservices)
python3 bin/quickdeploy init monolith --dir /path/to/my-app --name my-app --domain demos.yourdomain.com

# 2. Validate & dry-run
python3 bin/quickdeploy validate --config /path/to/my-app/ship.json
python3 bin/quickdeploy deploy --config /path/to/my-app/ship.json --dry-run

# 3. Ship live (creates Railway project, services, env vars, custom domains, Cloudflare CNAMEs, and deploys)
export RAILWAY_API_TOKEN="<your-railway-account-token>"
export CLOUDFLARE_API_TOKEN="<your-cf-dns-edit-token>"   # optional
export CLOUDFLARE_ZONE_ID="<your-cf-zone-id>"            # optional

python3 bin/quickdeploy deploy \
  --config /path/to/my-app/ship.json \
  --env-file /path/to/my-app/.env.prod \
  --wait
```

---

## CLI Commands

| Command | Purpose |
| :--- | :--- |
| `quickdeploy init <monolith\|microservices> --dir <path> --name <name> [--domain <base>]` | Scaffold `ship.json` and `.env.prod.example` into any repo. |
| `quickdeploy doctor [--config <ship.json>]` | Run live read-only preflight checks (Railway token/workspace, Cloudflare zone, GitHub App repo access, `.gitignore`). |
| `quickdeploy validate --config <ship.json>` | Validate `ship.json` schema and service definitions. |
| `quickdeploy deploy --config <ship.json> [--env-file <.env>] [--dry-run] [--wait]` | Idempotently create/update Railway project & services, sync env + Cloudflare CNAMEs, and deploy. |
| `quickdeploy env-sync --config <ship.json> --env-file <.env> [--service <name>] [--dry-run]` | Sync secrets/env vars to one or all services. |
| `quickdeploy status --config <ship.json>` | Inspect Railway project and latest deployment status per service. |
| `quickdeploy destroy --config <ship.json> --confirm [--delete-dns] [--dry-run]` | Delete the Railway project (and optionally remove Cloudflare CNAMEs). |

---

## Running the Test Suite

```bash
python3 -m unittest discover -s tests -v
```
