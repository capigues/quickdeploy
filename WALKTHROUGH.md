# WALKTHROUGH.md — Step-by-Step Setup Guide (Railway + Cloudflare)

You only need to visit the Railway web UI **once** (to grab one API token and link GitHub). After that, `quickdeploy` handles project creation, databases, env vars, custom domains, Cloudflare DNS, and deploys programmatically.

---

## Phase 1: Local Prerequisites (Mac)

1. **Verify Python 3.9+ is installed:**
   ```bash
   python3 --version
   ```
2. **Verify `quickdeploy` tests pass locally:**
   ```bash
   cd /path/to/quickdeploy
   python3 -m unittest discover -s tests -v
   ```
   Expected: `Ran 4 tests ... OK`.
3. *(Optional, handy for streaming live logs from your terminal)* **Install Railway CLI:**
   ```bash
   brew install railway
   ```

---

## Phase 2: One-Time Railway Account Setup (~2 minutes)

1. Log in to **Railway** (`https://railway.com`) with your GitHub account.
   - Logging in with GitHub lets Railway build directly from your GitHub repos (public or private) whenever `quickdeploy` deploys or when you push to `main`.
2. **Install & configure the Railway GitHub App** *(required so Railway can read and build your repos)*:
   - Open `https://github.com/apps/railway-app/installations/new` in your browser.
   - Select your GitHub account (or organization).
   - Under **Repository access**, choose either **All repositories** (easiest if you deploy many demos) or **Only select repositories** and pick the specific repo(s).
   - Click **Install & Authorize** (or **Save** if already installed).
   - *(To change repo permissions later, go to GitHub -> **Settings -> Applications -> Installed GitHub Apps -> Railway -> Configure**, or `https://github.com/settings/installations`.)*
3. **Plan selection** (`https://railway.com/account/billing`):
   - **Free / Trial plan (\$5 trial credit for 30 days)** — works fine for this entire walkthrough and your first trial deploy (up to 1 vCPU / 512 MB RAM per service). You do **not** need to upgrade to follow this guide.
   - **Hobby (\$5/mo, includes \$5 usage credit)** — upgrade here once your trial ends or if a service needs >512 MB RAM.
   - **Pro (\$20/mo, includes \$20 usage credit)** — higher limits + 30-day logs once you have more traffic.
4. **Create your API token** under **Account Settings -> Tokens** (`https://railway.com/account/tokens`):
   - Click **Create Token**.
   - **Workspace dropdown:** Select **No workspace** (this creates an **Account Token**, which works with both the GraphQL API `me` query, `quickdeploy`, and the `railway` CLI).
   - Name it `quickdeploy-cli` and copy the token — this is your `RAILWAY_API_TOKEN`.

That's it for the Railway web UI. You don't need to manually click around the canvas to create projects or services.

---

## Phase 3: Domain & Cloudflare Setup

1. Log in to **Cloudflare** (`https://dash.cloudflare.com`).
2. **Get a domain** *(skip if you already own a domain you want to use)*:
   - **Buy on Cloudflare (simplest):** Go to **Domain Registration -> Register Domains** (at-cost pricing; DNS is configured on Cloudflare automatically, so you can skip step 3).
   - **Buy elsewhere (Namecheap, Porkbun, GoDaddy, etc.):** Purchase the domain on your preferred registrar, then complete step 3 below.
3. **Configure DNS on Cloudflare** *(only if your domain was bought outside Cloudflare — skip if purchased on Cloudflare)*:
   - In Cloudflare, click **Add a domain** (or **Onboard a domain**), enter your domain name, and select the **Free** plan.
   - Cloudflare will display two **nameservers** (e.g., `aria.ns.cloudflare.com` and `bob.ns.cloudflare.com`).
   - Log in to your external registrar -> open the domain's **DNS / Nameservers** settings -> switch to **Custom Nameservers** and enter the two Cloudflare nameservers.
   - Wait until Cloudflare shows the domain status as **Active** (usually 5–30 minutes).
4. **Grab your Cloudflare credentials** so `quickdeploy` can automate DNS records for every new app:
   - **Zone ID:** Open your domain in Cloudflare -> **Overview** page -> copy **Zone ID** from the right sidebar under **API**.
   - **API Token:** Go to **My Profile -> API Tokens -> Create Token** -> use the **Edit zone DNS** template -> set **Zone Resources** to `Include -> Specific zone -> <yourdomain>` -> create and copy the token (`CLOUDFLARE_API_TOKEN`).
5. *(Optional)* **Set up Object Storage (Cloudflare R2 — 10 GB free, \$0 egress):**
   - **When you need this:** Set up an R2 bucket if your app handles user file uploads, audio/video streaming, or large static assets that shouldn't live on ephemeral container disks or incur PaaS bandwidth charges. Skip this step for stateless or database-only apps.
   - **Setup:** Go to **R2 Object Storage** -> activate R2 (requires a payment method on file even for the free tier).
     - *Note: Cloudflare may take a moment to activate R2 while waiting for the verification transaction to complete—refresh after a minute if activation appears pending.*
   - Click **Create bucket** (e.g., `my-app-media`), optionally attach a custom domain (e.g., `cdn.my-app.<yourdomain>`), and create an R2 API token (**Object Read & Write**).

