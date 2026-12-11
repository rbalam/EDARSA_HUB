"""Offline security tests for the server-only RH case resolver."""
import sys
import types
from dataclasses import replace
from uuid import UUID

import pytest

from modules.rh.integridad_access_policy import CaseAction
from modules.rh.integridad_access_resolver import (
    MissingTrustedCaseOwner, VerifiedCaseFacts, resolve_integrity_case_access,
)

CASE_ID = UUID("11111111-1111-4111-8111-111111111111")
UNIT_ID = UUID("22222222-2222-4222-8222-222222222222")


class Owner:
    def __init__(self, **changes):
        self.facts = replace(VerifiedCaseFacts(
            case_id=CASE_ID, empresa_id=3, unidad_id=UNIT_ID,
            case_active=True, case_confidential=True,
            assigned_actor_id=7, assignment_active=True,
            conflict_checked=True, has_conflict=False, access_revoked=False,
        ), **changes)
        self.active = True

    def load_case_access_facts(self, case_id, actor_id):
        return self.facts

    def actor_is_active(self, actor_id):
        return self.active


@pytest.fixture
def rbac(monkeypatch):
    """Fake effective SQL RBAC; production calls the canonical implementation."""
    from core.rbac_sql import service as module
    class SQL:
        @staticmethod
        def can_access_permission(actor, permission):
            return permission == CaseAction.VIEW.value
        @staticmethod
        def get_empresas(actor):
            return [{"EmpresaID": 3}]
        @staticmethod
        def can_access_unidad(actor, unit):
            return unit == UNIT_ID
    monkeypatch.setattr(module, "RBACSQLService", SQL)
    return SQL


def check(owner=None, actor=7, action=CaseAction.VIEW):
    return resolve_integrity_case_access(
        actor_id=actor, case_id=CASE_ID, action=action, case_owner=owner,
    )


def test_no_trusted_owner_denies_without_querying_sql():
    assert not check().allowed
    assert not check(MissingTrustedCaseOwner()).allowed


def test_independent_sql_and_case_facts_allow_specific_action(rbac):
    assert check(Owner()).allowed
    assert not check(Owner(), action=CaseAction.VIEW_EVIDENCE).allowed


@pytest.mark.parametrize("change", [
    {"assigned_actor_id": 8}, {"case_active": False},
    {"case_confidential": False}, {"assignment_active": False},
    {"conflict_checked": False}, {"has_conflict": True},
    {"access_revoked": True}, {"empresa_id": 9},
    {"unidad_id": UUID("33333333-3333-4333-8333-333333333333")},
    {"case_id": UUID("33333333-3333-4333-8333-333333333333")},
])
def test_case_scope_conflict_revocation_and_identity_denied(rbac, change):
    assert not check(Owner(**change)).allowed


def test_actor_inactive_denied(rbac):
    owner = Owner()
    owner.active = False
    assert not check(owner).allowed


def test_superadmin_without_explicit_enterprise_scope_denied(rbac, monkeypatch):
    # A SUPERADMIN-like actor is not granted rights by role or can_access_empresa.
    monkeypatch.setattr(rbac, "get_empresas", lambda actor: [])
    monkeypatch.setattr(rbac, "can_access_empresa", lambda *args: True, raising=False)
    assert not check(Owner()).allowed


def test_sql_permission_denied(rbac, monkeypatch):
    monkeypatch.setattr(rbac, "can_access_permission", lambda *args: False)
    assert not check(Owner()).allowed


def test_sql_failure_denied_without_leaking_details(rbac, monkeypatch):
    def broken(*args):
        raise RuntimeError("private-sql-secret")
    monkeypatch.setattr(rbac, "get_empresas", broken)
    decision = check(Owner())
    assert not decision.allowed
    assert "private" not in repr(decision)
    assert set(vars(decision)) == {"allowed", "reason_code"}


def test_untrusted_or_missing_actor_denied():
    assert not check(Owner(), actor=0).allowed
    assert not check(Owner(), action="INTEGRIDAD_CASO_VER").allowed


def test_owner_exception_is_fail_closed(rbac):
    class Broken(Owner):
        def load_case_access_facts(self, case_id, actor_id):
            raise RuntimeError("private-testimony")
    result = check(Broken())
    assert not result.allowed
    assert "private" not in repr(result)
