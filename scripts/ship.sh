#!/usr/bin/env bash
# ship.sh <service> <env> [bad_release] [version]
# Build -> load into kind -> check migrations -> run migrations -> ask the deployer to roll it out -> watch.
set -euo pipefail
cd "$(dirname "$0")/.."
SERVICE="${1:?service}"; ENV="${2:-prod}"; BAD="${3:-}"
SHA="$(git rev-parse --short HEAD 2>/dev/null || echo dev)"
VERSION="${4:-$SHA}"
[ -n "$BAD" ] && VERSION="${SHA}-${BAD}-$(date +%H%M%S)"
PY=.venv/bin/python; [ -x "$PY" ] || PY=python3

scripts/build.sh "$VERSION" "$BAD" "$SERVICE"
scripts/load.sh "$VERSION" "$SERVICE"

REPORT="$PWD/migration-report.json"
rm -f "$REPORT"
CHECK_OK=1
if git rev-parse -q --verify "${MIGRATION_BASE:-HEAD~1}" >/dev/null 2>&1; then
  (cd platform/migration-checker && "../../$PY" -m checker --base "${MIGRATION_BASE:-HEAD~1}" --out "$REPORT") || CHECK_OK=0
fi

APP_DIR="$($PY tools/apps.py get "$SERVICE" app_dir)"
APP_DB="$(basename "$APP_DIR" | tr '-' '_')"
if [ "$CHECK_OK" = 1 ]; then
  # Expand-phase migrations go out BEFORE the code that needs them.
  # Apps without db/migrations manage their own schema (e.g. Flyway on startup) and skip this.
  if [ -d "$APP_DIR/db/migrations" ]; then
    MYSQL_HOST=127.0.0.1 MYSQL_PORT=30306 $PY tools/migrate.py --database "${APP_DB}_${ENV}" --dir "$APP_DIR/db/migrations"
  fi
else
  echo "⚠ migration-checker found unsafe migrations: NOT applying them. The deployer will block this release."
fi

# Who is deploying? In GitHub Actions use the CI token (audit log: github-actions);
# on your laptop use your own admin token (audit log: kevin).
if [ -n "${GITHUB_ACTIONS:-}" ] || [ -n "${CI:-}" ]; then
  export PATCHDAY_TOKEN="${PATCHDAY_CI_TOKEN:?PATCHDAY_CI_TOKEN not set}"
else
  export PATCHDAY_TOKEN="${PATCHDAY_ADMIN_TOKEN:?run make env}"
fi
COMMIT="$(git rev-parse HEAD 2>/dev/null || echo 0000000)"
bin/pdctl deploy "$SERVICE" "$ENV" --version "$VERSION" --image "patchday/$SERVICE:$VERSION" \
  --commit "${COMMIT:0:40}" --migration-report "$REPORT" --wait
