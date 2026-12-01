#!/usr/bin/env bash
# Save REAL Apex Legends Status API responses as fixtures (for tests + the mock).
# Respects the rate limit: one request per second.
set -euo pipefail
cd "$(dirname "$0")/.."          # -> apps/apex-tracker
: "${APEX_API_KEY:?APEX_API_KEY is empty in .env (SETUP.md step 2)}"
[ -f players.yaml ] || { echo "players.yaml missing: cp apps/apex-tracker/players.example.yaml apps/apex-tracker/players.yaml and edit it"; exit 1; }
OUT=services/mock-apex-api/fixtures
BASE=https://api.apexlegendsstatus.com

get() {  # get <file> <url>
  local code
  code=$(curl -s -o "$OUT/$1.tmp" -w '%{http_code}' -H "Authorization: $APEX_API_KEY" "$2")
  if [ "$code" = 200 ]; then mv "$OUT/$1.tmp" "$OUT/$1"; echo "  saved $1"; else echo "  HTTP $code for $1: $(head -c 200 "$OUT/$1.tmp")"; rm -f "$OUT/$1.tmp"; fi
  sleep 1
}

get predator.json    "$BASE/predator"
get maprotation.json "$BASE/maprotation?version=2"
get servers.json     "$BASE/servers"

python3 - <<'EOF' | while IFS=$'\t' read -r name platform; do
import re
text = open("players.yaml").read()
for block in re.split(r"\n\s*-\s+", "\n" + text)[1:]:
    name = re.search(r"name:\s*([^\s#]+)", block)
    plat = re.search(r"platform:\s*([^\s#]+)", block)
    if name and plat:
        print(f"{name.group(1)}\t{plat.group(1)}")
EOF
  lower="$(echo "$name" | tr '[:upper:]' '[:lower:]')"
  get "bridge_${lower}.json" "$BASE/bridge?player=$(python3 -c "import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1]))" "$name")&platform=$platform"
done
echo "Now run: make test   (the parser is tested against these real files)"
