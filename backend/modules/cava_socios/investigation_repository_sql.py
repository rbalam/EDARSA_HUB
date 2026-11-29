"""G1-P0-01B5: SQL-first COA investigation unit of work.

No direct SQL connection, route, grants, LIVE reads or inventory mutation.
A canonical connection factory and server-side RBAC/evidence verifier are
mandatory injected dependencies. The factory must provide an isolated
non-autocommit SQL Server transaction against EDARSAHUB after an authorized
migration deployment. Fail closed when either dependency is unavailable.
"""
from __future__ import annotations

import json
import re
from typing import Callable, Protocol
from uuid import UUID

from core.connections.edarsahub_writer_connection import (
    EXPECTED_DATABASE, EXPECTED_LOGIN, EXPECTED_USER, SQLWriterIdentity,
)
from .investigation_scope import InvestigationScope
from .physical_discrepancy_rules import DiscrepancyState
from .investigation_application import (
    InvestigationOpening, InvestigationPersistenceUnavailable,
    PersistedInvestigation,
)


class SQLInvestigationGuardError(InvestigationPersistenceUnavailable):
    pass


class SQLCursor(Protocol):
    def execute(self, statement: str, params: tuple = ()) -> object: ...
    def fetchone(self) -> object: ...
    def close(self) -> None: ...


class SQLConnection(Protocol):
    def autocommit(self, status: bool) -> None: ...
    def cursor(self) -> SQLCursor: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...
    def close(self) -> None: ...


# Both verifiers MUST perform canonical SQL-backed checks in this same
# transaction. No successful default, fallback or identity supplied by client.
ScopeVerifier = Callable[[SQLConnection, InvestigationOpening], None]
EvidenceVerifier = Callable[[SQLConnection, InvestigationOpening], None]
# Explicitly inject the canonical open_validated_writer_connection factory.
ConnectionFactory = Callable[[], tuple[SQLConnection, SQLWriterIdentity]]


def _row(row: object, index: int):
    if row is None:
        raise SQLInvestigationGuardError("SQL_REQUIRED_ROW_MISSING")
    return row[index]


def _hex64(value: object) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise SQLInvestigationGuardError("INVALID_FINGERPRINT")
    return value


def _require_writer(identity: SQLWriterIdentity) -> None:
    if not isinstance(identity, SQLWriterIdentity):
        raise SQLInvestigationGuardError("CANONICAL_WRITER_IDENTITY_REQUIRED")
    actual = (identity.database_name, identity.login_name, identity.user_name)
    expected = (EXPECTED_DATABASE, EXPECTED_LOGIN, EXPECTED_USER)
    if any(not isinstance(a, str) or a.casefold() != e.casefold()
           for a, e in zip(actual, expected)):
        raise SQLInvestigationGuardError("CANONICAL_WRITER_IDENTITY_REQUIRED")


