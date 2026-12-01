# ADR 0003: What AI is allowed to do

**Status:** accepted

## Context
AI is used in two places:
1. **Explainer:** writes the PR comment after a rollback.
2. **MCP server:** lets an assistant (Claude Code / Desktop) inspect deployments and act.

An assistant that can change production is useful, and risky (wrong conclusions, prompt injection via logs).

## Decision
- **The assistant can read everything and *request* a rollback. It can never approve anything, or deploy.**
- These rules are enforced by the **deployer**, not by the prompt or the MCP server code:
  - the MCP server holds an `agent` token (`read`, `rollback.request` only);
  - `can_decide_approval()` rejects every `ai_agent` principal, *even if its role were misconfigured as admin*
    (tested in `test_agents_cannot_approve_even_with_admin_role`);
  - agent rollback requests are created as `pending` approvals; humans' are approved immediately.
- Every action is in `audit_events` with `actor_type = 'ai_agent'`.
- **Explainer:** gets only facts we assemble (check results + canary logs). Logs are marked as untrusted. The output is
  validated (must name the failing metric and step), otherwise we use a deterministic template. A rollback is never
  blocked or delayed by the LLM: it runs after the rollback, in a background thread.

## Consequences
- 👍 The worst case for a confused or injected assistant is "a human sees an unnecessary rollback request".
- 👍 Rolling back is the safe direction, so making it easy to *request* is low risk.
- 👎 An urgent rollback found by the assistant still waits for a human. Acceptable: the engine's own checks act without anyone.
