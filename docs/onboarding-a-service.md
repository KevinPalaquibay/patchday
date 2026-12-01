# Onboarding a service to PatchDay

PatchDay deploys **apps**. An app is a folder under `apps/` with one or more **services**.
The Apex Tracker (`apps/apex-tracker/`) is the example; this guide uses it throughout.

## The contract: 4 things every service provides

| # | What | Apex Tracker example |
|---|---|---|
| 1 | **A Docker image** built from its folder, tagged with its version | `apps/apex-tracker/services/profiles/` + `docker/Dockerfile.service` |
| 2 | **Metrics + health endpoints**: `/metrics` (every metric labelled with `version`), `/healthz`, `/readyz` | free with `libs/patchday-common` (`create_app()`) |
| 3 | **Helm values**: name, port, replicas, env vars | `apps/apex-tracker/helm/profiles.yaml` |
| 4 | **A `service.yaml`** registering it with the platform | `apps/apex-tracker/services/profiles/service.yaml` |

That's the whole interface. PatchDay never imports app code and never calls app-specific APIs.
For example, only `apex-ingest` ever talks to the Apex Legends API.

## service.yaml

```yaml
name: profiles                 # lowercase, dashes allowed
app: apex-tracker              # which app it belongs to
kind: web                      # web  -> canary rollout, checks: error_rate, p99_latency_ratio, pod_restarts
                               # worker -> rolling update, checks: pod_restarts
helm_values: apps/apex-tracker/helm/profiles.yaml
node_port: 30081               # optional: expose in prod on localhost
```

The **platform** decides *how* it rolls out (`platform/deployer/app/registry.py`):

| Environment | web (canary) | worker (rolling) |
|---|---|---|
| staging | drop-in 25% (60 s) → champion 100% | full-squad 100% (5 min watch) |
| prod | drop-in 10% (2 min) → ✋ approval → mid-game 50% (5 min) → champion 100% | full-squad 100% (10 min watch) |

An app can add **its own checks** on top. `apex-ingest` adds two:

```yaml
extra_checks:
  - metric: parse_errors
    promql: '(sum(increase(apex_ingest_parse_errors_total{namespace="{{namespace}}",version="{{version}}"}[5m])) or vector(0))'
    comparator: lt
    threshold: 1
    failure_limit: 1
```
Every check's PromQL **must** filter by `{{version}}`, or it couldn't tell canary from stable (the registry rejects it).

## Adding a new service, step by step

Say you add a `clips` service to the Apex Tracker:

1. **Code:** `apps/apex-tracker/services/clips/app/main.py` using `create_app()` from `patchday_common`, plus `requirements.txt` and an `app/__main__.py`.
2. **Helm values:** `apps/apex-tracker/helm/clips.yaml` (copy `leaderboard.yaml`, change the name).
3. **Registration:** `apps/apex-tracker/services/clips/service.yaml` with `kind: web`.
4. **Ship it:**
   ```bash
   bin/pdctl service register apps/apex-tracker/services/clips/service.yaml
   scripts/build.sh $(git rev-parse --short HEAD) "" clips
   scripts/load.sh  $(git rev-parse --short HEAD) clips
   make deploy-apps            # first install (skips services already installed)
   make deploy SERVICE=clips   # every later release goes through the canary
   ```

## Adding a whole new app

Create `apps/<your-app>/` with the same shape:

```
apps/<your-app>/
  services/<svc>/service.yaml   (+ code)
  helm/env-staging.yaml, env-prod.yaml, <svc>.yaml
  db/migrations/V001__*.sql     (optional: tools/migrate.py gives it <your_app>_<env> databases)
  k8s/*.yaml                    (optional: app infrastructure that isn't canaried)
  dashboards/*.json             (optional: Grafana dashboards, loaded by make monitoring)
```

`make register`, `make build`, `make deploy-apps` and `tools/migrate.py all` pick it up automatically.