def _case_identity(row: object, uuid_index: int) -> tuple[int, UUID]:
    case_id = _row(row, 0)
    try:
        public_uuid = UUID(str(_row(row, uuid_index)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise SQLInvestigationGuardError("INVALID_COA_IDENTITY") from exc
    if type(case_id) is not int or case_id <= 0 or public_uuid.int == 0:
        raise SQLInvestigationGuardError("INVALID_COA_IDENTITY")
    return case_id, public_uuid


class SQLInvestigationRepository:
    """Bounded COA + Cavas persistence, not yet a production connection owner."""

    def __init__(
        self, *,
        connection_factory: ConnectionFactory | None = None,
        verify_scope: ScopeVerifier | None = None,
        verify_evidence: EvidenceVerifier | None = None,
    ):
        self._factory = connection_factory
        self._scope = verify_scope
        self._evidence = verify_evidence

    def create_or_get(self, opening: InvestigationOpening) -> PersistedInvestigation:
        if not isinstance(opening, InvestigationOpening):
            raise SQLInvestigationGuardError("TRUSTED_OPENING_REQUIRED")
        if opening.state is not DiscrepancyState.DETECTED:
            raise SQLInvestigationGuardError("DETECTED_OPENING_REQUIRED")
        if any(not isinstance(value, UUID) or value.int == 0
               for value in (opening.audit_id, opening.bottle_id, opening.socio_id)):
            raise SQLInvestigationGuardError("CANONICAL_OPENING_IDS_REQUIRED")
        if not all(callable(x) for x in (self._factory, self._scope, self._evidence)):
            raise SQLInvestigationGuardError("CANONICAL_SQL_AND_RBAC_NOT_BOUND")
        _hex64(opening.audit_fingerprint)
        _hex64(opening.idempotency_scope)
        _hex64(opening.request_fingerprint)
        _hex64(opening.evidence_chain_head)
        scope = opening.scope
        if (
            not isinstance(scope, InvestigationScope)
            or type(scope.empresa_id) is not int or scope.empresa_id <= 0
            or type(scope.sucursal_id) is not int or scope.sucursal_id <= 0
            or type(scope.usuario_id) is not int or scope.usuario_id <= 0
            or not isinstance(scope.unidad_negocio_id, UUID)
            or scope.unidad_negocio_id.int == 0
        ):
            raise SQLInvestigationGuardError("CANONICAL_SCOPE_REQUIRED")
        opened = self._factory()
        if not isinstance(opened, tuple) or len(opened) != 2:
            raise SQLInvestigationGuardError("VALIDATED_WRITER_FACTORY_REQUIRED")
        conn, identity = opened
        if conn is None:
            raise SQLInvestigationGuardError("SQL_CONNECTION_UNAVAILABLE")
        cur = None
        transaction_started = False
        try:
            _require_writer(identity)
            if not callable(getattr(conn, "autocommit", None)):
                raise SQLInvestigationGuardError("ATOMIC_TRANSACTION_REQUIRED")
            conn.autocommit(False)
            transaction_started = True
            cur = conn.cursor()
            cur.execute("SET XACT_ABORT ON; SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;")
            cur.execute("SELECT DB_NAME()")
            if _row(cur.fetchone(), 0) != "EDARSAHUB":
                raise SQLInvestigationGuardError("CANONICAL_DATABASE_REQUIRED")
            # The verifiers must execute under this transaction and fail closed.
            self._scope(conn, opening)
            self._evidence(conn, opening)

            cur.execute(
                """SELECT HuellaAuditoria
                   FROM dbo.CavaSocios_AuditoriaCiega WITH (UPDLOCK,HOLDLOCK)
                   WHERE AuditoriaID=%s AND EmpresaID=%s AND UnidadNegocioID=%s
                     AND SucursalID=%s""",
                (str(opening.audit_id), scope.empresa_id,
                 str(scope.unidad_negocio_id), scope.sucursal_id),
            )
            if _row(cur.fetchone(), 0) != opening.audit_fingerprint:
                raise SQLInvestigationGuardError("AUDIT_FINGERPRINT_MISMATCH")

            cur.execute(
                """SELECT BotellaID
                   FROM dbo.CavaSocios_Botellas WITH (UPDLOCK,HOLDLOCK)
                   WHERE BotellaID=%s AND EmpresaID=%s AND SocioID=%s""",
                (str(opening.bottle_id), str(scope.unidad_negocio_id),
                 str(opening.socio_id)),
            )
            if str(_row(cur.fetchone(), 0)).lower() != str(opening.bottle_id):
                raise SQLInvestigationGuardError("BOTTLE_CONTEXT_MISMATCH")

            cur.execute(
                """SELECT v.ExpedienteID, v.HuellaSolicitud, e.PublicUUID
                   FROM dbo.CavaSocios_InvestigacionVinculos v WITH (UPDLOCK,HOLDLOCK)
                   JOIN dbo.COA_Expedientes e ON e.ExpedienteID=v.ExpedienteID
                   WHERE v.IdempotenciaAmbito=%s""",
                (opening.idempotency_scope,),
            )
            existing = cur.fetchone()
            if existing is not None:
                if str(existing[1]) != opening.request_fingerprint:
                    raise SQLInvestigationGuardError("IDEMPOTENCY_CONTENT_CONFLICT")
                expediente_id, public_uuid = _case_identity(existing, 2)
                result = PersistedInvestigation(
                    expediente_id, public_uuid,
                    opening.idempotency_scope, opening.request_fingerprint,
                )
                conn.commit()
                return result

            # Scope and evidence have been verified under the lock; the SQL
            # uniqueness constraints are the final concurrent-insert arbiter.
            cur.execute(
                """INSERT INTO dbo.COA_Expedientes
                    (EmpresaID,UnidadNegocioID,TipoOperacionCodigo,EstadoCodigo,
                     OrigenCodigo,ReferenciaOperacion,CreadoPorUsuarioID,Activo)
                   OUTPUT INSERTED.ExpedienteID, INSERTED.PublicUUID
                   VALUES (%s,%s,'CAVA_DIFERENCIA_FISICA','DETECTED',
                           'CAVA_SOCIOS',%s, %s,1)""",
                (scope.empresa_id, str(scope.unidad_negocio_id),
                 str(opening.audit_id), scope.usuario_id),
            )
            created = cur.fetchone()
            expediente_id, public_uuid = _case_identity(created, 1)
            cur.execute(
                """INSERT INTO dbo.CavaSocios_InvestigacionVinculos
                    (ExpedienteID,AuditoriaID,EmpresaID,UnidadNegocioID,SucursalID,
                     BotellaID,SocioID,UsuarioID,IdempotenciaAmbito,HuellaSolicitud,
                     CadenaEvidenciaSHA256,EvidenciasJson)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (expediente_id, str(opening.audit_id), scope.empresa_id,
                 str(scope.unidad_negocio_id), scope.sucursal_id,
                 str(opening.bottle_id), str(opening.socio_id), scope.usuario_id,
                 opening.idempotency_scope, opening.request_fingerprint,
                 opening.evidence_chain_head,
                 json.dumps(list(opening.evidence_ids), separators=(",", ":"))),
            )
            cur.execute(
                """INSERT INTO dbo.COA_ExpedienteEventos
                    (ExpedienteID,TipoEventoCodigo,EstadoNuevoCodigo,CanalCodigo,
                     ReferenciaExterna,UsuarioID)
                   VALUES (%s,'CAVA_INVESTIGACION_ABIERTA','DETECTED',
                           'CAVA_SOCIOS',%s,%s)""",
                (expediente_id, str(opening.audit_id), scope.usuario_id),
            )
            conn.commit()
            return PersistedInvestigation(
                expediente_id, public_uuid,
                opening.idempotency_scope, opening.request_fingerprint,
            )
        except Exception:
            if transaction_started:
                conn.rollback()
            raise
        finally:
            try:
                if cur is not None:
                    cur.close()
            finally:
                conn.close()
