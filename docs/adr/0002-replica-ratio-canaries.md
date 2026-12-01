# ADR 0002: Our own rollout engine with replica-ratio canaries (not Argo Rollouts, no mesh)

**Status:** accepted

## Context
Options for splitting traffic:
1. **Service mesh / gateway weights** (Istio, Linkerd, Gateway API): exact percentages, but another large system to run.
2. **Argo Rollouts**: excellent and production-grade, but it hides the parts this project exists to learn
   (state machine, analysis, locking, crash recovery).
3. **Replica ratio**: one Service selects `app=<svc>`; a stable and a canary Deployment run side by side;
   traffic splits by pod count.

## Decision
Option 3, behind a `TrafficManager` interface (`prepare / apply_weight / promote / rollback`), with our own engine.

## Consequences
- 👍 Runs on any Kubernetes, including kind on a laptop. Every moving part is visible and testable.
- 👍 Swapping in option 1 or 2 later means writing one new `TrafficManager`; the engine doesn't change.
- 👎 Weights are approximate: with 4 replicas, 10% → 1 pod = 25%. Small percentages need more replicas.
- 👎 Weights are per request, not sticky per user. A player can hit canary then stable.
  Matchmaking avoids the worst case by pinning each ticket to the version that accepted it (`handled_by_version`).
