# Bad release: `matchmaking-timeout`

| | |
|---|---|
| Service | `matchmaking` |
| Caught by | `queue_timeout_rate` |
| Code | `services/matchmaking/app/matching.py`: `BAD` |

**The story.** Matching was tightened "for fairness" to a 50 RP window with no widening over time. Almost nobody is within 50 RP of five others, so tickets sit in the queue until they time out.

**Run it**

```bash
make loadgen            # terminal 1: traffic, so there is something to measure
make demo NAME=matchmaking-timeout   # terminal 2
```

Or from GitHub: **Actions → deploy → Run workflow → bad_release: matchmaking-timeout**.

**What should happen.** Tickets accepted by the canary are only matched by canary pods (`handled_by_version`). They time out after 90 s, and `queue_timeout_rate` jumps above 10%. Needs `make loadgen` running so players queue up.

**Where to look**
- `bin/pdctl status <id> --watch`: steps, latest check results and the rollback reason
- Grafana → *PatchDay · Canary vs Stable*: canary line vs stable line
- The PR / commit comment with the AI explanation (if GitHub and the Claude API are configured)
- Ask Claude (MCP): *"Why was the last matchmaking deployment rolled back?"*
