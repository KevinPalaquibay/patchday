#!/usr/bin/env bash
# demo-bad-release.sh <name> [env]  — ship one of the staged bad releases and watch PatchDay catch it.
set -euo pipefail
cd "$(dirname "$0")/.."
NAME="${1:?usage: make demo NAME=<bad release>   (see chaos/bad-releases/)}"; ENV="${2:-}"
service_for() {
  case "$1" in
    500-on-profile|memory-leak) echo profiles ;;
    slow-leaderboard)           echo leaderboard ;;
    matchmaking-timeout)        echo matchmaking ;;
    no-backoff|upstream-schema) echo apex-ingest ;;
    *)                          echo "" ;;
  esac
}
if [ "$NAME" = "rename-column" ]; then
  echo "rename-column is a migration demo: see chaos/bad-releases/rename-column.md"; exit 1
fi
svc="$(service_for "$NAME")"
[ -n "$svc" ] || { echo "unknown bad release '$NAME'. Options: 500-on-profile memory-leak slow-leaderboard matchmaking-timeout no-backoff upstream-schema"; exit 1; }

# Ingest demos default to staging (mock API) so they never hammer the real Apex API
if [ -z "$ENV" ]; then [ "$svc" = apex-ingest ] && ENV=staging || ENV=prod; fi

echo "🎮 Shipping bad release '$NAME' to $svc in $ENV."
echo "   Tip: run 'make loadgen' in another terminal first so there is traffic to measure."
echo "   Watch: Grafana http://localhost:30030 → 'PatchDay · Canary vs Stable'"
scripts/ship.sh "$svc" "$ENV" "$NAME" || true
