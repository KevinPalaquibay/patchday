# PatchDay design

## Goal

Let engineers ship independently and often, with the platform (not a person) responsible for noticing that a
release is bad and undoing it. The measures of success are the DORA four: deploy frequency, lead time, change
failure rate and time to recover. All four are computed from our own tables (`v_dora_daily`).

## Components

| Component | Responsibility | State |
|---|---|---|
| **deployer API** | Accept releases from CI; gates: migration safety, freeze windows, duplicates; approvals; queries | `patchday_platform` |
| **rollout engine** | Drive each deployment through its plan; analysis; rollback | `deployments`, `deployment_steps`, `analysis_results` |
| **traffic manager** | Turn "10%" into pod counts (canary) or swap the image (rolling) | Kubernetes Deployments |
| **analysis** | PromQL per check, canary vs absolute limit or vs stable baseline | Prometheus |
| **migration-checker** | Reject SQL that would break the *old* version during a canary | CI artifact → `migration_checks` |
| **explainer** | Evidence → Claude → validated PR comment; template fallback | `ai_explanations` |
| **MCP server** | Read tools + `request_rollback` for AI assistants, via the deployer API with an `agent` token | none |
| **apps** (e.g. `apps/apex-tracker`) | What gets deployed. Each app registers its services (`service.yaml`); every metric carries `version` | the app's own DBs, e.g. `apex_tracker_<env>` |
| **service registry** | Turns a `service.yaml` into rollout steps + checks using platform defaults | `services`, `rollout_policies`, `analysis_checks` |

## The rollout state machine

```
queued ──► in_progress ──► succeeded
  │            │  ▲  │
  │            │  │  └─► awaiting_approval ──(approved)──┐
  │            │  └───────────────────────────────────────┘
  │            ├─► paused ──(resume)──► in_progress
  │            └─► rolling_back ──► rolled_back
  └─► cancelled / failed                 └─► failed (rollback itself failed 10×; page a human)
```
Every transition is an `UPDATE ... WHERE id = ? AND row_version = ?`. Illegal transitions raise in code.

## Key decisions

1. **The DB is the source of truth, not the controller's memory.** Each `tick()` reloads the deployment and does
   one idempotent unit of work. Step start times, evaluations and approvals are rows. A controller can die at any
   line and another replica resumes from the same state. This is tested in `test_crash_recovery_another_controller_takes_over`.
2. **Ownership = claim + heartbeat; mutual exclusion = lease.** `claim()` takes unowned or stale (heartbeat older than 90 s)
   deployments with one `UPDATE ... LIMIT`. Separately, `deploy_locks` (a lease with expiry) guarantees one active
   rollout per service+environment. A second deploy waits in `queued`.
3. **Inconclusive is not pass.** Missing data, NaN, or Prometheus down → `inconclusive`. A step needs the latest
   result of *every* check to be `pass`. If it can't get there within `hold + grace`, it rolls back with
   "could not verify health". The failure mode is "false rollback", never "false promotion".
4. **Compare against stable, not only absolutes.** Latency differs by endpoint and time of day, so `p99_latency_ratio`
   compares the canary's p99 with stable's p99 over the same window.
5. **Rollbacks are cheap to request and hard to block.** Humans and CI roll back immediately. Agents create a pending
   request. A failing rollback retries every tick, and only after 10 failures goes to `failed` for a human.
6. **Policies are snapshotted.** `deployments.plan_json` copies the steps at creation, so editing a policy never
   changes a rollout already in flight.
7. **Two databases.** A runaway app query (see `slow-leaderboard`) must not slow down the system that rolls it back.
8. **Least privilege everywhere.** The MySQL `deployer` user can't UPDATE or DELETE `audit_events`. App services can't
   run DDL. The Kubernetes ServiceAccount can manage Deployments only in the two app namespaces. The MCP token can't approve.

## Failure modes

