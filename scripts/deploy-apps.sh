#!/usr/bin/env bash
# First install (bootstrap) of each app service with Helm. After this, ship
# changes THROUGH THE DEPLOYER (make deploy / GitHub Actions), not Helm.
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION="${1:?version}"
nodeport_for() { case "$1" in profiles) echo 30081;; leaderboard) echo 30082;; matchmaking) echo 30083;; *) echo "";; esac; }

kubectl -n patchday-infra rollout status deploy/mock-apex-api --timeout=120s >/dev/null 2>&1 || true

for env in staging prod; do
  for svc in profiles leaderboard matchmaking apex-ingest; do
    extra=()
    np="$(nodeport_for "$svc")"
    if [ "$env" = prod ] && [ -n "$np" ]; then extra+=(--set "nodePort=$np"); fi
    if [ "$env" = prod ] && [ "$svc" = apex-ingest ] && [ -n "${APEX_API_KEY:-}" ]; then
      extra+=(-f deploy/helm/values/apex-ingest-prod.yaml)
      echo "  apex-ingest/prod will poll the REAL Apex API"
    fi
    if helm -n "patchday-$env" status "$svc" >/dev/null 2>&1; then
      echo "  $svc/$env already installed (skipping; use the deployer to ship new versions)"
      continue
    fi
    helm install "$svc" deploy/helm/charts/patchday-service -n "patchday-$env" \
      -f "deploy/helm/values/$svc.yaml" -f "deploy/helm/values/env-$env.yaml" \
      --set image.tag="$VERSION" --set version="$VERSION" ${extra[@]+"${extra[@]}"} --wait --timeout 4m >/dev/null
    echo "  installed $svc/$env @ $VERSION"
  done
done
