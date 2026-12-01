#!/usr/bin/env bash
# build.sh <version> [bad_release] [service...]
#   build.sh 3f9c2ab                      -> every app service (from apps/*/services/*/service.yaml) + the deployer
#   build.sh 3f9c2ab-bad 500-on-profile profiles
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python; [ -x "$PY" ] || PY=python3
VERSION="${1:?version}"; BAD="${2:-}"; shift $(( $# >= 2 ? 2 : $# ))
SERVICES=("$@")
if [ ${#SERVICES[@]} -eq 0 ]; then
  SERVICES=($("$PY" tools/apps.py list | cut -f1) deployer)
fi

for svc in "${SERVICES[@]}"; do
  if [ "$svc" = "deployer" ]; then
    docker build -q -f platform/deployer/Dockerfile --build-arg APP_VERSION="$VERSION" -t "patchday/deployer:$VERSION" . >/dev/null
  else
    dir="$("$PY" tools/apps.py get "$svc" build_dir)"
    docker build -q -f docker/Dockerfile.service --build-arg SERVICE_DIR="$dir" \
      --build-arg APP_VERSION="$VERSION" --build-arg BAD_RELEASE="$BAD" -t "patchday/$svc:$VERSION" . >/dev/null
  fi
  [ "$svc" = "mock-apex-api" ] && docker tag "patchday/mock-apex-api:$VERSION" patchday/mock-apex-api:local
  echo "  built patchday/$svc:$VERSION${BAD:+  (BAD_RELEASE=$BAD)}"
done
