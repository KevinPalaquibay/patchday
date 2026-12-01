#!/usr/bin/env python3
"""Generate random API tokens for the deployer and print .env lines.

    python tools/gen_tokens.py >> .env

Roles:
  admin    - you: everything, including approvals
  ci       - GitHub Actions: create deployments, read status
  agent    - the MCP server: read everything, REQUEST rollbacks (never approve)
"""

import json
import secrets

tokens = {
    "admin": secrets.token_urlsafe(32),
    "ci": secrets.token_urlsafe(32),
    "agent": secrets.token_urlsafe(32),
}

table = {
    tokens["admin"]: {"actor": "kevin", "role": "admin", "actor_type": "human"},
    tokens["ci"]: {"actor": "github-actions", "role": "ci", "actor_type": "system"},
    tokens["agent"]: {"actor": "mcp:claude", "role": "agent", "actor_type": "ai_agent"},
}

print(f"PATCHDAY_ADMIN_TOKEN={tokens['admin']}")
print(f"PATCHDAY_CI_TOKEN={tokens['ci']}")
print(f"PATCHDAY_AGENT_TOKEN={tokens['agent']}")
print(f"DEPLOYER_API_TOKENS='{json.dumps(table)}'")
