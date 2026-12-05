#!/usr/bin/env bash
# Create/refresh Kubernetes Secrets from .env (already loaded into the environment by make).
set -euo pipefail
: "${MYSQL_ROOT_PASSWORD:?run make env first}"

apply_secret() {  # namespace name key=value...
  local ns="$1" name="$2"; shift 2
  local args=()
  for kv in "$@"; do args+=("--from-literal=$kv"); done
  kubectl -n "$ns" create secret generic "$name" "${args[@]}" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  echo "  secret $ns/$name"
}

apply_secret patchday-infra patchday-secrets "MYSQL_ROOT_PASSWORD=$MYSQL_ROOT_PASSWORD" \
  "POSTGRES_PASSWORD=${POSTGRES_PASSWORD:-}"

# App secrets. Values that aren't set stay empty; apps treat empty as "feature off".
# RT_PLAYERS lives here (not in Helm values) so gamer tags never land in this public repo.
for ns in patchday-staging patchday-prod; do
  apply_secret "$ns" patchday-secrets "MYSQL_PASSWORD=$MYSQL_APP_PASSWORD" "APEX_API_KEY=${APEX_API_KEY:-dev-key}" \
    "POSTGRES_PASSWORD=${POSTGRES_PASSWORD:-}" \
    "ANTHROPIC_API_KEY=${ANTHROPIC_API_KEY:-}" "RT_CHAT_PROVIDER=${RT_CHAT_PROVIDER:-none}" \
    "DISCORD_BOT_TOKEN=${DISCORD_BOT_TOKEN:-}" "DISCORD_CHANNEL_ID=${DISCORD_CHANNEL_ID:-}" \
    "RT_PLAYERS=${RT_PLAYERS:-StabbedZombie:PS4}"
done

apply_secret patchday-platform patchday-secrets \
  "MYSQL_PASSWORD=$MYSQL_DEPLOYER_PASSWORD" \
  "DEPLOYER_API_TOKENS=$DEPLOYER_API_TOKENS" \
  "GITHUB_TOKEN=${GITHUB_TOKEN:-}" "GITHUB_REPO=${GITHUB_REPO:-}" \
  "ANTHROPIC_API_KEY=${ANTHROPIC_API_KEY:-}" "ANTHROPIC_MODEL=${ANTHROPIC_MODEL:-claude-haiku-5-5}" \
  "EXPLAINER_PERSONA=${EXPLAINER_PERSONA:-professional}"

apply_secret monitoring patchday-grafana "MYSQL_GRAFANA_PASSWORD=$MYSQL_GRAFANA_PASSWORD"
