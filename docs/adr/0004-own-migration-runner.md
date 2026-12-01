# ADR 0004: A small migration runner + an expand/contract checker

**Status:** accepted

## Context
Canary deploys mean old and new code share one database. The dangerous moment is a schema change that the old code
can't handle (rename, drop, NOT NULL without default).

## Decision
- `tools/migrate.py` (about 120 lines): ordered `V<n>__name.sql` files, recorded with checksums in
  `patchday_meta.schema_migrations`. Editing an already-applied file is refused.
- `platform/migration-checker`: static rules on new migration files, run in CI on PRs and again by `ship.sh`; the
  report is sent to the deployer, which refuses incompatible releases (HTTP 422).
- Intentional contract steps are allowed with an explicit annotation that needs a real reason:
  `-- patchday:allow drop_column reason="..."`.

## Consequences
- 👍 Every line is explainable; the rules are exactly the expand/contract pattern.
- 👎 Regex rules can be fooled by unusual SQL. A real system would parse SQL (e.g. sqlglot) or use a tool like
  gh-ost / pt-online-schema-change for big tables.
- 👎 No down-migrations, on purpose: roll *forward* with a new migration.