---

## Phase 4: Save Local Credentials & Verify API Access

1. Create a private local env file (outside git):
   ```bash
   cat <<'EOF' > ~/.quickdeploy.env
   export RAILWAY_API_TOKEN="<your-railway-account-token>"
   export CLOUDFLARE_API_TOKEN="<your-cf-dns-edit-token>"
   export CLOUDFLARE_ZONE_ID="<your-cf-zone-id>"
   EOF
   chmod 600 ~/.quickdeploy.env
   ```
2. Load it and run `quickdeploy doctor` to verify all credentials and integrations in one shot:
   ```bash
   source ~/.quickdeploy.env
   python3 /path/to/quickdeploy/bin/quickdeploy doctor
   ```
   Expected: `[PASS]` for `railway_auth` and `cloudflare_dns`. *(You can also pass `--config /path/to/my-app/ship.json` in Phase 5 to verify Railway's GitHub App can read your repo and your domain matches your Cloudflare zone before deploying.)*

---

## Phase 5: Trial Run — Ship Your First App

### App Prerequisites (Before Scaffolding)
Make sure your target app satisfies these basics before deploying:
- **Source repository (if deploying from GitHub):** The project must already exist as a GitHub repo (public or private) that Railway's GitHub App can access. *(Alternatively, set `"source": { "image": "<docker-image>" }` in `ship.json` to deploy a prebuilt Docker image without a GitHub repo.)*
- **Listen on `0.0.0.0` and `PORT`:** Railway injects a `PORT` environment variable at runtime. Your server must bind to `0.0.0.0` (not `127.0.0.1`) and listen on `PORT` (e.g., `process.env.PORT || 3000` or `os.environ.get("PORT", 8000)`).
- **Buildable project:** Either a `Dockerfile` in the service root, or a standard project (`package.json` with `build`/`start`, `requirements.txt`/`pyproject.toml`, `go.mod`, etc.) that Railway can auto-detect.
- **Health check route:** A route that returns HTTP `200` (e.g., `/health` or `/`).
- **Env vars list:** Know which env vars your app expects (e.g., `DATABASE_URL`, API keys).

### Steps

1. **Scaffold `ship.json` into your repo:**
   ```bash
   python3 /path/to/quickdeploy/bin/quickdeploy init monolith \
     --dir /path/to/my-app \
     --name my-app \
     --domain <base-domain>
   ```
   - This creates `ship.json`, `.env.prod.example`, and automatically adds `.env.prod` to `.gitignore` so secrets are never accidentally committed.
   - `--domain` is up to you — it sets the suffix after `<name>.` in `ship.json`:
     - Pass `--domain <yourdomain>` -> **`my-app.<yourdomain>`** *(recommended — shorter and cleaner)*
     - Pass `--domain demos.<yourdomain>` -> **`my-app.demos.<yourdomain>`** *(if you want a separate `demos.` namespace)*
2. **Customize the new `/path/to/my-app/ship.json` file:**
   - Replace `YOUR_GITHUB_USER/my-app` with your real GitHub `owner/repo` (must be an existing GitHub repo; or swap `"repo"` for `"image"` to deploy a Docker image instead).
   - If your app does not need Postgres yet, remove the `postgres` entry from `services` and `DATABASE_URL` from `app.variables`.
   - Set `healthcheckPath` to a real HTTP 200 route (e.g., `/health` or `/`).
   - Copy `.env.prod.example` -> `.env.prod` and fill in any real secrets (`.env.prod` is already gitignored by `init`).
3. **Validate & dry-run:**
   ```bash
   python3 /path/to/quickdeploy/bin/quickdeploy validate --config /path/to/my-app/ship.json
   python3 /path/to/quickdeploy/bin/quickdeploy deploy --config /path/to/my-app/ship.json --dry-run
   ```
4. **Deploy live:**
   ```bash
   source ~/.quickdeploy.env
   python3 /path/to/quickdeploy/bin/quickdeploy deploy \
     --config /path/to/my-app/ship.json \
     --env-file /path/to/my-app/.env.prod \
     --wait
   ```
   `quickdeploy` will automatically:
   - Create the Railway project & services (`postgres`, `app`)
   - Enable App Sleeping (`sleepApplication: true`) so idle demos cost pennies
   - Sync your env vars & secrets
   - Attach `my-app.<base-domain>` in Railway, read Railway's CNAME target, and create the `CNAME` record in Cloudflare
   - Trigger the deploy and wait for HTTPS health checks to pass
5. **Check status anytime:**
   ```bash
   python3 /path/to/quickdeploy/bin/quickdeploy status --config /path/to/my-app/ship.json
   ```
6. **Future updates:** Either push to `main` (Railway auto-deploys from GitHub) or re-run `quickdeploy deploy` whenever you change `ship.json`, domains, or env vars.
