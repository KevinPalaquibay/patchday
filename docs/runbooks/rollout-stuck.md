# Runbook: a rollout isn't moving

```bash
bin/pdctl status <id>
```

| You see | Meaning | Do |
|---|---|---|
| `queued`, timeline says `waiting on lock` | Another deployment of this service/env is running | `bin/pdctl ls --service <svc>`; wait, or roll back the other one |
| `queued`, `waiting on freeze` | A freeze window is active | `bin/pdctl freeze ls`; redeploy with `--hotfix` if urgent (needs approval) |
| `queued`, `waiting on freeze_override` | Hotfix during a freeze | `bin/pdctl approvals` → `bin/pdctl approve <id>` |
| `awaiting_approval` | Prod pauses before `mid-game` | `bin/pdctl approvals` → approve or reject |
| `in_progress`, checks all `inconclusive` | No metrics for the canary | Is there traffic? (`make loadgen`) Is Prometheus up? (http://localhost:30090/targets) |
| `in_progress` for ages, no new timeline entries | No controller is driving it | `kubectl -n patchday-platform get pods`; a healthy replica adopts it ~90 s after the old owner stops |
| `paused` | Someone paused it | `bin/pdctl resume <id>` or `bin/pdctl rollback <id> -r "..."` |
| `failed` after `rollback.failed` | Rollback failed 10× (Kubernetes errors) | Fix by hand: `kubectl -n <ns> scale deploy/<svc> --replicas=<total>`, `kubectl -n <ns> delete deploy/<svc>-canary` |

Deployer logs: `kubectl -n patchday-platform logs deploy/deployer --tail=200`
