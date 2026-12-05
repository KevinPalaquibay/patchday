#!/usr/bin/env bash
# build.sh <version> [bad_release] [service...]
#   build.sh 3f9c2ab                      -> every app service (from apps/*/services/*/service.yaml) + the deployer
#   build.sh 3f9c2ab-bad 500-on-profile profiles
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python; [ -x "$PY" ] || PY=python3
VERSION="${1:?version}"; BAD="${2:-}"; shift $(( $# >= 2 ? 2 : $# ))
SERVICES=("$@")
EXPLICIT=${#SERVICES[@]}
if [ ${#SERVICES[@]} -eq 0 ]; then
  SERVICES=($("$PY" tools/apps.py list | cut -f1) deployer)
fi

for svc in "${SERVICES[@]}"; do
  if [ "$svc" != "deployer" ] && [ "$("$PY" tools/apps.py get "$svc" build)" = "external" ]; then
    # Built in the app's own repository (e.g. a Java app with its own Dockerfile and CI).
    # PatchDay deploys the image by tag; it only checks the image exists locally.
    if [ "$EXPLICIT" -eq 0 ]; then
      echo "  skipping $svc (external image: build it in its own repo, then name it here)"
      continue
    fi
    if ! docker image inspect "patchday/$svc:$VERSION" >/dev/null 2>&1; then
      echo "  patchday/$svc:$VERSION not found: build it in the app's repo first (e.g. make image)" >&2
      exit 1
    fi
    echo "  using external image patchday/$svc:$VERSION"
    continue
  elif [ "$svc" = "deployer" ]; then
    docker build -q -f platform/deployer/Dockerfile --build-arg APP_VERSION="$VERSION" -t "patchday/deployer:$VERSION" . >/dev/null
  else
    dir="$("$PY" tools/apps.py get "$svc" build_dir)"
    docker build -q -f docker/Dockerfile.service --build-arg SERVICE_DIR="$dir" \
      --build-arg APP_VERSION="$VERSION" --build-arg BAD_RELEASE="$BAD" -t "patchday/$svc:$VERSION" . >/dev/null
  fi
  [ "$svc" = "mock-apex-api" ] && docker tag "patchday/mock-apex-api:$VERSION" patchday/mock-apex-api:local
  echo "  built patchday/$svc:$VERSION${BAD:+  (BAD_RELEASE=$BAD)}"
done
