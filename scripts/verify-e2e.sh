#!/usr/bin/env bash
# Full end-to-end on the kind cluster (same as .github/workflows/e2e.yml):
#   make up -> traffic + auto-approver -> good release must SUCCEED -> bad release must be ROLLED BACK
# Leaves the cluster running so you can look around afterwards (make down to remove it).
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .env ] || { echo "run make env first"; exit 1; }

echo "━━━ 1/4 bring everything up"
make up

set -a; . ./.env; set +a
export PATCHDAY_TOKEN="$PATCHDAY_ADMIN_TOKEN"

echo "━━━ 2/4 background traffic + auto-approver (stands in for you)"
make loadgen > /tmp/patchday-loadgen.log 2>&1 &
LOAD_PID=$!
(
  while true; do
    for id in $(bin/pdctl --json approvals | .venv/bin/python -c 'import json,sys; [print(a["id"]) for a in json.load(sys.stdin)["approvals"] if a["approval_type"]=="promotion"]'); do
      bin/pdctl approve "$id" -m "verify-e2e auto-approve" >/dev/null
    done
    sleep 10
  done
) > /tmp/patchday-approver.log 2>&1 &
APPROVER_PID=$!
trap 'kill $LOAD_PID $APPROVER_PID 2>/dev/null || true' EXIT
sleep 60

last_status() {
  bin/pdctl --json ls --service "$1" --env prod -n 1 | .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["deployments"][0]["status"])'
}

echo "━━━ 3/4 good release must succeed"
# a fresh version tag = a new release of the same (good) code
make deploy SERVICE=profiles ENV=prod VERSION="good$(date +%H%M%S)" || true
good=$(last_status profiles); echo "  result: $good"

echo "━━━ 4/4 bad release (500-on-profile) must be rolled back"
make demo NAME=500-on-profile ENV=prod || true
bad=$(last_status profiles); echo "  result: $bad"
reason=$(bin/pdctl --json ls --service profiles --env prod -n 1 | .venv/bin/python -c 'import json,sys; print(json.load(sys.stdin)["deployments"][0]["rollback_reason"] or "")')
echo "  reason: $reason"

echo
echo "━━━ summary"
[ "$good" = succeeded ] && echo "  ✔ good release succeeded" || echo "  ✘ good release: $good"
[ "$bad" = rolled_back ] && echo "  ✔ bad release was rolled back" || echo "  ✘ bad release: $bad"
caught_right=0; case "$reason" in *error_rate*) caught_right=1 ;; esac
[ $caught_right = 1 ] && echo "  ✔ caught by error_rate (the right check)" || echo "  ✘ caught by the wrong check: $reason"
echo "  details: bin/pdctl ls   ·   Grafana http://localhost:30030"
[ "$good" = succeeded ] && [ "$bad" = rolled_back ] && [ $caught_right = 1 ]
