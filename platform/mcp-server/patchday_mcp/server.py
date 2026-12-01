"""PatchDay MCP server: lets an AI assistant (Claude Code, Claude Desktop) see
and reason about deployments, and REQUEST rollbacks.

Guardrails, enforced by the deployer (not by this file, so they can't be
bypassed by editing it):
  * This server uses the `agent` token: read-only + rollback.request.
  * A rollback requested here is created as a PENDING approval. Nothing happens
    until a human runs `pdctl approve <id>`.
  * The deployer refuses approvals from any ai_agent principal, even if its
    role were misconfigured as admin.
Every call is in the audit log as actor `mcp:claude`.
"""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .client import DeployerClient, DeployerError

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)

server = MCPServer(
    name="patchday",
    instructions=(
        "Tools for the PatchDay progressive delivery platform (canary deployments with automatic rollback). "
        "PatchDay deploys apps (e.g. apex-tracker) made of services; list_services shows what's registered. "
        "Use the read tools to answer questions about deployments, failing health checks, freezes and DORA metrics. "
        "request_rollback only creates a request; a human must approve it. Never claim a rollback happened "
        "until get_deployment shows status rolled_back."
    ),
)
api = DeployerClient()


def _call(fn, *args, **kwargs) -> str:
    try:
        return json.dumps(fn(*args, **kwargs), indent=2, default=str)
    except DeployerError as exc:
        return f"error: {exc}"


@server.tool(annotations=READ)
def list_services() -> str:
    """Services registered with PatchDay, grouped by app, with their rollout strategy, steps and health checks per environment."""
    return _call(api.get, "/services")


@server.tool(annotations=READ)
def list_deployments(service: str | None = None, environment: str | None = None, status: str | None = None, limit: int = 10) -> str:
    """List recent deployments. Filter by service name (see list_services), environment (staging, prod) or status (queued, in_progress, awaiting_approval, succeeded, rolled_back, ...)."""
    return _call(api.get, "/deployments", service=service, environment=environment, status=status, limit=limit)


@server.tool(annotations=READ)
def get_deployment(deployment_id: int) -> str:
    """Full detail for one deployment: steps, recent health-check results, approvals, AI explanation and timeline."""
    return _call(api.get, f"/deployments/{deployment_id}")


@server.tool(annotations=READ)
def get_failed_checks(deployment_id: int) -> str:
    """Only the health checks that failed or were inconclusive for a deployment, newest first."""
    try:
        detail = api.get(f"/deployments/{deployment_id}")
    except DeployerError as exc:
        return f"error: {exc}"
    bad = [r for r in detail["recent_results"] if r["outcome"] != "pass"]
    return json.dumps({
        "deployment_id": deployment_id,
        "status": detail["deployment"]["status"],
        "rollback_reason": detail["deployment"].get("rollback_reason"),
        "non_passing_results": bad,
    }, indent=2, default=str)


@server.tool(annotations=READ)
def list_pending_approvals() -> str:
    """Approvals waiting for a human: promotions to the next canary step, freeze overrides, rollback requests."""
    return _call(api.get, "/approvals", decision="pending")


@server.tool(annotations=READ)
def list_freezes(environment: str | None = None) -> str:
    """Current and upcoming deploy freeze windows."""
    return _call(api.get, "/freezes", environment=environment)


@server.tool(annotations=READ)
def get_dora_metrics(environment: str = "prod", days: int = 30) -> str:
    """Delivery health: deploys per day, change failure rate, lead time and time to recover."""
    return _call(api.get, "/dora", environment=environment, days=days)


@server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False))
def request_rollback(deployment_id: int, reason: str) -> str:
    """Ask for a deployment to be rolled back. This does NOT roll back by itself: it creates a pending
    approval and returns the command a human must run to approve it. Give a specific reason that cites evidence."""
    return _call(api.post, f"/deployments/{deployment_id}/rollback", {"reason": reason})


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
