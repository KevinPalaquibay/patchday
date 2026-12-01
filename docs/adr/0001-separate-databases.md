# ADR 0001: Separate databases for the platform and the app

**Status:** accepted

## Context
The deployer must be able to roll back a release *especially* when that release is hurting the database
(`slow-leaderboard` does full table scans; a bad migration can lock tables).

## Decision
`patchday_platform` holds deploy state. Each app has its own database per environment (`apex_tracker_<env>`). They use different MySQL users:
`app` can't touch the platform DB, and `deployer` can't touch app data.

## Consequences
- 👍 Blast radius: an app incident can't corrupt or block deploy state. Staging data can't leak into prod.
- 👍 Grants are simple to reason about.
- 👎 Locally they share one MySQL *server*, so CPU and IO are still shared. In production they'd be separate instances.
- 👎 Cross-DB joins (Grafana) use fully qualified names (`apex_tracker_prod.players`).
