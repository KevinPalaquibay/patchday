# Bad release: `no-backoff`

| | |
|---|---|
| Service | `apex-ingest` |
| Caught by | `outbound_429_rate` |
| Code | `services/apex-ingest/app/ratelimit.py`: `bad_backoff_delay`, plus `client.py` |

**The story.** "Faster retries = fresher data!" The client retries immediately, ignores `Retry-After`, and skips its own rate limiter. One 429 becomes a storm of 429s, and on the real API this risks getting your key banned.

**Run it**

```bash
make loadgen            # terminal 1: traffic, so there is something to measure
make demo NAME=no-backoff   # terminal 2
```

Or from GitHub: **Actions → deploy → Run workflow → bad_release: no-backoff**.

**What should happen.** apex-ingest uses a **rolling** update (one worker, no traffic to split). The new version's 429 share goes over 2%, and it's rolled back to the previous image. **Run this demo in staging** (`ENV=staging`), which uses the mock API, so you never hammer the real one.

**Where to look**
- `bin/pdctl status <id> --watch`: steps, latest check results and the rollback reason
- Grafana → *PatchDay · Canary vs Stable*: canary line vs stable line
- The PR / commit comment with the AI explanation (if GitHub and the Claude API are configured)
- Ask Claude (MCP): *"Why was the last apex-ingest deployment rolled back?"*
