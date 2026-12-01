# Bad release: `memory-leak`

| | |
|---|---|
| Service | `profiles` |
| Caught by | `pod_restarts` |
| Code | `services/profiles/app/main.py`: `_leaky_cache` |

**The story.** An "optimization" caches 256 KB per request in a module-level list and never frees it.

**Run it**

```bash
make loadgen            # terminal 1: traffic, so there is something to measure
make demo NAME=memory-leak   # terminal 2
```

Or from GitHub: **Actions → deploy → Run workflow → bad_release: memory-leak**.

**What should happen.** Canary memory climbs until it hits the 192 Mi limit and the pod is **OOMKilled**. The first restart fails `pod_restarts < 1`. In Grafana, watch the canary's restart count go up while stable stays at zero.

**Where to look**
- `bin/pdctl status <id> --watch`: steps, latest check results and the rollback reason
- Grafana → *PatchDay · Canary vs Stable*: canary line vs stable line
- The PR / commit comment with the AI explanation (if GitHub and the Claude API are configured)
- Ask Claude (MCP): *"Why was the last profiles deployment rolled back?"*
