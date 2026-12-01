# PatchDay 🎮

**A progressive delivery platform: canary rollouts, metric-gated promotion and automatic rollback,
for any service that follows a small contract. Demoed on a personal Apex Legends tracker that uses real data.**

It's patch day. Players are checking their stats, and someone just merged a bug. PatchDay ships the new
version to one pod, sees its error rate climb, rolls it back in about a minute, and Claude writes up what
went wrong. Most players never saw the bug.

**➡ To run it, start with [SETUP.md](SETUP.md).**

## What's the platform, and what's the example?

```
┌──────────────────────────── PATCHDAY (the platform) ────────────────────────────┐
│ platform/deployer/       rollout engine + API (canaries, checks, locks, approvals) │
│ platform/explainer/      Claude-written rollback summaries                       │
│ platform/mcp-server/     lets AI assistants inspect deployments, request rollbacks│
│ platform/migration-checker/, platform/cli/ (pdctl)                               │
│ db/platform/             deploy history, locks, approvals, audit log             │
│ deploy/                  kind cluster, MySQL/Redis, generic Helm chart, Prometheus/Grafana │
│ Knows nothing about Apex.                                                        │
└───────────────────────────────────────┬─────────────────────────────────────────┘
                                        │  the contract (docs/onboarding-a-service.md):
                                        │  Docker image · /metrics with `version` · Helm values · service.yaml
┌───────────────────────────────────────┴─────────────────────────────────────────┐
│ apps/apex-tracker/  (the example app)                                            │
│   apex-ingest   ← the ONLY code that calls the Apex Legends API                  │
│   profiles, leaderboard   serve your stats from MySQL                            │
│   mock-apex-api           fake Apex API for staging and tests                    │
└─────────────────────────────────────────────────────────────────────────────────┘
```

> Data provided by [Apex Legends Status](https://apexlegendsstatus.com). Not affiliated with EA or Respawn.

## How a deploy works

```
merge to main ─► GitHub Actions (self-hosted runner) ─► scripts/ship.sh
                  build image (tag = git SHA) → migration-checker → apply expand migrations
                  └─► POST /deployments ─► deployer
                         freeze window? lock lease? ─► create canary
                         drop-in 10% ─hold─► (prod: ✋ human approval) ─► mid-game 50% ─► champion 100%
                         every 30 s: error_rate · p99 vs stable · pod_restarts · (app-specific checks)
                         failing checks ─► rollback ─► Claude explains it (PR comment / pdctl status)
```

- **Canaries without a service mesh:** one Service selects both Deployments; traffic splits by pod ratio ([ADR 0002](docs/adr/0002-replica-ratio-canaries.md)).
- **Unknown health ≠ good health:** no data means a step can't pass.
- **Crash-safe:** every step is a row in MySQL; kill a deployer pod mid-rollout and the other replica adopts it.
- **AI with guardrails:** Claude can read everything and *request* a rollback, but only a human can approve one, enforced by the deployer ([ADR 0003](docs/adr/0003-ai-agent-guardrails.md)).

## Two different ways Claude is used

| | Direction | Credential | When |
|---|---|---|---|
| **MCP server** | you → Claude Code → PatchDay | your Claude subscription login | when you ask a question |
| **Explainer** | PatchDay → Claude API | an API key (`ANTHROPIC_API_KEY`) | automatically after every rollback, even at 3 a.m. |

## Staged bad releases (Apex Tracker)

| Name | Service | What breaks | Caught by |
|---|---|---|---|
| [`500-on-profile`](apps/apex-tracker/chaos/bad-releases/500-on-profile.md) | profiles | legend table missing post-launch legends → 500s | `error_rate` |
| [`memory-leak`](apps/apex-tracker/chaos/bad-releases/memory-leak.md) | profiles | unbounded in-process cache → OOMKilled | `pod_restarts` |
| [`slow-leaderboard`](apps/apex-tracker/chaos/bad-releases/slow-leaderboard.md) | leaderboard | `YEARWEEK(captured_at)` prevents index use | `p99_latency_ratio` vs stable |
| [`no-backoff`](apps/apex-tracker/chaos/bad-releases/no-backoff.md) | apex-ingest | retries 429s instantly | `outbound_429_rate` (app check) |
| [`upstream-schema`](apps/apex-tracker/chaos/bad-releases/upstream-schema.md) | apex-ingest | parser expects a renamed field | `parse_errors` (app check) |
| [`rename-column`](apps/apex-tracker/chaos/bad-releases/rename-column.md) | any | migration renames a column | `migration-checker` (blocked pre-deploy) |

## Stack

Python 3.12 · FastAPI · SQLAlchemy 2 · MySQL 8.4 · Redis · Docker · Kubernetes (kind) · Helm · Prometheus ·
Grafana · GitHub Actions · Locust · MCP Python SDK · Claude API

## Read next

- [docs/onboarding-a-service.md](docs/onboarding-a-service.md): how any service plugs into PatchDay
- [apps/apex-tracker/README.md](apps/apex-tracker/README.md): the example app
- [docs/design.md](docs/design.md): architecture, trade-offs, failure modes, lessons learned
- [docs/adr/](docs/adr/) and [docs/runbooks/](docs/runbooks/)
