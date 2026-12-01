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

if [ "$CHECK_OK" = 1 ]; then
  # Expand-phase migrations go out BEFORE the code that needs them
  MYSQL_HOST=127.0.0.1 MYSQL_PORT=30306 $PY tools/migrate.py --database "patchday_app_$ENV" --dir db/app/migrations
else
  echo "⚠ migration-checker found unsafe migrations: NOT applying them. The deployer will block this release."
fi

export PATCHDAY_TOKEN="${PATCHDAY_CI_TOKEN:-$PATCHDAY_ADMIN_TOKEN}"
COMMIT="$(git rev-parse HEAD 2>/dev/null || echo 0000000)"
bin/pdctl deploy "$SERVICE" "$ENV" --version "$VERSION" --image "patchday/$SERVICE:$VERSION" \
  --commit "${COMMIT:0:40}" --migration-report "$REPORT" --wait
