"""Change-management rules: freezes, approvals, who may do what. No I/O."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ..domain import Freeze


class Role(StrEnum):
    ADMIN = "admin"        # a human with full rights (you)
    APPROVER = "approver"  # a human who can approve but not configure
    CI = "ci"              # GitHub Actions
    AGENT = "agent"        # the MCP server / an AI assistant
    VIEWER = "viewer"


@dataclass(frozen=True)
class Principal:
    actor: str
    role: Role
    actor_type: str        # human | system | ai_agent

    @property
    def is_human(self) -> bool:
        return self.actor_type == "human"


PERMISSIONS: dict[str, set[Role]] = {
    "read": {Role.ADMIN, Role.APPROVER, Role.CI, Role.AGENT, Role.VIEWER},
    "deploy": {Role.ADMIN, Role.CI},
    "pause": {Role.ADMIN, Role.APPROVER},
    "rollback.request": {Role.ADMIN, Role.APPROVER, Role.CI, Role.AGENT},
    "approve": {Role.ADMIN, Role.APPROVER},
    "freeze.manage": {Role.ADMIN},
    "service.manage": {Role.ADMIN},
}


def allowed(principal: Principal, action: str) -> bool:
    return principal.role in PERMISSIONS.get(action, set())


def can_decide_approval(principal: Principal) -> tuple[bool, str]:
    """Only humans decide. An AI agent may REQUEST a rollback, never approve one,
    even if someone misconfigures its role."""
    if not principal.is_human:
        return False, "only humans can approve or reject"
    if not allowed(principal, "approve"):
        return False, f"role {principal.role} cannot approve"
    return True, ""


def rollback_needs_approval(principal: Principal) -> bool:
    """Humans and CI roll back immediately (rolling back is the SAFE direction).
    Agents create a pending request that a human must approve."""
    return principal.actor_type == "ai_agent"


@dataclass(frozen=True)
class FreezeDecision:
    blocked: bool
    needs_override: bool
    window: Freeze | None
    message: str


def freeze_decision(active: list[Freeze], is_hotfix: bool) -> FreezeDecision:
    if not active:
        return FreezeDecision(False, False, None, "no freeze")
    window = active[0]
    if is_hotfix and all(f.allow_hotfix for f in active):
        return FreezeDecision(
            False, True, window, f"hotfix during freeze '{window.name}': needs a human freeze_override approval"
        )
    return FreezeDecision(True, False, window, f"deploys frozen: '{window.name}' ({window.reason})")
