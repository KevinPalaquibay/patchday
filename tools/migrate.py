#!/usr/bin/env python3
"""Tiny, dependency-light migration runner (pymysql only).

    python tools/migrate.py all                      # platform + every app in apps/*/db/migrations, every env
    python tools/migrate.py --database apex_tracker_prod --dir apps/apex-tracker/db/migrations
    python tools/migrate.py bootstrap-users          # least-privilege MySQL users

Why not Flyway/Alembic? This is 120 lines you can explain line by line in an
interview, and it does the two things that matter:
  1. Applied migrations are recorded (patchday_meta.schema_migrations) and never re-run.
  2. An applied file that was EDITED afterwards is detected by checksum and refused.

Connection settings come from env: MYSQL_HOST, MYSQL_PORT, MYSQL_ROOT_USER, MYSQL_ROOT_PASSWORD.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from pathlib import Path

VERSION_RE = re.compile(r"^V(\d+)__([\w-]+)\.sql$")
APP_ENVS = ("dev", "staging", "prod")
ROOT = Path(__file__).resolve().parent.parent


def app_migration_dirs() -> list[tuple[str, Path]]:
    """Each app under apps/ owns a database per environment: apps/apex-tracker -> apex_tracker_<env>."""
    return [(d.parent.parent.name.replace("-", "_"), d) for d in sorted(ROOT.glob("apps/*/db/migrations"))]


def connect(database: str | None = None):
    import pymysql
    from pymysql.constants import CLIENT

    return pymysql.connect(
        host=os.environ.get("MYSQL_HOST", "127.0.0.1"),
        port=int(os.environ.get("MYSQL_PORT", "3306")),
        user=os.environ.get("MYSQL_ROOT_USER", "root"),
        password=os.environ.get("MYSQL_ROOT_PASSWORD", "devpass"),
        database=database,
        client_flag=CLIENT.MULTI_STATEMENTS,
        autocommit=True,
        charset="utf8mb4",
    )


def discover(directory: Path) -> list[tuple[int, str, Path]]:
    found = []
    for path in sorted(directory.glob("*.sql")):
        match = VERSION_RE.match(path.name)
        if not match:
            raise SystemExit(f"Bad migration filename {path.name!r}: expected V<number>__<name>.sql")
        found.append((int(match.group(1)), match.group(2), path))
    versions = [v for v, _, _ in found]
    if len(versions) != len(set(versions)):
        raise SystemExit(f"Duplicate migration version numbers in {directory}")
    return sorted(found)


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ensure_meta(cur) -> None:
    cur.execute("CREATE DATABASE IF NOT EXISTS patchday_meta")
    cur.execute(
        """CREATE TABLE IF NOT EXISTS patchday_meta.schema_migrations (
             target_db   VARCHAR(64)  NOT NULL,
             version     INT          NOT NULL,
             name        VARCHAR(128) NOT NULL,
             checksum    CHAR(64)     NOT NULL,
             applied_at  DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
             PRIMARY KEY (target_db, version))"""
    )


def drain(cur) -> None:
    """With MULTI_STATEMENTS, every statement's result must be consumed."""
    while cur.nextset():
        pass


def migrate(database: str, directory: Path, dry_run: bool = False) -> int:
    migrations = discover(directory)
    conn = connect()
    applied_count = 0
    with conn.cursor() as cur:
        ensure_meta(cur)
        cur.execute(
            f"CREATE DATABASE IF NOT EXISTS `{database}` "
            "DEFAULT CHARACTER SET utf8mb4 DEFAULT COLLATE utf8mb4_0900_ai_ci"
        )
        cur.execute(
            "SELECT version, checksum FROM patchday_meta.schema_migrations WHERE target_db=%s",
            (database,),
        )
        applied = dict(cur.fetchall())

        for version, name, path in migrations:
            digest = checksum(path)
            if version in applied:
                if applied[version] != digest:
                    raise SystemExit(
                        f"{path.name} was already applied to {database} but has been EDITED since. "
                        "Applied migrations are immutable: revert the edit and add a new V<n> file."
                    )
                continue
            print(f"[{database}] applying {path.name}")
            if dry_run:
                continue
            cur.execute(f"USE `{database}`")
            cur.execute(path.read_text(encoding="utf-8"))
            drain(cur)
            cur.execute(
                "INSERT INTO patchday_meta.schema_migrations (target_db, version, name, checksum) "
                "VALUES (%s, %s, %s, %s)",
                (database, version, name, digest),
            )
            applied_count += 1
    conn.close()
    print(f"[{database}] up to date ({applied_count} applied)")
    return applied_count


def bootstrap_users() -> None:
    """Create least-privilege users. Passwords come from env (Kubernetes Secret / .env)."""
    users = {
        "app": os.environ.get("MYSQL_APP_PASSWORD"),
        "deployer": os.environ.get("MYSQL_DEPLOYER_PASSWORD"),
        "grafana_ro": os.environ.get("MYSQL_GRAFANA_PASSWORD"),
    }
    missing = [u for u, pw in users.items() if not pw]
    if missing:
        raise SystemExit(f"Missing password env vars for: {', '.join(missing)}")

    conn = connect()
    with conn.cursor() as cur:
        for user, password in users.items():
            cur.execute("CREATE USER IF NOT EXISTS %s@'%%' IDENTIFIED BY %s", (user, password))
            cur.execute("ALTER USER %s@'%%' IDENTIFIED BY %s", (user, password))

        # Apps: read/write their own databases only. No DDL.
        for app_db, _ in app_migration_dirs():
            for env in APP_ENVS:
                cur.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON `{app_db}_{env}`.* TO 'app'@'%'")

        # Deployer: SELECT/INSERT everywhere, UPDATE only where state changes.
        # audit_events gets no UPDATE/DELETE -> append-only enforced by MySQL itself.
        cur.execute("GRANT SELECT, INSERT ON patchday_platform.* TO 'deployer'@'%'")
        for table in ("deployments", "deployment_steps", "approvals", "ai_explanations", "releases",
                      "services", "rollout_policies", "analysis_checks"):
            cur.execute(f"GRANT UPDATE ON patchday_platform.`{table}` TO 'deployer'@'%'")
        cur.execute("GRANT UPDATE, DELETE ON patchday_platform.deploy_locks TO 'deployer'@'%'")
        cur.execute("GRANT DELETE ON patchday_platform.freeze_windows TO 'deployer'@'%'")

        # Grafana: read-only dashboards
        cur.execute("GRANT SELECT ON patchday_platform.* TO 'grafana_ro'@'%'")
        for app_db, _ in app_migration_dirs():
            for env in APP_ENVS:
                cur.execute(f"GRANT SELECT ON `{app_db}_{env}`.* TO 'grafana_ro'@'%'")
        cur.execute("FLUSH PRIVILEGES")
    conn.close()
    print("users ready: app, deployer, grafana_ro")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="migrate", choices=["migrate", "all", "bootstrap-users"])
    parser.add_argument("--database", help="target database, e.g. apex_tracker_prod")
    parser.add_argument("--dir", type=Path, help="migrations directory")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "bootstrap-users":
        bootstrap_users()
    elif args.command == "all":
        migrate("patchday_platform", ROOT / "db/platform/migrations", args.dry_run)
        for app_db, directory in app_migration_dirs():
            for env in APP_ENVS:
                migrate(f"{app_db}_{env}", directory, args.dry_run)
    else:
        if not args.database or not args.dir:
            parser.error("migrate needs --database and --dir (or use the 'all' command)")
        migrate(args.database, args.dir, args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
