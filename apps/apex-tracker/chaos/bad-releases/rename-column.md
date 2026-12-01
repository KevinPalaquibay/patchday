# Bad release: `rename-column` (blocked before deploy)

| | |
|---|---|
| Service | any |
| Caught by | `migration-checker` (before any traffic moves) |

**The story.** A PR renames `players.player_name` to `display_name`. During a canary, OLD pods still run
`SELECT player_name ...` against the same database, so the rename would break stable while the
canary looks fine.

**Run it**

```bash
git checkout -b demo/rename-column
cp apps/apex-tracker/chaos/bad-releases/V900__rename_player_name.sql apps/apex-tracker/db/migrations/
git add -A && git commit -m "demo: rename player_name"
make deploy SERVICE=profiles ENV=staging
```

**What should happen.** `migration-checker` prints `FAIL ... rename_column`. `ship.sh` refuses to apply
the migration, and the deployer rejects the release with HTTP 422 `blocked by migration-checker`.
It's recorded in `migration_checks` and the audit log. On a PR, the `ci / migration-check` job fails too.

**The safe way (expand/contract):**
1. `V901`: `ALTER TABLE players ADD COLUMN display_name VARCHAR(64) NULL;` then deploy code that writes both columns.
2. Backfill: `UPDATE players SET display_name = player_name WHERE display_name IS NULL;`
3. Deploy code that reads only `display_name`.
4. `V902`, with `-- patchday:allow drop_column reason="..."`: drop `player_name`.

**Clean up:** `git checkout main && git branch -D demo/rename-column`