| What fails | What happens | Where |
|---|---|---|
| Deployer pod dies mid-rollout | Other replica claims it after 90 s and resumes at the same step | `claim()`, `heartbeat()` |
| Both deployer pods down | Traffic stays at its current split (pods keep running); rollout resumes when one is back | by design |
| Prometheus unreachable | Checks are `inconclusive` → no promotion → rollback after grace | `evaluator.py` |
| Canary pods crash-loop | `apply_weight` times out waiting for readiness → rollback | `kube.py _wait_ready` |
| Kubernetes API errors during rollback | Retried every tick (10×), then `failed` + audit event | `_finish_rollback` |
| Two deploys of the same service | Second waits in `queued` (lease); same release twice → HTTP 409 | `deploy_locks`, API |
| Deploy during a freeze | HTTP 409; hotfix → needs a human `freeze_override` approval | `freeze_decision` |
| Unsafe migration | Blocked in CI and at the API (422); migration not applied | migration-checker |
| Apex API down / rate-limited | Ingest backs off with jitter; app keeps serving the last snapshots | `client.py` |
| Redis down | Profiles bypass the cache for 30 s (circuit breaker); slower, not broken | `cache.py` |
| Claude API down / bad output | Template explanation instead | `explainer/service.py` |
| A prompt injection in pod logs | Logs are wrapped as untrusted data; output must name the real metric and step or it's discarded | `rollback_v1.md`, `validate()` |

## Lessons from the first end-to-end run

The first full run on kind rolled the `500-on-profile` release back, but for the **wrong reason**: latency at 50%,
not errors at 10%. Two real bugs:
1. **Stable and canary shared a cache.** The Redis key was `profile:<id>` for both versions, so the canary mostly served
   responses that stable had computed, and its bug never reached its own metrics. Fixed with versioned keys
   (`profile:<version>:<id>`). Any cache, queue or shared state is a way for one version to hide another.
2. **Ratio checks need an absolute floor.** "2.2x slower" was 11 ms vs 5 ms: noise, but enough to roll back. Ratio checks
   now pass below `min_observed` (100 ms for p99), like Kayenta-style canary analysis.

`verify-e2e` now also asserts the bad release is caught **by the expected check**, not just caught.

## Lessons from the guided walkthrough

Running every piece by hand surfaced more real issues, all fixed:

| Found | Cause | Fix |
|---|---|---|
| 4 apex-ingest pods instead of 1 → API 429s, a leaderboard **deadlock**, every Predator row stored 4× | Helm values order: the env file's `replicas: 4` overrode the service's `replicas: 1` | service values load last; `strategy: Recreate` (never two writers); `INSERT IGNORE` + unique per-minute keys; deadlock retry |
| The Apex API key appeared in logs | key sent as a URL parameter, and httpx logs URLs | key in the `Authorization` header; httpx logging quieted |
| A **133 s hung request** and `RemoteDisconnected` errors during canary swaps, invisible to server metrics | pods stopped while clients still had keep-alive connections | `preStop` delay + uvicorn graceful shutdown |
| A memory leak passed every check at 10% | leaks are slow; the app can't log its own OOM kill | caught at 50% by `pod_restarts`; the explainer now gets the pod's `OOMKilled` status |
| AI summary cut off mid-sentence | `max_tokens` too low; the model spent most of it before writing | higher limit; reject answers whose `stop_reason` is `max_tokens` |
| AI said "10% of traffic" (really 25%) and "50%" (really 10%) | evidence carried plan labels, not facts | evidence carries the real pod ratio and the live step |
| Finished deployments left approvals "pending" | nothing closed them | approvals expire when a deployment ends |
| Local deploys showed up as `github-actions` in the audit log | `ship.sh` preferred the CI token | CI token only inside CI |
| Matchmaking could never pass a deploy with one tracked player | lobbies need 6 players | removed from the example app |

## Known limitations (and what I'd do at scale)

- **Weights are pod ratios.** With 4 replicas, "10%" is really 25%. At scale, use a mesh or gateway with weighted routing
  (Istio, Linkerd, Gateway API `HTTPRoute` weights) or Argo Rollouts, behind the same `TrafficManager` interface.
- **Helm drift.** After the first install, the deployer changes images directly, so `helm upgrade` would revert them. At scale the
  deployer would own the manifests (render the chart itself, or GitOps with Argo CD, where the deployer commits the new tag).
- **Single MySQL.** Fine for one team. At scale: managed MySQL (RDS/Aurora) with a replica for dashboards.
- **Statistics.** Thresholds plus "N failures in a row" is simple and explainable. With more traffic, a Mann-Whitney test of
  canary vs baseline (like Kayenta) handles noisy metrics better.
- **Polling.** The engine polls every 5 s. Fine for tens of rollouts; at hundreds, use Kubernetes watches and a work queue.
