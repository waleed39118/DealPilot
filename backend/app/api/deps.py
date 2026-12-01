"""FastAPI dependencies: services, the authenticated principal, role and MFA checks."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from uuid import UUID

from fastapi import Depends, Header, HTTPException, Request, status

from app.api.auth import AuthenticationError, Principal, Role, has_mfa, subject, verify_token
from app.services import Services


def get_services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


async def get_principal(
    services: Services = Depends(get_services),
    authorization: str | None = Header(default=None),
    x_tenant_id: UUID | None = Header(default=None),
) -> Principal:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    try:
        claims = await verify_token(services.settings, authorization[7:].strip())
        user_id = subject(claims)
    except AuthenticationError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(exc)) from exc
    memberships = await services.settings_store.membership(user_id)
    if x_tenant_id is not None:
        memberships = [m for m in memberships if m[0] == x_tenant_id]
    if len(memberships) != 1:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "no access to this workspace"
            if not memberships
            else "choose a workspace (X-Tenant-Id)",
        )
    tenant_id, role = memberships[0]
    return Principal(user_id=user_id, tenant_id=tenant_id, role=Role(role), mfa=has_mfa(claims))


def require(*roles: Role, mfa: bool = False) -> Callable[..., Awaitable[Principal]]:
    async def check(
        principal: Principal = Depends(get_principal),
        services: Services = Depends(get_services),
    ) -> Principal:
        if roles and principal.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "your role does not allow this action")
        if mfa and services.settings.require_mfa_for_sensitive_actions and not principal.mfa:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "two-factor verification is required")
        return principal

    return check
