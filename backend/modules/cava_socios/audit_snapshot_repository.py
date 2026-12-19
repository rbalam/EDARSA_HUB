"""SQL transaction boundary for immutable Cavas audit snapshots.

Not wired to routes or a runtime factory. Activation requires separately
certified SQL migration, contextual authorization and trusted capture resolver.
Use the existing core.connections.edarsahub_writer_connection opener in
authorized composition. Tests inject an isolated fake; no implicit connection.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Protocol
from uuid import UUID, uuid4

from core.connections.edarsahub_writer_connection import (
    EXPECTED_DATABASE, EXPECTED_LOGIN, EXPECTED_USER, SQLWriterIdentity,
)
from .audit_snapshot import AuditSnapshot, verified_audit_findings
from .investigation_scope import InvestigationScope


class AuditRepositoryError(RuntimeError):
    pass


@dataclass(frozen=True)
class PersistedAudit:
    audit_id: UUID
    snapshot: AuditSnapshot


class AuditTransactionGuard(Protocol):
    """Trusted application dependencies; never construct from HTTP payloads.

    Both methods must use the supplied cursor/transaction, with canonical RBAC,
    custody, consistent inventory scope and verified capture/evidence. They
    must not commit, open another connection, or mutate operational data.
    The reconstruction must be independent of caller-supplied snapshot bytes.
    """

    def resolve_authorized_scope(self, cursor: Any, requested: InvestigationScope) -> InvestigationScope:
        ...

    def reconstruct_new_snapshot(self, cursor: Any, proposed: AuditSnapshot) -> AuditSnapshot:
        ...


# Range locks on the unique (UnidadNegocioID, ClaveSolicitudHash) key protect
# both existing rows and the missing-key range until commit/rollback.
_SELECT = """
SELECT AuditoriaID, EmpresaID, UnidadNegocioID, SucursalID, UsuarioID,
       ClaveSolicitudHash, HuellaAuditoria, VersionHuella, SnapshotJson, SnapshotSHA256
FROM dbo.CavaSocios_AuditoriaCiega WITH (UPDLOCK, HOLDLOCK)
WHERE UnidadNegocioID = %s AND ClaveSolicitudHash = %s
"""
_INSERT = """
INSERT INTO dbo.CavaSocios_AuditoriaCiega
    (AuditoriaID, EmpresaID, UnidadNegocioID, SucursalID, UsuarioID,
     ClaveSolicitudHash, HuellaAuditoria, VersionHuella, SnapshotJson, SnapshotSHA256)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


def _require_writer(identity: SQLWriterIdentity) -> None:
    if not isinstance(identity, SQLWriterIdentity):
        raise AuditRepositoryError("CANONICAL_WRITER_IDENTITY_REQUIRED")
    actual = (identity.database_name, identity.login_name, identity.user_name)
    expected = (EXPECTED_DATABASE, EXPECTED_LOGIN, EXPECTED_USER)
    if any(not isinstance(a, str) or a.casefold() != e.casefold()
           for a, e in zip(actual, expected)):
        raise AuditRepositoryError("CANONICAL_WRITER_IDENTITY_REQUIRED")


def _decode_row(row: Any, proposed: AuditSnapshot) -> PersistedAudit:
    try:
        (raw_id, company, raw_unit, branch, actor, key_hash, fingerprint,
         version, snapshot_json, snapshot_sha) = row
        audit_id = UUID(str(raw_id))
        unit = UUID(str(raw_unit))
        if audit_id.int == 0 or unit.int == 0:
            raise ValueError("empty UUID")
        if any(type(v) is not int or v <= 0 for v in (company, branch, actor, version)):
            raise ValueError("invalid SQL identity")
        scope = InvestigationScope(company, unit, branch, actor)
        persisted = AuditSnapshot(scope, key_hash, fingerprint, version, snapshot_json, snapshot_sha)
    except (ValueError, TypeError, AttributeError) as exc:
        raise AuditRepositoryError("INVALID_PERSISTED_AUDIT") from exc
    # The lookup key is unique per unit, not per actor/branch. Do not disclose
    # the existing row or return it to a different context or changed request.
    if persisted != proposed:
        raise AuditRepositoryError("AUDIT_IDEMPOTENCY_CONFLICT")
    verified_audit_findings(persisted, scope=proposed.scope)
    return PersistedAudit(audit_id, persisted)


