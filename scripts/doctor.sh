#!/usr/bin/env bash
# Checks tools, versions, Docker memory and .env values. Safe to run any time.
set -uo pipefail
cd "$(dirname "$0")/.."
ok=0
pass() { echo "  ✔ $1"; }
fail() { echo "  ✘ $1"; ok=1; }
warn() { echo "  ! $1"; }

echo "Tools"
for tool in python3 docker kind kubectl helm git; do
  if command -v "$tool" >/dev/null; then pass "$tool ($($tool version --short 2>/dev/null || $tool --version 2>/dev/null | head -1))"; else fail "$tool not installed (see SETUP.md step 1)"; fi
done
PYBIN="$(command -v python3.12 || command -v python3)"
"$PYBIN" -c 'import sys; sys.exit(0 if sys.version_info >= (3,12) else 1)' && pass "python 3.12+ ($PYBIN)" || fail "python 3.12+ required: brew install python@3.12"
if docker info >/dev/null 2>&1; then
  mem=$(docker info --format '{{.MemTotal}}' 2>/dev/null || echo 0)
  gb=$((mem / 1024 / 1024 / 1024))
  [ "$gb" -ge 7 ] && pass "Docker memory ${gb} GB" || warn "Docker has ${gb} GB; give it 8 GB (Docker Desktop → Settings → Resources)"
else
  fail "Docker is not running (start Docker Desktop)"
fi
if [ -x .venv/bin/python ]; then
  .venv/bin/python -c 'import sys; sys.exit(0 if sys.version_info >= (3,12) else 1)' && pass ".venv ($(.venv/bin/python --version))" || fail ".venv uses old Python: rm -rf .venv && make setup"
else fail ".venv missing: run make setup"; fi
command -v kind >/dev/null && kind get clusters 2>/dev/null | grep -qx patchday && pass "kind cluster 'patchday' exists" || warn "no kind cluster yet (make up creates it)"

echo ".env"
if [ ! -f .env ]; then fail ".env missing: run make env"; else
  set -a; . ./.env; set +a
  [ -n "${APEX_API_KEY:-}" ] && pass "APEX_API_KEY set" || warn "APEX_API_KEY empty: prod will use the mock API (SETUP.md step 2)"
  [ -n "${GITHUB_TOKEN:-}" ] && [ -n "${GITHUB_REPO:-}" ] && pass "GitHub PR comments configured" || warn "GITHUB_TOKEN/GITHUB_REPO empty: no PR comments (step 4)"
  [ -n "${ANTHROPIC_API_KEY:-}" ] && pass "ANTHROPIC_API_KEY set" || warn "ANTHROPIC_API_KEY empty: rollback explanations use a template (step 5)"
  [ -n "${DEPLOYER_API_TOKENS:-}" ] && pass "deployer tokens generated" || fail "tokens missing: run make env"
  [ -f apps/apex-tracker/players.yaml ] && pass "apps/apex-tracker/players.yaml exists" || warn "players.yaml missing: cp apps/apex-tracker/players.example.yaml apps/apex-tracker/players.yaml and edit it"
  if [ -n "${APEX_API_KEY:-}" ] && command -v curl >/dev/null; then
    code=$(curl -s -o /dev/null -w '%{http_code}' "https://api.apexlegendsstatus.com/predator?auth=${APEX_API_KEY}")
    [ "$code" = "200" ] && pass "Apex API key works" || warn "Apex API returned HTTP $code for your key"
  fi
fi
exit $ok
