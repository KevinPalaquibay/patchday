# Bad release: `500-on-profile`

| | |
|---|---|
| Service | `profiles` |
| Caught by | `error_rate` |
| Code | `services/profiles/app/legends.py`: `_BAD_TABLE` |

**The story.** A "cleanup" PR rebuilt the legend-class table from an old launch-day spreadsheet, so every legend added after launch (Octane, Horizon, Catalyst...) is missing. Any profile with stats on a newer legend throws `KeyError`, which becomes HTTP 500.

**Run it**

```bash
make loadgen            # terminal 1: traffic, so there is something to measure
make demo NAME=500-on-profile   # terminal 2
```

Or from GitHub: **Actions → deploy → Run workflow → bad_release: 500-on-profile**.

**What should happen.** At **drop-in**, the canary's 5xx rate jumps far above the 1% limit. Two failed evaluations in a row (≈1 minute) trigger a rollback. The PR comment should quote the `KeyError` from the canary logs.

**Where to look**
- `bin/pdctl status <id> --watch`: steps, latest check results and the rollback reason
- Grafana → *PatchDay · Canary vs Stable*: canary line vs stable line
- The PR / commit comment with the AI explanation (if GitHub and the Claude API are configured)
- Ask Claude (MCP): *"Why was the last profiles deployment rolled back?"*
