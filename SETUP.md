# Setup: what you need to do

Everything is already built. You need to install a few tools, get **2 keys** (1 required, 1 optional), and
connect GitHub. Allow about 1–2 hours the first time.

| # | What | Required? | Time |
|---|---|---|---|
| 1 | Install tools | ✅ | 20 min |
| 2 | Apex Legends Status API key | ✅ (the mock works without it, but this is the point) | 5 min |
| 3 | Pick the players to track | ✅ | 5 min |
| 4 | GitHub repo + token for PR comments | ✅ for CI/CD, optional locally | 15 min |
| 5 | Claude API key for AI rollback explanations | optional | 5 min |
| 6 | Self-hosted GitHub runner (so pushes to `main` deploy) | optional, best demo | 15 min |
| 7 | Connect Claude to the MCP server | optional | 5 min |

---

## 1. Install the tools

**macOS** (install Homebrew first from https://brew.sh if you don't have it):
```bash
brew install python@3.12 kind kubectl helm git
```
- **Docker Desktop:** https://www.docker.com/products/docker-desktop/ → install → open it.
- In Docker Desktop: **Settings → Resources → Memory: 8 GB** (or more) → *Apply & restart*. The cluster runs about 25 pods.

**Windows:** use WSL2. In PowerShell (as admin) run `wsl --install -d Ubuntu`, then reboot.
Install Docker Desktop and turn on **Settings → Resources → WSL integration → Ubuntu**.
Do everything else **inside the Ubuntu terminal**, and clone the repo inside Ubuntu (`~/patchday`), not on `C:\`:
```bash
sudo apt update && sudo apt install -y python3.12 python3.12-venv git make curl
# kind:    https://kind.sigs.k8s.io/docs/user/quick-start/#installing-from-release-binaries
# kubectl: https://kubernetes.io/docs/tasks/tools/install-kubectl-linux/
# helm:    https://helm.sh/docs/intro/install/   (the "From Script" option)
```

Then, from the repo folder:
```bash
make setup     # creates .venv and installs Python packages
make env       # creates .env with random passwords + API tokens
make test      # ~60 unit tests, no cluster needed. All should pass.
```

## 2. Apex Legends Status API key → `APEX_API_KEY`

1. Go to **https://apexlegendsapi.com/auth** ("My API Access") and register.
2. Copy your API key.
3. Open `.env` in VS Code and paste it: `APEX_API_KEY=your_key_here`
4. Test it (should print JSON with "RP"):
   ```bash
   source .env && curl "https://api.apexlegendsstatus.com/predator?auth=$APEX_API_KEY"
   ```

Notes:
- The free limit is **5 requests/second across all endpoints**. PatchDay uses 3–4/s in prod, and **staging always
  uses the mock**, so the real API is never hit twice.
- **One key per person and project.** Don't create extra keys.
- You must credit them, and the services already do: every response carries "Data provided by Apex Legends Status".

## 3. Pick the players → `apps/apex-tracker/players.yaml`

```bash
cp apps/apex-tracker/players.example.yaml apps/apex-tracker/players.yaml
```
Edit it: your EA name (PC), your PSN ID (`PS4`), or your Xbox gamertag (`X1`), plus friends and a few pros.

Then save **real** API responses and test the parser against them:
```bash
make fixtures   # saves real JSON into apps/apex-tracker/services/mock-apex-api/fixtures/
make test
```
> ⚠️ **Send me one file if a test fails.** I wrote the parser from the API's documented shape but couldn't
> see a live response. If `test_real_bridge_fixtures_parse` fails, paste me
> `apps/apex-tracker/services/mock-apex-api/fixtures/bridge_<you>.json` and I'll fix the field names.

## 4. GitHub → `GITHUB_REPO`, `GITHUB_TOKEN`

1. **Create the repo:** https://github.com/new → name `patchday`. **Private is recommended** if you'll do step 6.
2. Push the code:
   ```bash
   git init && git add -A && git commit -m "PatchDay: progressive delivery platform"
   git branch -M main
   git remote add origin https://github.com/KevinPalaquibay/patchday.git
   git push -u origin main
   ```
   The **ci** workflow runs right away. It applies the migrations to a real MySQL, runs the integration
   tests, and lints the Helm charts. Check the **Actions** tab. If anything is red, paste me the log.
3. **Token for PR comments:** https://github.com/settings/personal-access-tokens/new
   - *Token name:* `patchday-deployer` · *Expiration:* 90 days
   - *Repository access:* **Only select repositories → patchday**
   - *Permissions → Repository:* **Pull requests: Read and write**, **Issues: Read and write**, **Contents: Read-only**
   - Generate it, then copy it into `.env`:
     ```
     GITHUB_REPO=KevinPalaquibay/patchday
     GITHUB_TOKEN=github_pat_...
     ```

## 5. (Optional) Claude API key → `ANTHROPIC_API_KEY`

Without it, rollback comments use a plain template. With it, Claude writes the explanation from the evidence.
1. https://platform.claude.com → sign in → **Settings → API keys** (https://platform.claude.com/settings/keys) → **Create key**.
2. Add a few dollars of credit under **Billing**. Each explanation is one small Haiku call, so $5 lasts a very long time.
3. `.env`: `ANTHROPIC_API_KEY=sk-ant-...`
4. Optional fun: `EXPLAINER_PERSONA=caster` makes the PR comments read like an Apex esports caster.

## 6. (Optional) Self-hosted runner: push to `main` → automatic deploy

GitHub's machines can't reach the cluster on your laptop, so you run a small GitHub agent on the laptop.
1. Repo → **Settings → Actions → Runners → New self-hosted runner** → pick your OS.
2. Run the commands GitHub shows (`./config.sh ...`). When it asks for **labels**, type `patchday`.
3. Start it with `./run.sh` whenever you want deploys to happen (leave that terminal open).
4. Repo → **Settings → Secrets and variables → Actions → New repository secret**. Add both, copying the values from your `.env`:
   - `PATCHDAY_CI_TOKEN`
   - `MYSQL_ROOT_PASSWORD`

> 🔒 A self-hosted runner executes the workflow's code on your laptop. The deploy workflow only runs on pushes to `main`
> and manual runs, never on pull requests from forks. Keep the repo private, or don't leave the runner running unattended.

## 7. (Optional) Let Claude talk to PatchDay (MCP)

```bash
make mcp-config
```
It prints exactly what to do for Claude Code (this repo already has `.mcp.json`) or Claude Desktop.
Then you can ask things like *"Why was deployment 12 rolled back?"* or *"Request a rollback of the profiles canary"*.
A rollback requested by Claude still waits for **you** to approve it.

---

## Verify everything locally (before pushing to GitHub)

```bash
git init && git add -A && git commit -m "PatchDay"   # local only; image tags come from the commit SHA
make verify-local   # ~10 min: unit tests, migrations + integration tests on real MySQL, helm, compose smoke test
make verify-e2e     # ~25 min: full kind run. A good release must succeed and a bad one must be rolled back
```

## Bring it up

```bash
make doctor     # checks tools, Docker memory, .env and that your Apex key works
make up         # ~10 minutes the first time: cluster, monitoring, images, DB, platform, register services, apps, players
```
Then open:
- Deployer API: http://localhost:30080/docs
- Profiles: http://localhost:30081/players · Leaderboard: http://localhost:30082/leaderboards/rp
- Grafana: http://localhost:30030 (user `admin`, password = `GRAFANA_ADMIN_PASSWORD` in `.env`)

## Your first demo

```bash
make loadgen                        # terminal 1: keep traffic flowing
make demo NAME=500-on-profile       # terminal 2: ship a bad release to prod
bin/pdctl ls                        # terminal 3: watch it get caught at drop-in and rolled back
```
And a good release, including your approval at `mid-game`:
```bash
make deploy SERVICE=leaderboard     # pauses at mid-game:
bin/pdctl approvals
bin/pdctl approve <id> -m "dashboards look healthy"
```
All six bad releases are in `apps/apex-tracker/chaos/bad-releases/`.

## Stop / start

- `make down` deletes the cluster (frees memory). `make up` brings it all back. Data is reset, but players are re-seeded.
- Docker Desktop must be running before `make up`.

## If something breaks, send me

1. The output of `make doctor`
2. The exact command and the last ~30 lines of its output
3. For a stuck rollout: `bin/pdctl status <id>` and `kubectl -n patchday-platform logs deploy/deployer --tail=100`
