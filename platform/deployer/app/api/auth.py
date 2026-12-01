from fastapi import Depends, Header, HTTPException

from ..policy.rules import Principal, Role, allowed


class TokenAuth:
    def __init__(self, table: dict) -> None:
        self.table = {
            token: Principal(info["actor"], Role(info["role"]), info.get("actor_type", "human"))
            for token, info in table.items()
        }

    def principal(self, authorization: str = Header(default="")) -> Principal:
        token = authorization.removeprefix("Bearer ").strip()
        principal = self.table.get(token)
        if principal is None:
            raise HTTPException(401, "missing or unknown API token (Authorization: Bearer <token>)")
        return principal


def require(auth: TokenAuth, action: str):
    def dependency(principal: Principal = Depends(auth.principal)) -> Principal:
        if not allowed(principal, action):
            raise HTTPException(403, f"{principal.actor} ({principal.role}) may not {action}")
        return principal

    return dependency
