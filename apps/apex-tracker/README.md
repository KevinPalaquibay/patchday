# Apex Tracker (example app)

A personal Apex Legends stats tracker. It exists to give **PatchDay** (the platform in the rest
of this repo) something real to deploy: real traffic, real data from a live third-party API, and
realistic ways to break.

> Data provided by [Apex Legends Status](https://apexlegendsstatus.com). Not affiliated with EA or Respawn.

## Services

| Service | Kind | What it does |
|---|---|---|
| `apex-ingest` | worker | **The only code that calls the Apex Legends Status API.** Polls player stats, Predator RP, map rotation and server status (≤ 5 req/s: token bucket + backoff with jitter) and writes to MySQL. Exactly one per environment. |
| `profiles` | web | Tracked players, latest stats, history, per-legend breakdown (Redis cache with a circuit breaker) |
| `leaderboard` | web | Weekly / all-time boards, Predator RP trend, maps, server status |
| `mock-apex-api` | infra | Fake Apex API with the same 5 req/s limit, serving your recorded fixtures. Staging and tests use it; only prod uses the real API |

## Folder layout

```
services/<svc>/        code + service.yaml (how PatchDay should deploy it)
helm/                  Helm values: env-staging.yaml, env-prod.yaml, one file per service
db/migrations/         this app's schema (databases apex_tracker_dev / _staging / _prod)
k8s/                   mock-apex-api (infrastructure, not canaried)
dashboards/apex.json   Grafana: Predator RP, your leaderboard, maps, ingest runs
players.yaml           who to track (git-ignored; copy players.example.yaml)
scripts/fixtures.sh    save real API responses for tests (make fixtures)
loadgen/               Locust traffic for demos (make loadgen)
chaos/bad-releases/    staged bad releases that PatchDay should catch (make demo NAME=...)
```

## How it plugs into PatchDay

See [docs/onboarding-a-service.md](../../docs/onboarding-a-service.md). In short, each service provides
a Docker image, `/metrics` + health endpoints (via `libs/patchday-common`), Helm values, and a
`service.yaml`. Nothing in `platform/` knows this app exists.
