#!/usr/bin/env bash
# Register every app service with the platform (rollout steps + health checks).
# Idempotent: run it again after editing a service.yaml.
set -euo pipefail
cd "$(dirname "$0")/.."
echo -n "  waiting for the deployer API"
for _ in $(seq 1 30); do
  curl -sf http://localhost:30080/healthz >/dev/null && break
  echo -n "."; sleep 2
done; echo
bin/pdctl service register apps/*/services/*/service.yaml
