"""Hermetic Guard B5D tests: transactional RBAC, enterprise isolation and opening verification."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from uuid import UUID

import pytest

from modules.cava_socios.audit_snapshot import prepare_audit_snapshot, verified_audit_findings
from modules.cava_socios.audit_snapshot_repository import PersistedAudit
from modules.cava_socios.evidence_chain import EvidenceKind, build_evidence
from modules.cava_socios.investigation_application import prepare_investigation
from modules.cava_socios.investigation_scope import InvestigationScope
from modules.cava_socios.investigation_transaction_guard import (
    InvestigationTransactionGuardError,
    TransactionalCavaRBACGuard,
    TransactionalOpeningEvidenceGuard,
    verify_opening_from_persisted_audit,
)

UNIT = UUID("11111111-1111-4111-8111-111111111111")
OTHER_UNIT = UUID("99999999-9999-4999-8999-999999999999")
BOTTLE = UUID("22222222-2222-4222-8222-222222222222")
SOCIO = UUID("33333333-3333-4333-8333-333333333333")
AUDIT = UUID("44444444-4444-4444-8444-444444444444")
SCOPE = InvestigationScope(1, UNIT, 2, 3)
DATA = b"test evidence"


def _inputs():
    bottle = {"BotellaID": BOTTLE, "EmpresaID": UNIT, "SocioID": SOCIO, "NivelActual": 80}
    snapshot = prepare_audit_snapshot(
        scope=SCOPE, request_key="audit-test", inventory_rows=[bottle],
        inventory_total=1,
        observations=[{
            "observation_id": "obs-1", "observed_reference": "scan",
            "observed_quantity": 1, "observed_level_pct": 40,
            "evidence_id": "ev-1",
        }],
        observation_to_bottle={"obs-1": str(BOTTLE)},
        level_tolerance_pct=5, min_recognition_confidence=0.9,
    )
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    ref = build_evidence(
        evidence_id="ev-1", kind=EvidenceKind.AUDIT, subject_type="BOTTLE",
        subject_id=str(BOTTLE), occurred_at=now, captured_at=now,
        storage_reference="tests/audit/ev-1", content=DATA,
        mime_type="application/octet-stream", source_record_id=str(AUDIT),
    )
    opening = prepare_investigation(
        scope=SCOPE, audit_id=AUDIT, audit_fingerprint=snapshot.audit_fingerprint,
        finding=verified_audit_findings(snapshot, scope=SCOPE)[0],
        bottle_row=bottle, evidence=(ref,),
    )
    return dict(
        opening=opening,
        authorized_scope=SCOPE,
        persisted_audit=PersistedAudit(AUDIT, snapshot),
        current_bottle_row=bottle,
        evidence_content=((ref, DATA),),
    )


class _StubTransactionalRBAC:
    def __init__(self, *, allow=True, allowed_scope=SCOPE, allowed_perm="CAVA_SOCIOS_EDITAR"):
        self.allow = allow
        self.allowed_scope = allowed_scope
        self.allowed_perm = allowed_perm
        self.calls = []

    def require_permission_in_transaction(
        self, cursor, *, usuario_id, empresa_id, unidad_negocio_id, sucursal_id, permission_code,
    ):
        self.calls.append((cursor, usuario_id, empresa_id, str(unidad_negocio_id), sucursal_id, permission_code))
        if not self.allow:
            raise PermissionError("TRANSACTIONAL_PERMISSION_DENIED")
        if (
            usuario_id != self.allowed_scope.usuario_id
            or empresa_id != self.allowed_scope.empresa_id
            or UUID(str(unidad_negocio_id)) != self.allowed_scope.unidad_negocio_id
            or sucursal_id != self.allowed_scope.sucursal_id
            or permission_code != self.allowed_perm
        ):
            raise PermissionError("ENTERPRISE_SCOPE_ISOLATION_VIOLATION")
        return {
            "authorized": True,
            "same_transaction": True,
            "permission_code": permission_code,
            "usuario_id": usuario_id,
            "empresa_id": empresa_id,
            "unidad_negocio_id": str(unidad_negocio_id),
            "sucursal_id": sucursal_id,
            "permisos_efectivos": [{"CodigoPermiso": permission_code}],
            "context": {
                "usuario_id": usuario_id,
                "empresa_activa": empresa_id,
                "unidad_activa": str(unidad_negocio_id),
                "sucursal_activa": sucursal_id,
                "unidades_permitidas": [{
                    "EmpresaID": empresa_id,
                    "UnidadNegocioID": str(unidad_negocio_id),
                    "SucursalID": sucursal_id,
                }],
            },
        }


class _FakeTxnConn:
    def __init__(self, audit_row=None, bottle_row=None):
        self.audit_row = audit_row
        self.bottle_row = bottle_row
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.cursors = []

    def cursor(self):
        cur = _FakeTxnCursor(self)
        self.cursors.append(cur)
        return cur

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


class _FakeTxnCursor:
    def __init__(self, conn):
        self.conn = conn
        self._row = None
        self.closed = False

    def execute(self, sql, params=()):
        if "CavaSocios_AuditoriaCiega" in sql:
            self._row = self.conn.audit_row
        elif "CavaSocios_Botellas" in sql:
            self._row = self.conn.bottle_row
        else:
            self._row = None

    def fetchone(self):
        return self._row

    def fetchall(self):
        return [self._row] if self._row is not None else []

    def close(self):
        self.closed = True


def test_reconstruct_exact_opening_from_authoritative_audit_and_evidence():
    assert verify_opening_from_persisted_audit(**_inputs()) is None


@pytest.mark.parametrize("field,value", [
    ("reason", "fabricated reason"), ("observed_level_pct", "5"),
    ("request_fingerprint", "f" * 64), ("idempotency_scope", "a" * 64),
])
def test_rejects_modified_opening_even_with_well_formed_hashes(field, value):
    args = _inputs()
    args["opening"] = replace(args["opening"], **{field: value})
    with pytest.raises(InvestigationTransactionGuardError, match="OPENING_RECONSTRUCTION_MISMATCH"):
        verify_opening_from_persisted_audit(**args)


def test_wrong_audit_and_scope_fail_closed():
    args = _inputs()
    args["persisted_audit"] = replace(args["persisted_audit"], audit_id=BOTTLE)
    with pytest.raises(InvestigationTransactionGuardError, match="PERSISTED_AUDIT_ID_MISMATCH"):
        verify_opening_from_persisted_audit(**args)
    args = _inputs()
    args["authorized_scope"] = replace(SCOPE, usuario_id=5)
    with pytest.raises(InvestigationTransactionGuardError, match="AUTHORIZED_SCOPE_MISMATCH"):
        verify_opening_from_persisted_audit(**args)


def test_changed_bottle_owner_requires_review_not_silent_rebinding():
    args = _inputs()
    args["current_bottle_row"]["SocioID"] = AUDIT
    with pytest.raises(InvestigationTransactionGuardError, match="BOTTLE_OWNERSHIP_CHANGED_REVIEW_REQUIRED"):
        verify_opening_from_persisted_audit(**args)


def test_altered_binary_and_missing_capture_evidence_fail_closed():
    args = _inputs()
    ref = args["evidence_content"][0][0]
    args["evidence_content"] = ((ref, b"altered"),)
    with pytest.raises(InvestigationTransactionGuardError, match="EVIDENCE_CONTENT_NOT_VERIFIED"):
        verify_opening_from_persisted_audit(**args)
    args = _inputs()
    args["evidence_content"] = ((replace(ref, evidence_id="other"), DATA),)
    with pytest.raises(InvestigationTransactionGuardError, match="CAPTURE_EVIDENCE_MISSING"):
        verify_opening_from_persisted_audit(**args)


def test_transactional_rbac_guard_enforces_same_transaction_and_enterprise_isolation():
    rbac = _StubTransactionalRBAC()
    guard = TransactionalCavaRBACGuard(
        required_permission="CAVA_SOCIOS_EDITAR",
        rbac_context_service=rbac,
    )
    conn = _FakeTxnConn()
    opening = _inputs()["opening"]

    verified = guard.verify_opening_scope(conn, opening)
    assert verified == SCOPE
    assert conn.commits == 0 and conn.rollbacks == 0 and conn.closed is False
    assert len(conn.cursors) == 1 and conn.cursors[0].closed is True
    assert len(rbac.calls) == 1

    # Cross-enterprise / cross-unit fails closed
    cross_empresa = replace(opening, scope=replace(SCOPE, empresa_id=99))
    with pytest.raises(InvestigationTransactionGuardError, match="TRANSACTIONAL_RBAC_DENIED"):
        guard.verify_opening_scope(conn, cross_empresa)

    cross_unit = replace(opening, scope=replace(SCOPE, unidad_negocio_id=OTHER_UNIT))
    with pytest.raises(InvestigationTransactionGuardError, match="TRANSACTIONAL_RBAC_DENIED"):
        guard.verify_opening_scope(conn, cross_unit)


def test_transactional_rbac_guard_fails_closed_when_resolver_absent_or_wildcard():
    with pytest.raises(InvestigationTransactionGuardError, match="REQUIRED_PERMISSION_CODE_INVALID"):
        TransactionalCavaRBACGuard(required_permission="*")

    guard = TransactionalCavaRBACGuard(
        required_permission="CAVA_SOCIOS_EDITAR",
        rbac_context_service=object(),
    )
    with pytest.raises(InvestigationTransactionGuardError, match="TRANSACTIONAL_RBAC_RESOLVER_UNAVAILABLE"):
        guard.verify_opening_scope(_FakeTxnConn(), _inputs()["opening"])


def test_transactional_evidence_guard_validates_sql_rows_and_binaries_without_commit():
    args = _inputs()
    snap = args["persisted_audit"].snapshot
    audit_row = (
        str(AUDIT), SCOPE.empresa_id, str(SCOPE.unidad_negocio_id), SCOPE.sucursal_id,
        SCOPE.usuario_id, snap.request_key_hash, snap.audit_fingerprint,
        snap.fingerprint_version, snap.snapshot_json, snap.snapshot_sha256,
    )
    bottle_row = (str(BOTTLE), str(UNIT), str(SOCIO), 80)
    conn = _FakeTxnConn(audit_row=audit_row, bottle_row=bottle_row)
    ev_guard = TransactionalOpeningEvidenceGuard(evidence_loader=lambda _op: args["evidence_content"])

    ev_guard(conn, args["opening"])
    assert conn.commits == 0 and conn.rollbacks == 0 and conn.closed is False
    assert len(conn.cursors) == 1 and conn.cursors[0].closed is True

    # Tampered evidence fails closed
    bad_ref = args["evidence_content"][0][0]
    bad_guard = TransactionalOpeningEvidenceGuard(evidence_loader=lambda _op: ((bad_ref, b"tampered"),))
    with pytest.raises(InvestigationTransactionGuardError, match="EVIDENCE_CONTENT_NOT_VERIFIED"):
        bad_guard(conn, args["opening"])


@pytest.mark.parametrize("field,value", [
    ("usuario_id", 99), ("empresa_id", 99), ("sucursal_id", 99),
    ("unidad_negocio_id", str(OTHER_UNIT)), ("permisos_efectivos", []),
    ("same_transaction", False), ("usuario_id", True),
])
def test_rejects_inconsistent_or_empty_canonical_proof(field, value):
    class TamperedProof(_StubTransactionalRBAC):
        def require_permission_in_transaction(self, *args, **kwargs):
            proof = super().require_permission_in_transaction(*args, **kwargs)
            proof[field] = value
            return proof
    guard = TransactionalCavaRBACGuard(
        required_permission="CAVA_SOCIOS_EDITAR", rbac_context_service=TamperedProof())
    with pytest.raises(InvestigationTransactionGuardError, match="TRANSACTIONAL_RBAC_PROOF_INVALID"):
        guard.verify_opening_scope(_FakeTxnConn(), _inputs()["opening"])