def _read_locked(cursor: Any, snapshot: AuditSnapshot) -> PersistedAudit | None:
    cursor.execute(_SELECT, (str(snapshot.scope.unidad_negocio_id), snapshot.request_key_hash))
    rows = cursor.fetchall()
    if not isinstance(rows, (list, tuple)) or len(rows) > 1:
        raise AuditRepositoryError("AUDIT_UNIQUENESS_NOT_CONFIRMED")
    return _decode_row(rows[0], snapshot) if rows else None


class SqlAuditSnapshotRepository:
    """Atomic create-or-get with strict replay and confirmed commit.

    The explicit opener must be the canonical validated writer factory in
    authorized runtime composition; it returns (connection, SQLWriterIdentity).
    There is deliberately no default opener, route, grant or schema install.
    A commit failure is never reported as success; retry the identical request
    to reconcile an ambiguous commit. This repository never changes inventory.
    """

    def __init__(self, *,
                 open_connection: Callable[[], tuple[Any, SQLWriterIdentity]],
                 guard: AuditTransactionGuard) -> None:
        if (not callable(open_connection)
                or not callable(getattr(guard, "resolve_authorized_scope", None))
                or not callable(getattr(guard, "reconstruct_new_snapshot", None))):
            raise AuditRepositoryError("TRUSTED_TRANSACTION_DEPENDENCIES_REQUIRED")
        self._open_connection = open_connection
        self._guard = guard

    def create_or_get(self, snapshot: AuditSnapshot) -> PersistedAudit:
        if not isinstance(snapshot, AuditSnapshot):
            raise AuditRepositoryError("CANONICAL_SNAPSHOT_REQUIRED")
        verified_audit_findings(snapshot, scope=snapshot.scope)
        conn, identity = self._open_connection()
        cursor = None
        try:
            _require_writer(identity)
            conn.autocommit(False)
            cursor = conn.cursor()
            cursor.execute("SET XACT_ABORT ON;")
            resolved = self._guard.resolve_authorized_scope(cursor, snapshot.scope)
            if not isinstance(resolved, InvestigationScope) or resolved != snapshot.scope:
                raise AuditRepositoryError("AUDIT_SCOPE_NOT_AUTHORIZED")
            existing = _read_locked(cursor, snapshot)
            if existing is not None:
                conn.commit()
                return existing

            # A new capture requires independent trusted reconstruction within
            # this same transaction, not simply a caller's matching checksum.
            rebuilt = self._guard.reconstruct_new_snapshot(cursor, snapshot)
            if not isinstance(rebuilt, AuditSnapshot) or rebuilt != snapshot:
                raise AuditRepositoryError("AUDIT_CAPTURE_NOT_VERIFIED")
            verified_audit_findings(rebuilt, scope=resolved)
            audit_id = uuid4()
            cursor.execute(_INSERT, (
                str(audit_id), resolved.empresa_id, str(resolved.unidad_negocio_id),
                resolved.sucursal_id, resolved.usuario_id, snapshot.request_key_hash,
                snapshot.audit_fingerprint, snapshot.fingerprint_version,
                snapshot.snapshot_json, snapshot.snapshot_sha256,
            ))
            persisted = _read_locked(cursor, snapshot)
            if persisted is None or persisted.audit_id != audit_id:
                raise AuditRepositoryError("AUDIT_INSERT_NOT_CONFIRMED")
            conn.commit()
            return persisted
        except Exception:
            try:
                conn.rollback()
            except Exception as rollback_error:
                raise AuditRepositoryError("AUDIT_ROLLBACK_UNCONFIRMED") from rollback_error
            raise
        finally:
            try:
                if cursor is not None:
                    cursor.close()
            finally:
                conn.close()
