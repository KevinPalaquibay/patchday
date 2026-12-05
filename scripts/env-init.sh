#!/usr/bin/env bash
# Create .env from .env.example and fill every EMPTY generated value.
# Never overwrites a value you already set.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .env ] || cp .env.example .env

rand() { python3 -c "import secrets; print(secrets.token_urlsafe(18))"; }
set_if_empty() {
  local key="$1" value="$2"
  if grep -qE "^${key}=$" .env || grep -qE "^${key}=[[:space:]]*#" .env; then
    python3 - "$key" "$value" <<'EOF'
import re, sys
key, value = sys.argv[1], sys.argv[2]
text = open(".env").read()
text = re.sub(rf"^{key}=.*$", lambda m: f"{key}={value}", text, count=1, flags=re.M)
open(".env", "w").write(text)
EOF
  fi
}

# Keys added after your .env was created get an empty line first, so they can be filled below.
for key in POSTGRES_PASSWORD; do
  grep -qE "^${key}=" .env || echo "${key}=" >> .env
done

for key in POSTGRES_PASSWORD MYSQL_ROOT_PASSWORD MYSQL_APP_PASSWORD MYSQL_DEPLOYER_PASSWORD MYSQL_GRAFANA_PASSWORD GRAFANA_ADMIN_PASSWORD; do
  set_if_empty "$key" "$(rand)"
done

if grep -qE "^PATCHDAY_ADMIN_TOKEN=$" .env; then
  tokens="$(python3 tools/gen_tokens.py)"
  while IFS= read -r line; do
    key="${line%%=*}"; value="${line#*=}"
    set_if_empty "$key" "$value"
  done <<< "$tokens"
fi

echo "✔ .env ready. Still to fill in by hand (see SETUP.md):"
for key in APEX_API_KEY GITHUB_REPO GITHUB_TOKEN ANTHROPIC_API_KEY; do
  if grep -qE "^${key}=[[:space:]]*($|#)" .env; then echo "   - $key"; fi
done
