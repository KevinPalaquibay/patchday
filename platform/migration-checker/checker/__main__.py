"""CLI used by CI.

    python -m checker --base origin/main --out migration-report.json
    python -m checker --files apps/apex-tracker/db/migrations/V002__add_column.sql

Checks migration files ADDED in this change. Also fails if an existing
migration file was EDITED (applied migrations are immutable; tools/migrate.py
refuses them too, but CI should catch it first).
Exit code 1 if anything is not backward compatible.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from .rules import check_sql

# ":(top,glob)" makes git match from the repo root no matter which folder the checker runs in.
# Plain relative pathspecs silently matched NOTHING when run from platform/migration-checker
# (ship.sh and CI both do), so every migration was reported as "no migration changes".
MIGRATION_PATHSPECS = (":(top,glob)db/platform/migrations/*.sql", ":(top,glob)apps/*/db/migrations/*.sql")


def repo_root() -> Path:
    out = subprocess.run(["git", "rev-parse", "--show-toplevel"], check=True, capture_output=True, text=True).stdout
    return Path(out.strip())


def changed_files(base: str) -> tuple[list[str], list[str]]:
    out = subprocess.run(
        ["git", "diff", "--name-status", f"{base}...HEAD", "--", *MIGRATION_PATHSPECS],
        check=True, capture_output=True, text=True, cwd=repo_root(),
    ).stdout
    added, modified = [], []
    for line in out.splitlines():
        status, _, path = line.partition("\t")
        if not path.endswith(".sql"):
            continue
        (added if status.startswith("A") else modified).append(path.split("\t")[-1])
    return added, modified


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", help="git ref to diff against, e.g. origin/main")
    parser.add_argument("--files", nargs="*", default=[])
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)

    added, modified = list(args.files), []
    if args.base:
        a, m = changed_files(args.base)
        added += a
        modified += m

    report = []
    for path in modified:
        report.append({"file": path, "backward_compatible": False, "violations": [
            {"rule": "edited_applied_migration", "line": 0, "statement": "",
             "detail": "migrations are immutable once merged; add a new V<n>__ file instead"}]})
    root = repo_root() if args.base else Path.cwd()
    for path in added:
        file = Path(path) if Path(path).is_absolute() or not args.base or path in args.files else root / path
        violations = check_sql(file.read_text(encoding="utf-8"))
        report.append({"file": path, "backward_compatible": not violations, "violations": [v.as_dict() for v in violations]})

    for item in report:
        mark = "OK  " if item["backward_compatible"] else "FAIL"
        print(f"{mark} {item['file']}")
        for v in item["violations"]:
            print(f"      line {v['line']}: {v['rule']}: {v['detail']}")
    if not report:
        print("no migration changes")
    if args.out:
        args.out.write_text(json.dumps(report, indent=2))
    return 0 if all(i["backward_compatible"] for i in report) else 1


if __name__ == "__main__":
    sys.exit(main())
