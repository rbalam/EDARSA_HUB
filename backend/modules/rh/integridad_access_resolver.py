"""Server-only trusted resolver for confidential RH integrity case authorization.

No persistence, routes, notification delivery or external data access is
introduced here. Case facts come ONLY from the injected canonical case owner.
Until a trusted case owner is installed, all requests fail closed.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from modules.rh.integridad_access_policy import (
    CaseAction, CaseAccessContext, CaseAccessDecision, authorize_integrity_case,
)


@dataclass(frozen=True)
class VerifiedCaseFacts:
    case_id: UUID
    empresa_id: int
    unidad_id: UUID | None
    case_active: bool
    case_confidential: bool
    assigned_actor_id: int
    assignment_active: bool
    conflict_checked: bool
    has_conflict: bool
    access_revoked: bool


class TrustedCaseOwner(Protocol):
    """Must be implemented by a future canonical SQL-backed, server-only owner."""
    def load_case_access_facts(self, case_id: UUID, actor_id: int) -> VerifiedCaseFacts | None:
        ...

    def actor_is_active(self, actor_id: int) -> bool:
        ...


class MissingTrustedCaseOwner:
    """Safe default: no case membership, conflict or revocation source exists."""
    def load_case_access_facts(self, case_id: UUID, actor_id: int) -> None:
        return None

    def actor_is_active(self, actor_id: int) -> bool:
        return False


def _deny(reason: str) -> CaseAccessDecision:
    return CaseAccessDecision(False, reason)


def resolve_integrity_case_access(
    *,
    actor_id: int,
    case_id: UUID,
    action: CaseAction,
    case_owner: TrustedCaseOwner | None = None,
) -> CaseAccessDecision:
    """Resolve from internal sources, never JSON/JWT supplied *_verified flags.

    RBAC SQL permission is necessary but not sufficient. Enterprise scope must
    be an *explicit* assignment; can_access_empresa() is deliberately NOT used,
    because canonical SUPERADMIN can bypass ordinary enterprise scope.
    """
    if type(actor_id) is not int or actor_id <= 0 or not isinstance(case_id, UUID) or case_id.int == 0:
        return _deny("INVALID_IDENTITY_OR_CASE")
    if not isinstance(action, CaseAction):
        return _deny("INVALID_ACTION")
    if case_owner is None or isinstance(case_owner, MissingTrustedCaseOwner):
        return _deny("CASE_OWNER_NOT_CONFIGURED")
    try:
        facts = case_owner.load_case_access_facts(case_id, actor_id)
        if not isinstance(facts, VerifiedCaseFacts):
            return _deny("CASE_FACTS_UNAVAILABLE")
        if facts.case_id != case_id or type(facts.empresa_id) is not int or facts.empresa_id <= 0:
            return _deny("CASE_SCOPE_MISMATCH")
        if type(facts.assigned_actor_id) is not int or facts.assigned_actor_id != actor_id:
            return _deny("CASE_ASSIGNMENT_MISMATCH")
        if facts.unidad_id is not None and not isinstance(facts.unidad_id, UUID):
            return _deny("INVALID_UNIT_ID")
        active = case_owner.actor_is_active(actor_id)
        if active is not True:
            return _deny("ACTOR_NOT_VERIFIED_ACTIVE")

        # Import only inside the trusted boundary; no access to SQL at import time.
        from core.rbac_sql.service import RBACSQLService
        permission = RBACSQLService.can_access_permission(actor_id, action.value)
        if permission is not True:
            return _deny("SQL_PERMISSION_DENIED")
        empresa_rows = RBACSQLService.get_empresas(actor_id)
        if not isinstance(empresa_rows, (list, tuple)):
            return _deny("ENTERPRISE_ASSIGNMENTS_UNAVAILABLE")
        empresa_allowed = any(
            isinstance(row, dict)
            and str(row.get("EmpresaID") or "").strip() == str(facts.empresa_id)
            for row in empresa_rows
        )
        if not empresa_allowed:
            return _deny("EXPLICIT_ENTERPRISE_ASSIGNMENT_REQUIRED")
        unidad_allowed = (
            facts.unidad_id is None
            or RBACSQLService.can_access_unidad(actor_id, facts.unidad_id) is True
        )
        ctx = CaseAccessContext(
            actor_id=actor_id,
            case_id=case_id,
            empresa_id=facts.empresa_id,
            unidad_id=facts.unidad_id,
            identity_verified=True,
            actor_active=True,
            case_active=facts.case_active is True,
            case_confidential=facts.case_confidential is True,
            empresa_scope_verified=True,
            unidad_scope_verified=unidad_allowed,
            assignment_verified=True,
            assignment_active=facts.assignment_active is True,
            conflict_check_verified=facts.conflict_checked is True,
            has_conflict=facts.has_conflict,
            sql_permissions_verified=True,
            explicit_permissions=frozenset({action.value}),
            access_revoked=facts.access_revoked,
        )
        return authorize_integrity_case(ctx, action)
    except Exception:
        # Never leak SQL errors, identities, case metadata, or testimony.
        return _deny("TRUSTED_FACTS_UNAVAILABLE")
