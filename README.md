# PatchDay 🎮

**A progressive delivery platform: canary rollouts, metric-gated promotion and automatic rollback,
demoed on an Apex Legends stats app that uses real data.**

It's patch day. Players are checking their stats and queuing for ranked, and someone just merged a bug.
PatchDay ships the new version to one pod, sees its error rate climb, rolls it back in about a minute, and posts a
plain-English explanation on the pull request. Most players never saw the bug.

> Data provided by [Apex Legends Status](https://apexlegendsstatus.com). Not affiliated with EA or Respawn.

**➡ To run it, start with [SETUP.md](SETUP.md).**

## Two systems in one repo

| | What | Database |
|---|---|---|
| **The app** (`services/`) | Player profiles, your own leaderboards, Predator RP watch, map rotation, server status, and RP-based matchmaking, all fed by the Apex API | `patchday_app_<env>` |
| **The platform** (`platform/`) | Deploys the app safely: canary steps, Prometheus checks, automatic rollback, deploy locks, freeze windows, human approvals, crash recovery, audit log, DORA metrics, AI explanations, MCP server, CLI | `patchday_platform` |

## How a deploy works

```
merge to main ─► GitHub Actions (self-hosted runner)
                  build image (tag = git SHA) → migration-checker → apply expand migrations
                  └─► POST /deployments ─► deployer
                         freeze window? lock lease? ─► create canary
                         drop-in 10% ─hold─► mid-game 50% (prod: ✋ human approval) ─► champion 100%
                         every 30s: error_rate · p99 vs stable · pod_restarts · (service-specific)
                         2 failures in a row ─► rollback ─► Claude explains it on the PR
```

- **Canaries without a service mesh:** one Service selects both Deployments, and traffic splits by pod ratio ([ADR 0002](docs/adr/0002-replica-ratio-canaries.md)).
- **Unknown health ≠ good health:** no data means the step can't pass.
- **Crash-safe:** every step is a row in MySQL. Kill a deployer pod mid-rollout and the other replica adopts the rollout once its heartbeat goes stale.
- **AI with guardrails:** Claude can read everything and *request* a rollback, but only a human can approve one. The deployer enforces this, not the prompt ([ADR 0003](docs/adr/0003-ai-agent-guardrails.md)).

## Repo layout

```
services/                     THE APP
  apex-ingest/                worker: polls the Apex API within 5 req/s (token bucket, backoff + jitter) -> MySQL
  profiles/                   FastAPI: players, latest stats, history, per-legend breakdown (Redis cache w/ circuit breaker)
  leaderboard/                FastAPI: weekly/all-time boards, Predator RP trend, maps, server status
  matchmaking/                FastAPI + worker: RP-band lobbies; SELECT ... FOR UPDATE SKIP LOCKED
  mock-apex-api/              stand-in for the real API (same 429s), serves your recorded fixtures
libs/patchday-common/         settings, DB, JSON logs, Prometheus middleware (every metric has a `version` label)
platform/
  deployer/                   API + rollout engine (state machine, analysis, policy, Kubernetes, GitHub)
  migration-checker/          blocks non-backward-compatible SQL (rename/drop/NOT NULL without default)
  explainer/                  evidence -> Claude -> validated PR comment (template fallback)
  mcp-server/                 MCP tools for Claude Code / Claude Desktop
  cli/pdctl/                  `bin/pdctl ls | status | approve | rollback | freeze | dora`
db/                           migrations (app + platform), key_queries.sql
deploy/                       kind config, MySQL/Redis manifests, Helm charts, Prometheus/Grafana values + dashboards
loadgen/                      Locust: steady, patch_day_spike, map_rotation_surge
chaos/bad-releases/           7 staged bad releases, each with its story and the check that catches it
docs/                         design.md, ADRs, runbooks
.github/workflows/            ci (lint, tests on real MySQL, helm), deploy (self-hosted CD), e2e (full run on kind)
```

## Staged bad releases

| Name | Service | What breaks | Caught by |
|---|---|---|---|
| [`500-on-profile`](chaos/bad-releases/500-on-profile.md) | profiles | legend table missing popular legends → 500s | `error_rate` |
| [`memory-leak`](chaos/bad-releases/memory-leak.md) | profiles | unbounded in-process cache → OOMKilled | `pod_restarts` |
| [`slow-leaderboard`](chaos/bad-releases/slow-leaderboard.md) | leaderboard | `YEARWEEK(captured_at)` prevents index use | `p99_latency_ratio` vs stable |
| [`matchmaking-timeout`](chaos/bad-releases/matchmaking-timeout.md) | matchmaking | RP window too narrow, never widens | `queue_timeout_rate` |
| [`no-backoff`](chaos/bad-releases/no-backoff.md) | apex-ingest | retries 429s instantly | `outbound_429_rate` |
| [`upstream-schema`](chaos/bad-releases/upstream-schema.md) | apex-ingest | parser expects a renamed field | `parse_errors` |
| [`rename-column`](chaos/bad-releases/rename-column.md) | any | migration renames a column | `migration-checker` (blocked pre-deploy) |

Each bad release is a separate **image build** (`--build-arg BAD_RELEASE=...`), so the canary really is different code.

## Stack

Python 3.12 · FastAPI · SQLAlchemy 2 · MySQL 8.4 · Redis · Docker · Kubernetes (kind) · Helm · Prometheus ·
Grafana · GitHub Actions · Locust · MCP Python SDK · Claude API

## Read next

- [docs/design.md](docs/design.md): architecture, trade-offs, failure modes
- [docs/adr/](docs/adr/): decisions and why
- [docs/runbooks/](docs/runbooks/): what to do when things go wrong
