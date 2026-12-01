#!/usr/bin/env bash
# load.sh <version> [service...] : copy images into the kind nodes (kind has no access to your local Docker images)
set -euo pipefail
VERSION="${1:?version}"; shift
SERVICES=("$@")
[ ${#SERVICES[@]} -eq 0 ] && SERVICES=(profiles leaderboard matchmaking apex-ingest mock-apex-api deployer)
for svc in "${SERVICES[@]}"; do
  kind load docker-image "patchday/$svc:$VERSION" --name patchday >/dev/null
  echo "  loaded patchday/$svc:$VERSION"
done
if printf '%s\n' "${SERVICES[@]}" | grep -qx mock-apex-api; then
  kind load docker-image patchday/mock-apex-api:local --name patchday >/dev/null
fi
