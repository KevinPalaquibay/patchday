# Bad release: `slow-leaderboard`

| | |
|---|---|
| Service | `leaderboard` |
| Caught by | `p99_latency_ratio` |
| Code | `services/leaderboard/app/main.py`: `_live_leaderboard_bad` |

**The story.** Someone wanted "real-time" standings, so the RP board is computed live from raw snapshots with `WHERE YEARWEEK(captured_at, 3) = ...`. Wrapping the column in a function means MySQL can't use the index: full table scan on every request.

**Run it**

```bash
make loadgen            # terminal 1: traffic, so there is something to measure
make demo NAME=slow-leaderboard   # terminal 2
```

Or from GitHub: **Actions → deploy → Run workflow → bad_release: slow-leaderboard**.

**What should happen.** Nothing errors, so `error_rate` passes. p99 latency is compared with **stable's p99** and fails the 1.5× limit. Let ingest run for a while first (more snapshot rows make the scan slower). For your README, run `EXPLAIN` on both queries and screenshot the difference.

**Where to look**
- `bin/pdctl status <id> --watch`: steps, latest check results and the rollback reason
- Grafana → *PatchDay · Canary vs Stable*: canary line vs stable line
- The PR / commit comment with the AI explanation (if GitHub and the Claude API are configured)
- Ask Claude (MCP): *"Why was the last leaderboard deployment rolled back?"*
