# Bad release: `upstream-schema`

| | |
|---|---|
| Service | `apex-ingest` |
| Caught by | `parse_errors` |
| Code | `services/apex-ingest/app/parser.py`: `parse_bridge` |

**The story.** The parser was "updated" for a field rename that never happened (`rankScore` → `rankPoints`). Every player now fails to parse.

**Run it**

```bash
make loadgen            # terminal 1: traffic, so there is something to measure
make demo NAME=upstream-schema   # terminal 2
```

Or from GitHub: **Actions → deploy → Run workflow → bad_release: upstream-schema**.

**What should happen.** `apex_ingest_parse_errors_total` goes above 0 and the rolling update is reverted. The old snapshots are untouched because the bad version wrote nothing.

**Where to look**
- `bin/pdctl status <id> --watch`: steps, latest check results and the rollback reason
- Grafana → *PatchDay · Canary vs Stable*: canary line vs stable line
- The PR / commit comment with the AI explanation (if GitHub and the Claude API are configured)
- Ask Claude (MCP): *"Why was the last apex-ingest deployment rolled back?"*
