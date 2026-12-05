#!/usr/bin/env bash
# First install (bootstrap) of every app service, read from apps/*/services/*/service.yaml.
# After this, ship changes THROUGH THE DEPLOYER (make deploy / GitHub Actions), not Helm.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python; [ -x "$PY" ] || PY=python3
VERSION="${1:?version}"

# App infrastructure (things that aren't rolled out with canaries)
for manifest in apps/*/k8s/*.yaml; do
  [ -f "$manifest" ] && kubectl apply -f "$manifest" >/dev/null && echo "  applied $manifest"
done
kubectl -n patchday-infra rollout status deploy/mock-apex-api --timeout=120s >/dev/null 2>&1 || true
kubectl -n patchday-infra rollout status statefulset/postgres --timeout=180s >/dev/null 2>&1 || true

for svc in $("$PY" tools/apps.py list | awk -F'\t' '$4 == "yes" {print $1}'); do
  app="$("$PY" tools/apps.py get "$svc" app)"
  app_dir="$("$PY" tools/apps.py get "$svc" app_dir)"
  values="$("$PY" tools/apps.py get "$svc" helm_values)"
  node_port="$("$PY" tools/apps.py get "$svc" node_port)"
  real_api="$("$PY" tools/apps.py get "$svc" helm_values_prod_real_api)"
  svc_version="$VERSION"
  if [ "$("$PY" tools/apps.py get "$svc" build)" = "external" ]; then
    if [ -z "${EXTERNAL_VERSION:-}" ]; then
      echo "  skipping $svc (external image: rerun with EXTERNAL_VERSION=<its image tag>)"
      continue
    fi
    svc_version="$EXTERNAL_VERSION"
  fi
  for env in staging prod; do
    if helm -n "patchday-$env" status "$svc" >/dev/null 2>&1; then
      echo "  $svc/$env already installed (skipping; use the deployer to ship new versions)"
      continue
    fi
    # Order matters: later files win. Environment defaults first, then the service's own
    # values (so e.g. apex-ingest's replicas: 1 beats prod's replicas: 4).
    args=(-f "$app_dir/helm/env-$env.yaml" -f "$values")
    if [ "$env" = prod ] && [ -n "$node_port" ]; then args+=(--set "nodePort=$node_port"); fi
    if [ "$env" = prod ] && [ -n "$real_api" ] && [ -n "${APEX_API_KEY:-}" ]; then
      args+=(-f "$real_api"); echo "  $svc/prod will poll the REAL Apex API"
    fi
    helm install "$svc" deploy/helm/charts/patchday-service -n "patchday-$env" \
      "${args[@]}" --set image.tag="$svc_version" --set version="$svc_version" --wait --timeout 4m >/dev/null
    echo "  installed $svc/$env @ $svc_version  (app: $app)"
  done
done
