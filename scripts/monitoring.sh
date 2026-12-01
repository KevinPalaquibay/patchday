#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null 2>&1 || true
helm repo update prometheus-community >/dev/null
helm upgrade --install kps prometheus-community/kube-prometheus-stack -n monitoring \
  -f deploy/observability/kube-prometheus-stack-values.yaml \
  --set grafana.adminPassword="${GRAFANA_ADMIN_PASSWORD:?run make env}" \
  --wait --timeout 10m

# Platform dashboards + each app's own dashboards
for f in deploy/observability/grafana/dashboards/*.json apps/*/dashboards/*.json; do
  name="patchday-dashboard-$(basename "$f" .json)"
  kubectl -n monitoring create configmap "$name" --from-file="$(basename "$f")=$f" --dry-run=client -o yaml \
    | kubectl label --local -f - grafana_dashboard=1 -o yaml | kubectl apply -f - >/dev/null
  echo "  dashboard $name"
done
