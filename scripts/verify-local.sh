#!/usr/bin/env bash
# Everything GitHub CI does, on your machine, before you push:
#   1. unit tests            2. migrations + integration tests on a real MySQL (throwaway container)
#   3. migration checker     4. helm lint/template      5. docker compose smoke test (real HTTP + real DB)
# Usage: make verify-local            (or: scripts/verify-local.sh --skip-compose)
set -uo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python
[ -x "$PY" ] || { echo "run make setup first"; exit 1; }
SKIP_COMPOSE=0; [ "${1:-}" = "--skip-compose" ] && SKIP_COMPOSE=1

results=()
stage() { echo; echo "━━━ $1"; }
record() { if [ "$2" = 0 ]; then results+=("✔ $1"); else results+=("✘ $1"); fi; }

# 1 ─ unit tests
stage "1/5 unit tests"
PY="$PY" scripts/test.sh; record "unit tests" $?

# 2 ─ real MySQL: migrations twice (2nd must be a no-op) + integration tests
stage "2/5 MySQL 8.4: migrations + integration tests"
IT_PORT=33306; IT_PW=verify-root; NAME=patchday-verify-mysql
docker rm -f "$NAME" >/dev/null 2>&1
docker run -d --name "$NAME" -e MYSQL_ROOT_PASSWORD="$IT_PW" -p "$IT_PORT:3306" mysql:8.4 >/dev/null
export MYSQL_HOST=127.0.0.1 MYSQL_PORT=$IT_PORT MYSQL_ROOT_PASSWORD=$IT_PW
echo -n "  waiting for MySQL"
for _ in $(seq 1 60); do
  "$PY" -c "import pymysql;pymysql.connect(host='127.0.0.1',port=$IT_PORT,user='root',password='$IT_PW')" 2>/dev/null && break
  echo -n "."; sleep 2
done; echo
"$PY" tools/migrate.py all && "$PY" tools/migrate.py all | grep -q "(0 applied)"
mig=$?; record "migrations apply cleanly + are idempotent" $mig
if [ $mig = 0 ]; then
  PATCHDAY_IT_MYSQL=1 PY="$PY" scripts/test.sh -k integration; record "integration tests (real MySQL)" $?
  MYSQL_APP_PASSWORD=a MYSQL_DEPLOYER_PASSWORD=b MYSQL_GRAFANA_PASSWORD=c "$PY" tools/migrate.py bootstrap-users >/dev/null
  record "least-privilege users" $?
fi
docker rm -f "$NAME" >/dev/null 2>&1
unset MYSQL_HOST MYSQL_PORT MYSQL_ROOT_PASSWORD

# 3 ─ migration checker on all migration files
stage "3/5 migration checker"
make -s check-migrations >/dev/null; record "migration checker" $?

# 4 ─ helm
stage "4/5 helm lint + template"
helm_ok=0
helm lint deploy/helm/charts/deployer >/dev/null || helm_ok=1
for env in staging prod; do
  for svc in $("$PY" tools/apps.py list | awk -F'\t' '$4 == "yes" {print $1}'); do
    app_dir="$("$PY" tools/apps.py get "$svc" app_dir)"
    helm template "$svc" deploy/helm/charts/patchday-service -f "$app_dir/helm/env-$env.yaml" \
      -f "$("$PY" tools/apps.py get "$svc" helm_values)" >/dev/null || { echo "  ✘ $svc/$env"; helm_ok=1; }
  done
done
helm template deployer deploy/helm/charts/deployer -n patchday-platform >/dev/null || helm_ok=1
record "helm charts render" $helm_ok

# 5 ─ compose smoke test
if [ $SKIP_COMPOSE = 0 ]; then
  stage "5/5 docker compose smoke test (builds images; first run ~5 min)"
  docker compose down -v >/dev/null 2>&1
  if docker compose up --build -d >/dev/null 2>compose.err; then
    "$PY" tools/smoke_compose.py; record "compose smoke test (app + deployer)" $?
  else
    cat compose.err; record "compose build/up" 1
  fi
  rm -f compose.err
  [ "${KEEP_COMPOSE:-0}" = 1 ] || docker compose down -v >/dev/null 2>&1
fi

echo; echo "━━━ summary"
printf '  %s\n' "${results[@]}"
printf '%s\n' "${results[@]}" | grep -q "✘" && { echo; echo "Something failed: paste me the section above it."; exit 1; }
echo; echo "✔ Everything passed locally. Next: make verify-e2e (full kind run), then push to GitHub."
