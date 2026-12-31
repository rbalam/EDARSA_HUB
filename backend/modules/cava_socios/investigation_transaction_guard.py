"""Guard B5D: transactional RBAC, enterprise isolation and opening verification.

Completes G1-P0-01B5D by combining:
1. Pure persisted-audit / bottle-custody / binary-evidence / opening verification
   (verify_opening_from_persisted_audit);
2. Transactional RBAC & enterprise/unit/branch isolation bound strictly to the
   caller's active SQL writer transaction via canonical
   modules.rbac_context_sql.context_service.RBACContextService.require_permission_in_transaction
   (AUTH-RBAC-TRANSACTIONAL-CONTEXT-R2 (reviewed)), never opening a second SQL connection,
   never calling commit/rollback/close on the caller connection, and failing
   closed on any missing/invalid identity, permission, enterprise scope or
   tampered evidence.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Mapping, Sequence
from uuid import UUID

from modules.rbac_context_sql.context_service import RBACContextService

from .audit_snapshot import AuditSnapshot, verified_audit_findings
from .audit_snapshot_repository import AuditTransactionGuard, PersistedAudit
from .evidence_chain import EvidenceReference, verify_content
from .investigation_application import InvestigationOpening, prepare_investigation
from .investigation_scope import (
    InvestigationScope,
    bind_bottle_to_investigation,
    resolve_investigation_scope,
)
from .physical_discrepancy_rules import DiscrepancyState


class InvestigationTransactionGuardError(PermissionError):
    pass


EvidenceLoader = Callable[[InvestigationOpening], Sequence[tuple[EvidenceReference, bytes]]]
SnapshotReconstructor = Callable[[Any, AuditSnapshot], AuditSnapshot]


_SELECT_PERSISTED_AUDIT = """
SELECT AuditoriaID, EmpresaID, UnidadNegocioID, SucursalID, UsuarioID,
       ClaveSolicitudHash, HuellaAuditoria, VersionHuella, SnapshotJson, SnapshotSHA256
