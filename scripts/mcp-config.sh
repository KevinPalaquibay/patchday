#!/usr/bin/env bash
# Print the config to connect Claude Code or Claude Desktop to the PatchDay MCP server.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
: "${PATCHDAY_AGENT_TOKEN:?run make env first}"
PY="$ROOT/.venv/bin/python"

cat <<EOF
── Claude Code ─────────────────────────────────────────────────────
This repo already has .mcp.json. Export the token in the shell you start Claude Code from:

  export PATCHDAY_AGENT_TOKEN=$PATCHDAY_AGENT_TOKEN
  claude          # then type /mcp to check "patchday" is connected

── Claude Desktop ──────────────────────────────────────────────────
Settings → Developer → Edit Config, and add inside "mcpServers":

  "patchday": {
    "command": "$PY",
    "args": ["-m", "patchday_mcp.server"],
    "env": {
      "PATCHDAY_URL": "${PATCHDAY_URL:-http://localhost:30080}",
      "PATCHDAY_TOKEN": "$PATCHDAY_AGENT_TOKEN"
    }
  }

Then restart Claude Desktop and ask: "What happened to my last prod deployment?"
EOF
