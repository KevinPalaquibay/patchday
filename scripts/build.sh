#!/usr/bin/env bash
# build.sh <version> [bad_release] [service...]
#   build.sh 3f9c2ab                      -> all images, tag 3f9c2ab
#   build.sh 3f9c2ab-bad 500-on-profile profiles
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION="${1:?version}"; BAD="${2:-}"; shift $(( $# >= 2 ? 2 : $# ))
SERVICES=("$@")
[ ${#SERVICES[@]} -eq 0 ] && SERVICES=(profiles leaderboard matchmaking apex-ingest mock-apex-api deployer)

for svc in "${SERVICES[@]}"; do
  if [ "$svc" = "deployer" ]; then
    docker build -q -f platform/deployer/Dockerfile --build-arg APP_VERSION="$VERSION" -t "patchday/deployer:$VERSION" . >/dev/null
  else
    docker build -q -f docker/Dockerfile.service --build-arg SERVICE_DIR="services/$svc" \
      --build-arg APP_VERSION="$VERSION" --build-arg BAD_RELEASE="$BAD" -t "patchday/$svc:$VERSION" . >/dev/null
  fi
  [ "$svc" = "mock-apex-api" ] && docker tag "patchday/mock-apex-api:$VERSION" patchday/mock-apex-api:local
  echo "  built patchday/$svc:$VERSION${BAD:+  (BAD_RELEASE=$BAD)}"
done
