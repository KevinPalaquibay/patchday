#!/usr/bin/env bash
# load.sh <version> [service...] : copy images into the kind nodes (kind can't see your local Docker images)
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python; [ -x "$PY" ] || PY=python3
VERSION="${1:?version}"; shift
SERVICES=("$@")
EXPLICIT=${#SERVICES[@]}
if [ ${#SERVICES[@]} -eq 0 ]; then
  SERVICES=($("$PY" tools/apps.py list | cut -f1) deployer)
fi
for svc in "${SERVICES[@]}"; do
  if [ "$EXPLICIT" -eq 0 ] && [ "$svc" != "deployer" ] && [ "$("$PY" tools/apps.py get "$svc" build)" = "external" ]; then
    echo "  skipping $svc (external image)"
    continue
  fi
  kind load docker-image "patchday/$svc:$VERSION" --name patchday >/dev/null
  echo "  loaded patchday/$svc:$VERSION"
done
if printf '%s\n' "${SERVICES[@]}" | grep -qx mock-apex-api; then
  kind load docker-image patchday/mock-apex-api:local --name patchday >/dev/null
fi