FROM dbo.CavaSocios_AuditoriaCiega WITH (UPDLOCK, HOLDLOCK)
WHERE AuditoriaID = %s AND EmpresaID = %s AND UnidadNegocioID = %s AND SucursalID = %s
"""

_SELECT_LOCKED_BOTTLE = """
SELECT BotellaID, EmpresaID, SocioID, NivelActual
FROM dbo.CavaSocios_Botellas WITH (UPDLOCK, HOLDLOCK)
WHERE BotellaID = %s AND EmpresaID = %s
"""


def _normalize_permission_code(permission_code: Any) -> str:
    if not isinstance(permission_code, str):
        raise InvestigationTransactionGuardError("REQUIRED_PERMISSION_CODE_INVALID")
    clean = permission_code.strip().upper()
    if not clean or clean == "*" or "*" in clean:
        raise InvestigationTransactionGuardError("REQUIRED_PERMISSION_CODE_INVALID")
    return clean


def _validate_scope_shape(scope: Any) -> InvestigationScope:
    if (
        not isinstance(scope, InvestigationScope)
        or type(scope.empresa_id) is not int or scope.empresa_id <= 0
        or type(scope.sucursal_id) is not int or scope.sucursal_id <= 0
        or type(scope.usuario_id) is not int or scope.usuario_id <= 0
        or not isinstance(scope.unidad_negocio_id, UUID)
        or scope.unidad_negocio_id.int == 0
    ):
        raise InvestigationTransactionGuardError("CANONICAL_SCOPE_REQUIRED")
    return scope


def verify_opening_from_persisted_audit(
    opening: InvestigationOpening, *,
    authorized_scope: InvestigationScope,
    persisted_audit: PersistedAudit,
    current_bottle_row: Mapping[str, Any],
    evidence_content: Sequence[tuple[EvidenceReference, bytes]],
) -> None:
    """Recompute the exact opening from trusted rows and evidence.

    A self-consistent caller-created fingerprint is insufficient. The audit
    must be fetched by ID from SQL, the bottle owner must agree with the
    original inventory snapshot and current custody, and each evidence
    reference must be authenticated independently by the caller. This
    verifier never creates or changes a persisted case.
    """
    if not isinstance(opening, InvestigationOpening) or opening.state is not DiscrepancyState.DETECTED:
        raise InvestigationTransactionGuardError("DETECTED_OPENING_REQUIRED")
    if not isinstance(authorized_scope, InvestigationScope) or authorized_scope != opening.scope:
        raise InvestigationTransactionGuardError("AUTHORIZED_SCOPE_MISMATCH")
    if not isinstance(persisted_audit, PersistedAudit) or persisted_audit.audit_id != opening.audit_id:
        raise InvestigationTransactionGuardError("PERSISTED_AUDIT_ID_MISMATCH")
    snapshot = persisted_audit.snapshot
    if snapshot.audit_fingerprint != opening.audit_fingerprint:
        raise InvestigationTransactionGuardError("AUDIT_FINGERPRINT_MISMATCH")

    # Reconciliation and scope are verified by the existing snapshot contract.
    findings = verified_audit_findings(snapshot, scope=authorized_scope)
    selected = tuple(f for f in findings if f.expected_bottle_id == str(opening.bottle_id))
    if len(selected) != 1:
        raise InvestigationTransactionGuardError("UNIQUE_PERSISTED_FINDING_REQUIRED")
    payload = json.loads(snapshot.snapshot_json)
    original = tuple(
        row for row in payload["inventory"]
        if row["BotellaID"] == str(opening.bottle_id)
    )
    if len(original) != 1:
        raise InvestigationTransactionGuardError("PERSISTED_BOTTLE_REQUIRED")
    historical_socio = bind_bottle_to_investigation(
        authorized_scope, bottle_id=opening.bottle_id, bottle_row=original[0],
    )
    current_socio = bind_bottle_to_investigation(
        authorized_scope, bottle_id=opening.bottle_id, bottle_row=current_bottle_row,
    )
    if historical_socio != current_socio or current_socio != opening.socio_id:
        raise InvestigationTransactionGuardError("BOTTLE_OWNERSHIP_CHANGED_REVIEW_REQUIRED")

    refs = []
    for pair in evidence_content:
        if (
            not isinstance(pair, (tuple, list)) or len(pair) != 2
            or not isinstance(pair[0], EvidenceReference)
            or type(pair[1]) is not bytes
            or not verify_content(pair[0], pair[1])
        ):
            raise InvestigationTransactionGuardError("EVIDENCE_CONTENT_NOT_VERIFIED")
        refs.append(pair[0])

    finding = selected[0]
    if finding.observation_id is not None:
        captures = tuple(
            row for row in payload["observations"]
            if row["observation_id"] == finding.observation_id
        )
        if len(captures) != 1:
            raise InvestigationTransactionGuardError("PERSISTED_OBSERVATION_REQUIRED")
        capture_evidence = captures[0]["evidence_id"]
        if capture_evidence is not None and not any(
            ref.evidence_id == capture_evidence for ref in refs
        ):
            raise InvestigationTransactionGuardError("CAPTURE_EVIDENCE_MISSING")

    rebuilt = prepare_investigation(
        scope=authorized_scope, audit_id=persisted_audit.audit_id,
        audit_fingerprint=snapshot.audit_fingerprint,
        finding=finding, bottle_row=current_bottle_row, evidence=tuple(refs),
    )
    if rebuilt != opening:
        raise InvestigationTransactionGuardError("OPENING_RECONSTRUCTION_MISMATCH")


class TransactionalCavaRBACGuard(AuditTransactionGuard):
    """Same-transaction RBAC & enterprise isolation guard for Cavas/COA repositories.

    Implements:
    - AuditTransactionGuard.resolve_authorized_scope(cursor, requested)
    - AuditTransactionGuard.reconstruct_new_snapshot(cursor, proposed)
    - ScopeVerifier compatible verify_opening_scope(conn, opening)

    Reuses canonical AUTH-RBAC-TRANSACTIONAL-CONTEXT-R2 (reviewed) exclusively over the
    caller's active transaction cursor/connection. Never opens another SQL
    connection, never commits/rollbacks/closes the caller connection, and
    always fails closed.
    """

    def __init__(
        self,
        *,
        required_permission: str,
        rbac_context_service: Any | None = None,
        snapshot_reconstructor: SnapshotReconstructor | None = None,
    ) -> None:
        self._required_permission = _normalize_permission_code(required_permission)
        self._rbac = rbac_context_service if rbac_context_service is not None else RBACContextService()
        self._snapshot_reconstructor = snapshot_reconstructor

    @property
    def required_permission(self) -> str:
        return self._required_permission

    def resolve_authorized_scope(
        self,
        cursor: Any,
        requested: InvestigationScope,
    ) -> InvestigationScope:
        scope = _validate_scope_shape(requested)
        resolver = getattr(self._rbac, "require_permission_in_transaction", None)
        if not callable(resolver):
            raise InvestigationTransactionGuardError("TRANSACTIONAL_RBAC_RESOLVER_UNAVAILABLE")

        try:
            proof = resolver(
                cursor,
                usuario_id=scope.usuario_id,
                empresa_id=scope.empresa_id,
                unidad_negocio_id=scope.unidad_negocio_id,
                sucursal_id=scope.sucursal_id,
                permission_code=self._required_permission,
            )
        except InvestigationTransactionGuardError:
            raise
        except Exception as exc:
            raise InvestigationTransactionGuardError("TRANSACTIONAL_RBAC_DENIED") from exc

        if (
            not isinstance(proof, Mapping)
            or proof.get("authorized") is not True
            or proof.get("same_transaction") is not True
            or str(proof.get("permission_code") or "").strip().upper() != self._required_permission
            or type(proof.get("usuario_id")) is not int or proof["usuario_id"] != scope.usuario_id
            or type(proof.get("empresa_id")) is not int or proof["empresa_id"] != scope.empresa_id
            or type(proof.get("sucursal_id")) is not int or proof["sucursal_id"] != scope.sucursal_id
            or str(proof.get("unidad_negocio_id") or "").lower() != str(scope.unidad_negocio_id).lower()
            or not isinstance(proof.get("permisos_efectivos"), (list, tuple))
            or not proof["permisos_efectivos"]
        ):
            raise InvestigationTransactionGuardError("TRANSACTIONAL_RBAC_PROOF_INVALID")

        context = proof.get("context")
        try:
            verified = resolve_investigation_scope(
                context,
                unidad_negocio_id=scope.unidad_negocio_id,
                empresa_id=scope.empresa_id,
                sucursal_id=scope.sucursal_id,
            )
        except Exception as exc:
            raise InvestigationTransactionGuardError("ENTERPRISE_ISOLATION_DENIED") from exc

        if verified != scope:
            raise InvestigationTransactionGuardError("AUTHORIZED_SCOPE_MISMATCH")
        return verified

    def reconstruct_new_snapshot(
        self,
        cursor: Any,
        proposed: AuditSnapshot,
    ) -> AuditSnapshot:
        if not callable(self._snapshot_reconstructor):
            raise InvestigationTransactionGuardError("SNAPSHOT_RECONSTRUCTOR_REQUIRED")
        if not isinstance(proposed, AuditSnapshot):
            raise InvestigationTransactionGuardError("CANONICAL_SNAPSHOT_REQUIRED")
        rebuilt = self._snapshot_reconstructor(cursor, proposed)
        if not isinstance(rebuilt, AuditSnapshot) or rebuilt != proposed:
            raise InvestigationTransactionGuardError("AUDIT_CAPTURE_NOT_VERIFIED")
        return rebuilt

    def verify_opening_scope(
        self,
        conn: Any,
        opening: InvestigationOpening,
    ) -> InvestigationScope:
        """ScopeVerifier adapter for SQLInvestigationRepository (same SQL transaction)."""
        if not isinstance(opening, InvestigationOpening):
            raise InvestigationTransactionGuardError("TRUSTED_OPENING_REQUIRED")
        if conn is None or not callable(getattr(conn, "cursor", None)):
            raise InvestigationTransactionGuardError("ACTIVE_SQL_TRANSACTION_REQUIRED")
        cursor = conn.cursor()
        try:
            return self.resolve_authorized_scope(cursor, opening.scope)
        finally:
            if callable(getattr(cursor, "close", None)):
                cursor.close()

    def __call__(self, conn: Any, opening: InvestigationOpening) -> None:
        self.verify_opening_scope(conn, opening)


class TransactionalOpeningEvidenceGuard:
    """EvidenceVerifier adapter for SQLInvestigationRepository inside the same transaction.

    Reads persisted audit and locked bottle custody under the caller's writer
    transaction, verifies binary evidence integrity via caller-supplied
    evidence_loader, and runs verify_opening_from_persisted_audit fail-closed.
    Never commits, rolls back, or closes the caller connection.
    """

    def __init__(self, *, evidence_loader: EvidenceLoader) -> None:
        if not callable(evidence_loader):
            raise InvestigationTransactionGuardError("EVIDENCE_LOADER_REQUIRED")
        self._evidence_loader = evidence_loader

    def __call__(self, conn: Any, opening: InvestigationOpening) -> None:
        if not isinstance(opening, InvestigationOpening):
            raise InvestigationTransactionGuardError("TRUSTED_OPENING_REQUIRED")
        if conn is None or not callable(getattr(conn, "cursor", None)):
            raise InvestigationTransactionGuardError("ACTIVE_SQL_TRANSACTION_REQUIRED")
        scope = _validate_scope_shape(opening.scope)

        cursor = conn.cursor()
        try:
            cursor.execute(
                _SELECT_PERSISTED_AUDIT,
                (str(opening.audit_id), scope.empresa_id, str(scope.unidad_negocio_id), scope.sucursal_id),
            )
            audit_row = cursor.fetchone()
            if audit_row is None:
                raise InvestigationTransactionGuardError("PERSISTED_AUDIT_NOT_FOUND")
            persisted_audit = _decode_persisted_audit_row(audit_row)

            cursor.execute(
                _SELECT_LOCKED_BOTTLE,
                (str(opening.bottle_id), str(scope.unidad_negocio_id)),
            )
            bottle_row = cursor.fetchone()
            if bottle_row is None:
                raise InvestigationTransactionGuardError("PERSISTED_BOTTLE_NOT_FOUND")
            current_bottle = _decode_bottle_row(bottle_row)
        finally:
            if callable(getattr(cursor, "close", None)):
                cursor.close()

        evidence_content = self._evidence_loader(opening)
        if not evidence_content:
            raise InvestigationTransactionGuardError("EVIDENCE_CONTENT_NOT_VERIFIED")

        verify_opening_from_persisted_audit(
            opening,
            authorized_scope=scope,
            persisted_audit=persisted_audit,
            current_bottle_row=current_bottle,
            evidence_content=evidence_content,
        )


def _decode_persisted_audit_row(row: Any) -> PersistedAudit:
    try:
        if isinstance(row, Mapping):
            raw_id = row["AuditoriaID"]
            company = row["EmpresaID"]
            raw_unit = row["UnidadNegocioID"]
            branch = row["SucursalID"]
            actor = row["UsuarioID"]
            key_hash = row["ClaveSolicitudHash"]
            fingerprint = row["HuellaAuditoria"]
            version = row["VersionHuella"]
            snapshot_json = row["SnapshotJson"]
            snapshot_sha = row["SnapshotSHA256"]
        else:
            (
                raw_id, company, raw_unit, branch, actor,
                key_hash, fingerprint, version, snapshot_json, snapshot_sha,
            ) = row
        audit_id = UUID(str(raw_id))
        unit_id = UUID(str(raw_unit))
        if audit_id.int == 0 or unit_id.int == 0:
            raise ValueError("nil UUID")
        scope = InvestigationScope(int(company), unit_id, int(branch), int(actor))
        snapshot = AuditSnapshot(scope, str(key_hash), str(fingerprint), int(version), str(snapshot_json), str(snapshot_sha))
        return PersistedAudit(audit_id=audit_id, snapshot=snapshot)
    except Exception as exc:
        raise InvestigationTransactionGuardError("INVALID_PERSISTED_AUDIT_ROW") from exc


def _decode_bottle_row(row: Any) -> dict[str, Any]:
    try:
        if isinstance(row, Mapping):
            return {
                "BotellaID": row["BotellaID"],
                "EmpresaID": row["EmpresaID"],
                "SocioID": row["SocioID"],
                "NivelActual": row.get("NivelActual"),
            }
        botella_id, empresa_id, socio_id, nivel_actual = row
        return {
            "BotellaID": botella_id,
            "EmpresaID": empresa_id,
            "SocioID": socio_id,
            "NivelActual": nivel_actual,
        }
    except Exception as exc:
        raise InvestigationTransactionGuardError("INVALID_PERSISTED_BOTTLE_ROW") from exc
