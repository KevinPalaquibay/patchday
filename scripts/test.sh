#!/usr/bin/env bash
# Each package has its own `app` package, so run pytest once per package directory.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PY:-$ROOT/.venv/bin/python}"
case "$PY" in /*) ;; */*) PY="$ROOT/$PY" ;; esac
[ -x "$PY" ] || PY=python3

PACKAGES=(
  apps/apex-tracker/services/mock-apex-api
  apps/apex-tracker/services/apex-ingest
  apps/apex-tracker/services/profiles
  apps/apex-tracker/services/leaderboard
  platform/deployer
  platform/explainer
  platform/migration-checker
  platform/mcp-server
)
failed=()
for pkg in "${PACKAGES[@]}"; do
  [ -d "$ROOT/$pkg/tests" ] || continue
  echo "── $pkg"
  (cd "$ROOT/$pkg" && "$PY" -m pytest -q -p no:cacheprovider tests "$@")
  code=$?
  # 5 = "no tests collected" (e.g. -k integration in a package without integration tests)
  if [ $code -ne 0 ] && [ $code -ne 5 ]; then failed+=("$pkg"); fi
done
echo "── lint (ruff, same as CI)"
(cd "$ROOT" && "$PY" -m ruff check .) || failed+=("lint")
echo
if [ ${#failed[@]} -eq 0 ]; then echo "✔ all tests passed"; else echo "✘ failed: ${failed[*]}"; exit 1; fi
