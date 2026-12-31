"""SQL-First atomic, concurrency-safe & restart-recoverable persistence bridges for V1.0 Onboarding R3.

Strictly reuses existing EDARSAHUB tables, services, official authorizations, Mis Tareas,
and core.communications. ZERO in-memory repositories live in production code; test doubles
belong strictly under backend/tests/.

Key R3 guarantees:
- ACID transactional Unit of Work (transaction() context manager with explicit commit/rollback).
- Concurrency-safe folio/code generation via sp_getapplock (LockOwner='Transaction') +
  UPDLOCK/HOLDLOCK (Clientes) and IDENTITY-derived atomic assignment (Proveedores).
  ZERO COUNT(*) + 1 and ZERO MAX(ProveedorID) + 1.
- Exact canonical SP signatures for dbo.sp_Usuario_CrearAutorizacion & sp_Usuario_ResolverAutorizacion.
- Exact SQL column compliance: Cliente_Catalogo.MonedaID, CRM_ClientesSolicitudesAlta.EstatusSolicitud
  <= 20 chars, CRM_ClientesSolicitudesAltaHistorial.Comentario <= 500 chars,
  Proveedor_Integracion.ClaveExterna NOT NULL, Proveedor_Bancos dynamic catalog.
- Full SQL restart recovery (recuperar_expediente) for both Clientes and Proveedores.
- Duplicate detection (RFC in Cliente_Catalogo / CRM_ClientesSolicitudesAlta / Proveedor_Catalogo
  and CLABE in Proveedor_CuentasBancarias).
"""
from __future__ import annotations

import hashlib
import json
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Mapping, Protocol, Sequence

from core.communications import ChannelType, EventType, NotificationEvent, SendMode
from modules.crm.comercial_service import CRMComercialService
from modules.fin_document_edition.integrations import (
    DestinatarioNotificacion,
    TareaSistemaPayload,
    proyectar_autorizacion_edicion,
)

from .authority_policy import (
    ActorAutenticadoSQL,
    EvidenciaAutorizacionDefinitiva,
    TIPO_AUTORIZACION_CLIENTE_ALTA,
    TIPO_AUTORIZACION_PROVEEDOR_ALTA,
)
from .contracts import (
    CRM_SQL_ESTATUS_TO_ESTADO,
    CatalogoDinamicoSnapshot,
    ESTADO_TO_CRM_SQL_ESTATUS,
    EstadoIntegracionDestino,
    EstadoSolicitudAlta,
    ExpedienteAltaCanonico,
    IntencionNotificacionAlta,
    ObservacionAuditoria,
    SistemaDestinoAlta,
    TipoAltaMaestra,
    sanitizar_payload_para_auditoria,
    utc_now_iso,
)

_STATE_ENVELOPE_SCHEMA = "edarsahub.onboarding-state.v3"
_PENDING_EXTERNAL_KEY_PREFIX = "PEND:"


class ConcurrencyConflictError(RuntimeError):
    """Optimistic concurrency conflict or sp_getapplock acquisition failure on canonical SQL update."""


class DuplicateMasterDataError(ValueError):
    """Fail-closed duplicate RFC, active onboarding request, or CLABE detected in canonical SQL."""


class SQLRunnerProtocol(Protocol):
    """Minimal transactional SQL adapter over core.sql_first.db."""

    def fetch_all(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        ...

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        ...

    @contextmanager
    def transaction(self) -> Iterator["SQLTransactionContext"]:
        ...


class SQLTransactionContext(Protocol):
    """Single-connection ACID transaction handle (commit on clean exit, rollback on any error)."""

    def fetch_all(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        ...

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        ...


class _CoreDBTransactionContext:
    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def fetch_all(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        cur = self._conn.cursor()
        cur.execute(sql, list(params))
        if cur.description is None:
            return []
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        cur = self._conn.cursor()
        cur.execute(sql, list(params))
        return int(cur.rowcount)


class CanonicalCoreSQLRunner:
    """Production SQL runner delegating strictly to core.sql_first.db with real ACID transactions."""

    def __init__(self, profile: str = "default") -> None:
        self._profile = profile

    def fetch_all(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        from core.sql_first.db import fetch_all_dict
        return list(fetch_all_dict(sql, list(params), profile=self._profile))

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        from core.sql_first.db import execute_sql
        return int(execute_sql(sql, list(params), profile=self._profile))

    @contextmanager
    def transaction(self) -> Iterator[_CoreDBTransactionContext]:
        from core.sql_first.db import sql_connection

        with sql_connection(self._profile) as conn:
            if hasattr(conn, "autocommit"):
                try:
                    conn.autocommit(False)
                except TypeError:
                    conn.autocommit = False
            tx = _CoreDBTransactionContext(conn)
            try:
                yield tx
                conn.commit()
            except Exception:
                conn.rollback()
                raise


def _acquire_sql_applock(tx: SQLTransactionContext, resource: str, timeout_ms: int = 5000) -> None:
    """Acquire transaction-scoped exclusive SQL Server applock fail-closed."""
    rows = tx.fetch_all(
        "DECLARE @lock_res INT; "
        "EXEC @lock_res = sp_getapplock "
        "@Resource = %s, @LockMode = 'Exclusive', @LockOwner = 'Transaction', @LockTimeout = %s; "
        "SELECT @lock_res AS lock_result;",
        (str(resource)[:255], int(timeout_ms)),
    )
    if not rows:
        raise ConcurrencyConflictError(f"APPLOCK_NO_RESPONSE:{resource}")
    lock_code = int(rows[0].get("lock_result", -999))
    if lock_code < 0:
        raise ConcurrencyConflictError(f"APPLOCK_ACQUISITION_FAILED:{resource}:{lock_code}")


def _encode_state_envelope(
    *,
    expediente: ExpedienteAltaCanonico,
    include_full_payload: bool = True,
) -> str:
    body = {
        "schema": _STATE_ENVELOPE_SCHEMA,
        "expediente_id": expediente.expediente_id,
        "folio": expediente.folio,
        "tipo_alta": expediente.tipo_alta.value,
        "empresa_id": expediente.empresa_id,
        "unidad_negocio_pk": expediente.unidad_negocio_pk,
        "solicitante_id": expediente.solicitante_id,
        "solicitante_email": expediente.solicitante_email,
        "estado": expediente.estado.value,
        "version_numero": expediente.version_numero,
        "payload_version_hash": expediente.payload_version_hash,
        "sistemas_destino": [s.value for s in expediente.sistemas_destino],
        "creado_en_utc": expediente.creado_en_utc,
        "actualizado_en_utc": expediente.actualizado_en_utc,
        "auditor_id": expediente.auditor_id,
        "auditor_email": expediente.auditor_email,
        "validacion_auditor_version_hash": expediente.validacion_auditor_version_hash,
        "observaciones_auditoria": [o.to_dict() for o in expediente.observaciones_auditoria],
        "autorizacion_sql_id": expediente.autorizacion_sql_id,
        "autorizacion_sql_folio": expediente.autorizacion_sql_folio,
        "autorizador_id": expediente.autorizador_id,
        "autorizador_email": expediente.autorizador_email,
        "autorizacion_version_hash": expediente.autorizacion_version_hash,
        "autorizacion_evidencia": dict(expediente.autorizacion_evidencia) if expediente.autorizacion_evidencia else None,
        "entidad_canonica_id": expediente.entidad_canonica_id,
        "tarea_activa_ref": expediente.tarea_activa_ref,
        "estados_destinos": {k: v.to_dict() for k, v in expediente.estados_destinos.items()},
        "payload": dict(expediente.payload) if include_full_payload else sanitizar_payload_para_auditoria(expediente.payload),
    }
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _parse_state_envelope(raw: Any) -> dict[str, Any] | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        parsed = json.loads(raw)
    except Exception:
        return None
    if isinstance(parsed, dict) and parsed.get("schema") == _STATE_ENVELOPE_SCHEMA:
        return parsed
    return None


class CatalogosSQLDinamicos:
    """Dynamically resolves all catalog/status/currency/bank/system IDs from SQL (zero hardcoded IDs)."""

    def __init__(self, runner: SQLRunnerProtocol | None = None) -> None:
        self._runner = runner or CanonicalCoreSQLRunner()

    def cargar_snapshot(self, tx: SQLTransactionContext | None = None) -> CatalogoDinamicoSnapshot:
        db = tx or self._runner
        sistemas = {
            str(r["Descripcion"]).strip().upper(): int(r["SistemaID"])
            for r in db.fetch_all(
                "SELECT SistemaID, Descripcion FROM dbo.Proveedor_SistemasIntegracion WHERE Activo = 1"
            )
            if r.get("Descripcion") is not None
        }
        estatus_prov = {
            str(r["Descripcion"]).strip().upper(): int(r["EstatusProveedorID"])
            for r in db.fetch_all(
                "SELECT EstatusProveedorID, Descripcion FROM dbo.Proveedor_EstatusProveedor WHERE Activo = 1"
            )
            if r.get("Descripcion") is not None
        }
        estatus_sync = {
            str(r["Descripcion"]).strip().upper(): int(r["EstatusSincronizacionID"])
            for r in db.fetch_all(
                "SELECT EstatusSincronizacionID, Descripcion FROM dbo.Proveedor_EstatusSincronizacion WHERE Activo = 1"
            )
            if r.get("Descripcion") is not None
        }
        monedas = {
            str(r["ClaveMoneda"]).strip().upper(): int(r["MonedaID"])
            for r in db.fetch_all(
                "SELECT MonedaID, ClaveMoneda FROM dbo.Proveedor_Monedas WHERE Activo = 1"
            )
            if r.get("ClaveMoneda") is not None
        }
        regimenes = {
            str(r["ClaveSAT"]).strip().upper(): int(r["RegimenFiscalID"])
            for r in db.fetch_all(
                "SELECT RegimenFiscalID, ClaveSAT FROM dbo.Proveedor_RegimenFiscal WHERE Activo = 1"
            )
            if r.get("ClaveSAT") is not None
        }
        tipos_prov = {
            str(r["Descripcion"]).strip().upper(): int(r["TipoProveedorID"])
            for r in db.fetch_all(
                "SELECT TipoProveedorID, Descripcion FROM dbo.Proveedor_TipoProveedor WHERE Activo = 1"
            )
            if r.get("Descripcion") is not None
        }
        docs_rows = db.fetch_all(
            "SELECT TipoDocumentoID, Descripcion, EsObligatorio FROM dbo.Proveedor_TipoDocumento WHERE Activo = 1"
        )
        tipos_doc = {
            str(r["Descripcion"]).strip().upper(): int(r["TipoDocumentoID"])
            for r in docs_rows
            if r.get("Descripcion") is not None
        }
        obligatorios = frozenset(
            str(r["Descripcion"]).strip().upper()
            for r in docs_rows
            if r.get("Descripcion") is not None and bool(r.get("EsObligatorio"))
        )
        bancos_rows = db.fetch_all(
            "SELECT BancoID, ClaveBanco, NombreBanco FROM dbo.Proveedor_Bancos WHERE Activo = 1"
        )
        bancos_por_clave: dict[str, int] = {}
        bancos_clave_por_id: dict[int, str] = {}
        for r in bancos_rows:
            bid = int(r["BancoID"])
            clave = str(r.get("ClaveBanco") or "").strip().upper()
            if clave:
                bancos_por_clave[clave] = bid
            bancos_clave_por_id[bid] = clave
        return CatalogoDinamicoSnapshot(
            sistemas_integracion=sistemas,
            estatus_proveedor=estatus_prov,
            estatus_sincronizacion=estatus_sync,
            monedas_por_clave=monedas,
            regimenes_por_clave_sat=regimenes,
            tipos_proveedor_por_desc=tipos_prov,
            tipos_documento_por_desc=tipos_doc,
            documentos_obligatorios_proveedor=obligatorios,
            bancos_por_clave=bancos_por_clave,
            bancos_clave_por_id=bancos_clave_por_id,
        )


class PuenteAutorizacionesOficialSQL:
    """Reuses dbo.Usuario_Autorizaciones and exact canonical SP signatures (migration 038)."""

    def __init__(self, runner: SQLRunnerProtocol | None = None) -> None:
        self._runner = runner or CanonicalCoreSQLRunner()

    @staticmethod
    def entidad_nombre_para(tipo_alta: TipoAltaMaestra) -> str:
        return (
            "CRM_ClientesSolicitudesAlta"
            if tipo_alta == TipoAltaMaestra.CLIENTE
            else "Proveedor_Catalogo"
        )

    @staticmethod
    def tipo_autorizacion_para(tipo_alta: TipoAltaMaestra) -> str:
        return (
            TIPO_AUTORIZACION_CLIENTE_ALTA
            if tipo_alta == TipoAltaMaestra.CLIENTE
            else TIPO_AUTORIZACION_PROVEEDOR_ALTA
        )

    @staticmethod
    def _folio_autorizacion_determinista(expediente: ExpedienteAltaCanonico) -> str:
        digest = hashlib.sha256(
            f"{expediente.tipo_alta.value}:{expediente.expediente_id}:{expediente.version_numero}:{expediente.payload_version_hash}".encode("utf-8")
        ).hexdigest()[:14].upper()
        prefix = "AUTC" if expediente.tipo_alta == TipoAltaMaestra.CLIENTE else "AUTP"
        return f"{prefix}-{expediente.version_numero:02d}-{digest}"[:30]

    def crear_o_reemplazar_autorizacion(
        self,
        *,
        expediente: ExpedienteAltaCanonico,
        usuario_solicitante_id: int,
        tx: SQLTransactionContext | None = None,
    ) -> dict[str, Any]:
        db = tx or self._runner
        entidad_nombre = self.entidad_nombre_para(expediente.tipo_alta)
        tipo_cod = self.tipo_autorizacion_para(expediente.tipo_alta)
        folio_aut = self._folio_autorizacion_determinista(expediente)
        justificacion = json.dumps(
            {
                "tipo_alta": expediente.tipo_alta.value,
                "folio": expediente.folio,
                "empresa_id": expediente.empresa_id,
                "version_numero": expediente.version_numero,
                "payload_version_hash": expediente.payload_version_hash,
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        rows = db.fetch_all(
            "DECLARE @out_id BIGINT; "
            "EXEC dbo.sp_Usuario_CrearAutorizacion "
            "@FolioAutorizacion=%s, @TipoAutorizacionCodigo=%s, @EntidadNombre=%s, @EntidadID=%s, "
            "@FolioReferencia=%s, @UsuarioSolicitanteID=%s, @Monto=%s, @MonedaID=%s, "
            "@Justificacion=%s, @UnidadNegocioID=%s, @AutorizacionID=@out_id OUTPUT; "
            "SELECT @out_id AS AutorizacionID, %s AS FolioAutorizacion;",
            (
                folio_aut,
                tipo_cod,
                entidad_nombre,
                expediente.expediente_id,
                expediente.folio,
                int(usuario_solicitante_id),
                None,
                None,
                justificacion[:2000],
                expediente.unidad_negocio_pk,
                folio_aut,
            ),
        )
        if not rows or not rows[0].get("AutorizacionID"):
            raise RuntimeError("SP_USUARIO_CREAR_AUTORIZACION_SIN_RESPUESTA")
        return dict(rows[0])

    def resolver_autorizacion(
        self,
        *,
        autorizacion_id: int,
        usuario_autorizador_id: int,
        aprobar: bool,
        comentario: str,
        evidencia: EvidenciaAutorizacionDefinitiva | None = None,
        tx: SQLTransactionContext | None = None,
    ) -> dict[str, Any]:
        db = tx or self._runner
        resultado = "AUTORIZADA" if aprobar else "RECHAZADA"
        payload_comment = (
            f"{comentario} | {json.dumps(evidencia.to_dict(), sort_keys=True, separators=(',', ':'))}"
            if evidencia is not None
            else comentario
        )
        rows = db.fetch_all(
            "EXEC dbo.sp_Usuario_ResolverAutorizacion "
            "@AutorizacionID=%s, @UsuarioAutorizadorID=%s, @Resultado=%s, @Comentarios=%s",
            (int(autorizacion_id), int(usuario_autorizador_id), resultado, payload_comment[:2000]),
        )
        if not rows:
            raise RuntimeError("SP_USUARIO_RESOLVER_AUTORIZACION_SIN_RESPUESTA")
        return dict(rows[0])

    def invalidar_autorizaciones_previas(
        self,
        *,
        expediente: ExpedienteAltaCanonico,
        motivo: str,
        tx: SQLTransactionContext | None = None,
    ) -> int:
        db = tx or self._runner
        entidad_nombre = self.entidad_nombre_para(expediente.tipo_alta)
        return db.execute(
            "UPDATE dbo.Usuario_Autorizaciones "
            "SET EstatusAutorizacion = 'CANCELADA', Activo = 0, ComentariosResolucionFinal = %s "
            "WHERE EntidadNombre = %s AND EntidadID = %s AND Activo = 1",
            (str(motivo)[:500], entidad_nombre, expediente.expediente_id),
        )

    def obtener_autorizacion_vigente(
        self,
        *,
        expediente: ExpedienteAltaCanonico,
        tx: SQLTransactionContext | None = None,
    ) -> dict[str, Any] | None:
        if expediente.autorizacion_sql_id is None:
            return None
        db = tx or self._runner
        entidad_nombre = self.entidad_nombre_para(expediente.tipo_alta)
        rows = db.fetch_all(
            "SELECT AutorizacionID, FolioAutorizacion, EntidadNombre, EntidadID, "
            "EstatusAutorizacion, Justificacion, ComentariosResolucionFinal, Activo "
            "FROM dbo.Usuario_Autorizaciones "
            "WHERE AutorizacionID = %s AND EntidadNombre = %s AND EntidadID = %s",
            (int(expediente.autorizacion_sql_id), entidad_nombre, expediente.expediente_id),
        )
        if not rows:
            return None
        row = dict(rows[0])
        if row.get("Activo") in (True, 1) and str(row.get("EstatusAutorizacion") or "").strip().upper() == "AUTORIZADA":
            proyectar_autorizacion_edicion(
                row,
                entidad_id_esperada=expediente.expediente_id,
                entidad_nombre_esperada=entidad_nombre,
            )
        return row


class PuenteTareasOficialSQL:
    """Reuses dbo.Sistema_Tareas (Mis Tareas) and TareaSistemaPayload with idempotent insert & closure."""

    def __init__(self, runner: SQLRunnerProtocol | None = None) -> None:
        self._runner = runner or CanonicalCoreSQLRunner()

    def crear_tarea(
        self,
        *,
        expediente: ExpedienteAltaCanonico,
        etapa: str,
        rol_destino: str,
        titulo: str,
        descripcion: str,
        creado_por_usuario_id: int,
        checkpoint_envelope: str | None = None,
        tx: SQLTransactionContext | None = None,
    ) -> TareaSistemaPayload:
        db = tx or self._runner
        dedup = hashlib.sha256(
            f"ALTAS:{expediente.expediente_id}:{etapa}:{rol_destino}:{expediente.version_numero}:{expediente.payload_version_hash}".encode("utf-8")
        ).hexdigest()[:24]
        codigo = f"TAREA-ALTA-{dedup}"
        entidad_nombre = PuenteAutorizacionesOficialSQL.entidad_nombre_para(expediente.tipo_alta)
        payload = TareaSistemaPayload(
            origen_modulo="MASTER_DATA_ONBOARDING",
            entidad_nombre=entidad_nombre,
            entidad_id=expediente.expediente_id,
            folio_referencia=expediente.folio,
            titulo=titulo[:200],
            descripcion=descripcion[:500],
            empresa_id=expediente.empresa_id,
            unidad_negocio_pk=expediente.unidad_negocio_pk or "",
            usuario_solicitante_id=int(creado_por_usuario_id),
            rol_destino_parametrico=str(rol_destino).strip().upper(),
            idempotency_key=codigo,
            accion_tarea="CREAR",
        )
        meta_obj: dict[str, Any] = {
            "etapa": etapa,
            "rol_destino": payload.rol_destino_parametrico,
            "version_numero": expediente.version_numero,
            "payload_version_hash": expediente.payload_version_hash,
        }
        if checkpoint_envelope:
            meta_obj["state_checkpoint"] = json.loads(checkpoint_envelope)
        metadata = json.dumps(meta_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        db.execute(
            "IF NOT EXISTS (SELECT 1 FROM dbo.Sistema_Tareas WHERE CodigoTarea = %s) "
            "INSERT INTO dbo.Sistema_Tareas "
            "(CodigoTarea, TipoTarea, EstadoTarea, Prioridad, TituloTarea, Descripcion, "
            "Modulo, EntidadTipo, EntidadID, CreadoPorUsuarioID, MetadataJSON, EsTareaSistema, CreatedAt) "
            "VALUES (%s, %s, 'PENDIENTE', 'ALTA', %s, %s, %s, %s, %s, %s, %s, 1, SYSUTCDATETIME())",
            (
                payload.idempotency_key,
                payload.idempotency_key,
                etapa,
                payload.titulo,
                payload.descripcion,
                payload.origen_modulo,
                payload.entidad_nombre,
                payload.entidad_id,
                int(creado_por_usuario_id),
                metadata,
            ),
        )
        return payload

    def registrar_checkpoint_estado_proveedor(
        self,
        *,
        expediente: ExpedienteAltaCanonico,
        actor_usuario_id: int,
        tx: SQLTransactionContext,
    ) -> str:
        """Persist sanitized workflow state checkpoint in dbo.Sistema_Tareas for restart recovery (zero raw banking/vault PII)."""
        codigo = f"CHK-PROV-{expediente.expediente_id}"
        envelope = _encode_state_envelope(expediente=expediente, include_full_payload=False)
        affected = tx.execute(
            "UPDATE dbo.Sistema_Tareas "
            "SET MetadataJSON = %s, Descripcion = %s, UpdatedAt = SYSUTCDATETIME() "
            "WHERE CodigoTarea = %s AND Modulo = 'MASTER_DATA_ONBOARDING'",
            (
                envelope,
                f"Checkpoint {expediente.folio} estado={expediente.estado.value} v{expediente.version_numero}",
                codigo,
            ),
        )
        if affected == 0:
            tx.execute(
                "INSERT INTO dbo.Sistema_Tareas "
                "(CodigoTarea, TipoTarea, EstadoTarea, Prioridad, TituloTarea, Descripcion, "
                "Modulo, EntidadTipo, EntidadID, CreadoPorUsuarioID, MetadataJSON, EsTareaSistema, CreatedAt) "
                "VALUES (%s, 'CHECKPOINT_ESTADO_ALTA', 'CERRADA', 'BAJA', %s, %s, "
                "'MASTER_DATA_ONBOARDING', 'Proveedor_Catalogo', %s, %s, %s, 1, SYSUTCDATETIME())",
                (
                    codigo,
                    f"[CHECKPOINT] PROVEEDOR {expediente.folio}",
                    f"Checkpoint {expediente.folio} estado={expediente.estado.value} v{expediente.version_numero}",
                    expediente.expediente_id,
                    int(actor_usuario_id),
                    envelope,
                ),
            )
        return codigo

    def leer_checkpoint_estado_proveedor(
        self,
        *,
        proveedor_id: str,
        tx: SQLTransactionContext | None = None,
    ) -> dict[str, Any] | None:
        db = tx or self._runner
        rows = db.fetch_all(
            "SELECT TOP 1 MetadataJSON FROM dbo.Sistema_Tareas "
            "WHERE CodigoTarea = %s AND Modulo = 'MASTER_DATA_ONBOARDING'",
            (f"CHK-PROV-{proveedor_id}",),
        )
        if not rows:
            return None
        return _parse_state_envelope(rows[0].get("MetadataJSON"))

    def cerrar_tarea_obsoleta(
        self,
        *,
        codigo_tarea: str,
        motivo: str,
        actor_usuario_id: int,
        tx: SQLTransactionContext | None = None,
    ) -> int:
        db = tx or self._runner
        return db.execute(
            "UPDATE dbo.Sistema_Tareas "
            "SET EstadoTarea = 'CANCELADA', FechaCierre = SYSUTCDATETIME(), UpdatedAt = SYSUTCDATETIME() "
            "WHERE CodigoTarea = %s AND Modulo = 'MASTER_DATA_ONBOARDING' AND EstadoTarea = 'PENDIENTE'",
            (str(codigo_tarea).strip(),),
        )


class PuenteNotificacionesOficial:
    """Builds deduplicated, PII/CLABE-safe notifications compatible with core.communications."""

    def __init__(
        self,
        destinatarios_resolver: Callable[[ExpedienteAltaCanonico, str], Sequence[DestinatarioNotificacion]] | None = None,
        dispatcher: Callable[[IntencionNotificacionAlta], None] | None = None,
    ) -> None:
        self._resolver = destinatarios_resolver
        self._dispatcher = dispatcher

    _EVENT_TYPE_MAP: Mapping[str, EventType] = {
        "ALTA_ENVIADA_A_AUDITORIA": EventType.ASIGNACION_TAREA,
        "ALTA_CORREGIDA_REENVIADA": EventType.ASIGNACION_TAREA,
        "ALTA_DEVUELTA_CORRECCION": EventType.DECISION_AUDITORIA,
        "ALTA_VALIDADA_PENDIENTE_AUTORIZACION": EventType.DECISION_AUDITORIA,
        "ALTA_RECHAZADA": EventType.DECISION_AUDITORIA,
        "ALTA_AUTORIZADA_EDARSAHUB_AUTORITATIVO": EventType.DECISION_AUDITORIA,
        "ALTA_CONCILIADA_TODOS_DESTINOS": EventType.CIERRE_WORKFLOW,
        "ALTA_RECONCILIACION_PARCIAL": EventType.CIERRE_WORKFLOW,
        "ALTA_BLOQUEADA_ACREDITACION_EXTERNA": EventType.CIERRE_WORKFLOW,
        "ALTA_ERROR_EJECUCION": EventType.CIERRE_WORKFLOW,
    }

    @classmethod
    def to_notification_event(cls, intent: IntencionNotificacionAlta) -> NotificationEvent:
        """Convert onboarding notification intent into canonical core.communications.NotificationEvent."""
        canonical_event = cls._EVENT_TYPE_MAP.get(intent.evento, EventType.ASIGNACION_TAREA)
        return NotificationEvent(
            evento=canonical_event,
            modulo=intent.modulo,
            canal=ChannelType(intent.canal),
            entidad_tipo="ALTA_MAESTRA",
            entidad_id=intent.entidad_id,
            datos={
                "subevento_alta": intent.evento,
                "folio": intent.folio,
                "rol_destinatario": intent.rol_destinatario,
                "deduplication_key": intent.deduplication_key,
                "resumen": intent.resumen_seguro,
            },
            destinatario_usuario_id=str(intent.destinatario_usuario_id),
        )

    def emitir(self, *, expediente: ExpedienteAltaCanonico, evento: str, resumen: str) -> list[IntencionNotificacionAlta]:
        destinatarios = list(self._resolver(expediente, evento)) if self._resolver else [
            DestinatarioNotificacion(
                usuario_id=expediente.solicitante_id,
                rol_destinatario="SOLICITANTE",
                canal=ChannelType.EMAIL,
            )
        ]
        emitidas: list[IntencionNotificacionAlta] = []
        for dest in destinatarios:
            dedup = hashlib.sha256(
                f"{expediente.expediente_id}:{evento}:{expediente.version_numero}:{dest.canal.value}:{dest.usuario_id}".encode("utf-8")
            ).hexdigest()
            intent = IntencionNotificacionAlta(
                modulo="MASTER_DATA_ONBOARDING",
                evento=evento,
                canal=dest.canal.value,
                modo_envio=SendMode.REAL.value,
                entidad_id=expediente.expediente_id,
                folio=expediente.folio,
                destinatario_usuario_id=dest.usuario_id,
                rol_destinatario=dest.rol_destinatario,
                deduplication_key=dedup,
                resumen_seguro=resumen[:500],
            )
            if self._dispatcher is not None:
                self._dispatcher(intent)
            emitidas.append(intent)
        return emitidas


class ClienteCRMWorkflowBridge:
    """Reuses CRMComercialService + dbo.CRM_ClientesSolicitudesAlta / Historial / CRM_Cuentas / Cliente_Catalogo.

    Eliminates COUNT(*) + 1 via transactional sp_getapplock + UPDLOCK/HOLDLOCK.
    Respects exact NVARCHAR(20) EstatusSolicitud and NVARCHAR(500) Comentario limits.
    """

    def __init__(
        self,
        runner: SQLRunnerProtocol | None = None,
        crm_service: CRMComercialService | None = None,
    ) -> None:
        self._runner = runner or CanonicalCoreSQLRunner()
        self._crm_service = crm_service

    @property
    def crm_service_class(self) -> type[CRMComercialService]:
        return CRMComercialService

    def listar_solicitudes_crm_canonicas(
        self,
        *,
        empresa_id: str | None = None,
        estatus: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Delegates listing directly to existing canonical CRMComercialService (zero duplicate query logic)."""
        svc = self._crm_service or CRMComercialService({})
        return svc.listar_solicitudes_alta(empresa_id=empresa_id, estatus=estatus, limit=limit, offset=offset)

    def verificar_duplicados_cliente(
        self,
        *,
        tx: SQLTransactionContext,
        empresa_id: str,
        rfc: str,
        excluir_solicitud_id: str | None = None,
    ) -> None:
        clean_rfc = str(rfc or "").strip().upper()
        cat_rows = tx.fetch_all(
            "SELECT TOP 1 ClienteID, CodigoCliente FROM dbo.Cliente_Catalogo "
            "WHERE UPPER(RFC) = %s AND Activo = 1",
            (clean_rfc,),
        )
        if cat_rows:
            raise DuplicateMasterDataError(
                f"DUPLICADO_RFC_CLIENTE_CATALOGO:{clean_rfc}:{cat_rows[0].get('CodigoCliente') or cat_rows[0].get('ClienteID')}"
            )
        sql = (
            "SELECT TOP 1 SolicitudID, FolioSolicitud, EstatusSolicitud "
            "FROM dbo.CRM_ClientesSolicitudesAlta "
            "WHERE EmpresaID = %s AND UPPER(RFC) = %s AND Activo = 1 "
            "AND EstatusSolicitud NOT IN ('RECHAZADA', 'CANCELADA')"
        )
        params: list[Any] = [empresa_id, clean_rfc]
        if excluir_solicitud_id:
            sql += " AND SolicitudID <> %s"
            params.append(excluir_solicitud_id)
        pending_rows = tx.fetch_all(sql, tuple(params))
        if pending_rows:
            raise DuplicateMasterDataError(
                f"DUPLICADO_SOLICITUD_ACTIVA_CLIENTE:{clean_rfc}:{pending_rows[0].get('FolioSolicitud')}"
            )

    def generar_folio_crm_concurrente(self, *, tx: SQLTransactionContext, empresa_id: str) -> str:
        """Concurrency-safe monotonic SOL-###### generator using sp_getapplock + UPDLOCK, HOLDLOCK."""
        _acquire_sql_applock(tx, f"EDARSAHUB:CRM_SOLICITUD_FOLIO:{empresa_id}")
        rows = tx.fetch_all(
            "SELECT ISNULL(MAX(TRY_CAST(SUBSTRING(FolioSolicitud, 5, 20) AS BIGINT)), 0) + 1 AS next_seq "
            "FROM dbo.CRM_ClientesSolicitudesAlta WITH (UPDLOCK, HOLDLOCK) "
            "WHERE EmpresaID = %s AND FolioSolicitud LIKE 'SOL-%'",
            (empresa_id,),
        )
        seq = int((rows[0] if rows else {}).get("next_seq") or 1)
        return f"SOL-{seq:06d}"

    def crear_solicitud_borrador(
        self,
        *,
        tx: SQLTransactionContext,
        empresa_id: str,
        unidad_negocio_pk: str | None,
        actor: ActorAutenticadoSQL,
        payload: Mapping[str, Any],
        expediente_inicial: ExpedienteAltaCanonico,
    ) -> tuple[str, str]:
        self.verificar_duplicados_cliente(tx=tx, empresa_id=empresa_id, rfc=str(payload.get("rfc") or ""))
        solicitud_id = expediente_inicial.expediente_id
        folio = self.generar_folio_crm_concurrente(tx=tx, empresa_id=empresa_id)
        exp_con_folio = ExpedienteAltaCanonico(
            **{**expediente_inicial.__dict__, "folio": folio}
        )
        meta_obs = _encode_state_envelope(expediente=exp_con_folio, include_full_payload=True)
        sql_estatus = ESTADO_TO_CRM_SQL_ESTATUS[EstadoSolicitudAlta.BORRADOR]
        tx.execute(
            "INSERT INTO dbo.CRM_ClientesSolicitudesAlta "
            "(SolicitudID, EmpresaID, SucursalID, FolioSolicitud, OrigenEntidad, CuentaID, "
            "NombreComercial, RazonSocial, RFC, RegimenFiscal, UsoCFDI, EmailFacturacion, TelefonoFacturacion, "
            "Calle, NumeroExterior, NumeroInterior, Colonia, Municipio, Ciudad, Estado, Pais, CodigoPostal, "
            "ContactoPrincipalNombre, ContactoPrincipalEmail, ContactoPrincipalTelefono, ContactoPrincipalPuesto, "
            "RequiereCredito, LimiteCreditoSolicitado, DiasCreditoSolicitados, CondicionesPagoSolicitadas, "
            "ObservacionesSolicitante, EstatusSolicitud, SolicitadoPorUserID, FechaSolicitud, Activo, CreatedBy, CreatedAt, UpdatedAt) "
            "VALUES (%s, %s, %s, %s, 'DIRECTO', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
            "%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, SYSUTCDATETIME(), 1, %s, SYSUTCDATETIME(), SYSUTCDATETIME())",
            (
                solicitud_id,
                empresa_id,
                unidad_negocio_pk,
                folio,
                payload.get("cuenta_crm_id"),
                payload.get("nombre_comercial"),
                payload.get("razon_social"),
                payload.get("rfc"),
                payload.get("regimen_fiscal"),
                payload.get("uso_cfdi"),
                payload.get("email_facturacion"),
                payload.get("telefono_facturacion"),
                payload.get("calle"),
                payload.get("numero_exterior"),
                payload.get("numero_interior"),
                payload.get("colonia"),
                payload.get("municipio"),
                payload.get("ciudad"),
                payload.get("estado"),
                payload.get("pais"),
                payload.get("codigo_postal"),
                payload.get("contacto_principal_nombre"),
                payload.get("contacto_principal_email"),
                payload.get("contacto_principal_telefono"),
                payload.get("contacto_principal_puesto"),
                1 if payload.get("requiere_credito") else 0,
                payload.get("limite_credito_solicitado", 0.0),
                payload.get("dias_credito_solicitados", 0),
                payload.get("condiciones_pago_solicitadas"),
                meta_obs,
                sql_estatus,
                actor.sql_user_uuid_ref,
                actor.sql_user_uuid_ref,
            ),
        )
        self.registrar_historial(
            tx=tx,
            solicitud_id=solicitud_id,
            estado_anterior=None,
            estado_nuevo=EstadoSolicitudAlta.BORRADOR,
            comentario=f"Precarga inicial v1 hash={expediente_inicial.payload_version_hash}",
            actor=actor,
        )
        return solicitud_id, folio

    def actualizar_estado_con_concurrencia(
        self,
        *,
        tx: SQLTransactionContext,
        solicitud_id: str,
        estado_esperado: EstadoSolicitudAlta,
        expediente_nuevo: ExpedienteAltaCanonico,
        actor: ActorAutenticadoSQL,
        comentario: str,
        actualizar_campos_maestros: bool = False,
        cliente_id_generado: int | None = None,
        motivo_rechazo: str | None = None,
    ) -> None:
        """Optimistic concurrency update verifying affected rowcount == 1 and <= 20 char SQL status."""
        sql_est_esperado = ESTADO_TO_CRM_SQL_ESTATUS[estado_esperado]
        sql_est_nuevo = ESTADO_TO_CRM_SQL_ESTATUS[expediente_nuevo.estado]
        meta_obs = _encode_state_envelope(expediente=expediente_nuevo, include_full_payload=True)

        sets = [
            "EstatusSolicitud = %s",
            "ObservacionesSolicitante = %s",
            "UpdatedBy = %s",
            "UpdatedAt = SYSUTCDATETIME()",
        ]
        params: list[Any] = [sql_est_nuevo, meta_obs, actor.sql_user_uuid_ref]

        if expediente_nuevo.estado == EstadoSolicitudAlta.ENVIADA:
            sets.append("FechaEnvio = SYSUTCDATETIME()")
        elif expediente_nuevo.estado in {
            EstadoSolicitudAlta.EN_REVISION_AUDITOR,
            EstadoSolicitudAlta.VALIDADA_AUDITOR,
            EstadoSolicitudAlta.DEVUELTA_CORRECCION,
        }:
            sets.extend(["RevisadoPorUserID = %s", "FechaRevision = SYSUTCDATETIME()"])
            params.append(actor.sql_user_uuid_ref)
        elif expediente_nuevo.estado == EstadoSolicitudAlta.APROBADA:
            sets.extend(["AutorizadoPorUserID = %s", "FechaAutorizacion = SYSUTCDATETIME()"])
            params.append(actor.sql_user_uuid_ref)
        elif expediente_nuevo.estado == EstadoSolicitudAlta.RECHAZADA:
            sets.extend(["RechazadoPorUserID = %s", "FechaRechazo = SYSUTCDATETIME()", "MotivoRechazo = %s"])
            params.extend([actor.sql_user_uuid_ref, str(motivo_rechazo or "")[:500]])

        if cliente_id_generado is not None:
            sets.append("ClienteIDGenerado = %s")
            params.append(int(cliente_id_generado))

        if actualizar_campos_maestros:
            p = expediente_nuevo.payload
            sets.extend(["RFC = %s", "RazonSocial = %s", "NombreComercial = %s"])
            params.extend([p.get("rfc"), p.get("razon_social"), p.get("nombre_comercial")])

        params.extend([solicitud_id, sql_est_esperado])
        affected = tx.execute(
            f"UPDATE dbo.CRM_ClientesSolicitudesAlta SET {', '.join(sets)} "
            "WHERE SolicitudID = %s AND EstatusSolicitud = %s AND Activo = 1",
            tuple(params),
        )
        if affected != 1:
            raise ConcurrencyConflictError(
                f"CONCURRENCY_CONFLICT_CRM_SOLICITUD:{solicitud_id}:{sql_est_esperado}->{sql_est_nuevo}"
            )
        self.registrar_historial(
            tx=tx,
            solicitud_id=solicitud_id,
            estado_anterior=estado_esperado,
            estado_nuevo=expediente_nuevo.estado,
            comentario=comentario,
            actor=actor,
        )

    def guardar_checkpoint_destinos_en_curso(
        self,
        *,
        tx: SQLTransactionContext,
        solicitud_id: str,
        estado_esperado: EstadoSolicitudAlta,
        expediente_parcial: ExpedienteAltaCanonico,
        actor: ActorAutenticadoSQL,
    ) -> None:
        """Persist per-destination reconciliation progress immediately inside loop for mid-execution crash recovery."""
        sql_est_esperado = ESTADO_TO_CRM_SQL_ESTATUS[estado_esperado]
        meta_obs = _encode_state_envelope(expediente=expediente_parcial, include_full_payload=True)
        affected = tx.execute(
            "UPDATE dbo.CRM_ClientesSolicitudesAlta "
            "SET ObservacionesSolicitante = %s, UpdatedBy = %s, UpdatedAt = SYSUTCDATETIME() "
            "WHERE SolicitudID = %s AND EstatusSolicitud = %s AND Activo = 1",
            (meta_obs, actor.sql_user_uuid_ref, solicitud_id, sql_est_esperado),
        )
        if affected != 1:
            raise ConcurrencyConflictError(
                f"CONCURRENCY_CONFLICT_CRM_CHECKPOINT:{solicitud_id}:{sql_est_esperado}"
            )

    def registrar_historial(
        self,
        *,
        tx: SQLTransactionContext,
        solicitud_id: str,
        estado_anterior: EstadoSolicitudAlta | None,
        estado_nuevo: EstadoSolicitudAlta,
        comentario: str,
        actor: ActorAutenticadoSQL,
    ) -> None:
        sql_ant = ESTADO_TO_CRM_SQL_ESTATUS[estado_anterior] if estado_anterior is not None else None
        sql_nvo = ESTADO_TO_CRM_SQL_ESTATUS[estado_nuevo]
        tx.execute(
            "INSERT INTO dbo.CRM_ClientesSolicitudesAltaHistorial "
            "(SolicitudID, EstatusAnterior, EstatusNuevo, Comentario, CambiadoPorUserID) "
            "VALUES (%s, %s, %s, %s, %s)",
            (solicitud_id, sql_ant, sql_nvo, str(comentario)[:500], actor.sql_user_uuid_ref),
        )

    def materializar_en_cliente_catalogo(
        self,
        *,
        tx: SQLTransactionContext,
        expediente: ExpedienteAltaCanonico,
        catalogos: CatalogoDinamicoSnapshot,
        actor: ActorAutenticadoSQL,
    ) -> int:
        """Authoritative EDARSAHUB Cliente_Catalogo registration with dynamic MonedaID & CRM_Cuentas link."""
        p = expediente.payload
        existing = tx.fetch_all(
            "SELECT TOP 1 ClienteID FROM dbo.Cliente_Catalogo WHERE UPPER(RFC) = %s AND Activo = 1",
            (str(p.get("rfc") or "").strip().upper(),),
        )
        if existing:
            cliente_id = int(existing[0]["ClienteID"])
        else:
            moneda_id = catalogos.require_moneda_id(str(p.get("clave_moneda") or "MXN"))
            rows = tx.fetch_all(
                "INSERT INTO dbo.Cliente_Catalogo "
                "(CodigoCliente, RFC, RazonSocial, NombreComercial, TipoPersona, MonedaID, "
                "LimiteCredito, DiasCredito, EmailPrincipal, TelefonoPrincipal, "
                "CodigoPostalFiscal, Ciudad, Estado, Pais, Activo, FechaAlta, CreatedBy) "
                "OUTPUT INSERTED.ClienteID "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, SYSUTCDATETIME(), %s)",
                (
                    expediente.folio[:20],
                    p.get("rfc"),
                    p.get("razon_social"),
                    p.get("nombre_comercial"),
                    p.get("tipo_persona", "M"),
                    moneda_id,
                    p.get("limite_credito_solicitado", 0.0),
                    p.get("dias_credito_solicitados", 0),
                    p.get("email_facturacion") or p.get("contacto_principal_email"),
                    p.get("telefono_facturacion") or p.get("contacto_principal_telefono"),
                    p.get("codigo_postal"),
                    p.get("ciudad"),
                    p.get("estado"),
                    p.get("pais", "MEXICO"),
                    str(actor.usuario_id),
                ),
            )
            cliente_id = int(rows[0]["ClienteID"])

        cuenta_crm_id = p.get("cuenta_crm_id")
        if cuenta_crm_id:
            tx.execute(
                "UPDATE dbo.CRM_Cuentas "
                "SET ClienteID = %s, TipoCuenta = 'CLIENTE', RazonSocialSnapshot = %s, "
                "RFCSnapshot = %s, UpdatedBy = %s, UpdatedAt = SYSUTCDATETIME() "
                "WHERE CuentaID = %s",
                (cliente_id, p.get("razon_social"), p.get("rfc"), actor.sql_user_uuid_ref, str(cuenta_crm_id)),
            )
        return cliente_id

    def recuperar_expediente_cliente(
        self,
        *,
        solicitud_id: str,
        tx: SQLTransactionContext | None = None,
    ) -> ExpedienteAltaCanonico | None:
        """Full SQL restart recovery of a Cliente onboarding expediente."""
        db = tx or self._runner
        rows = db.fetch_all(
            "SELECT SolicitudID, EmpresaID, SucursalID, FolioSolicitud, ClienteIDGenerado, "
            "NombreComercial, RazonSocial, RFC, ObservacionesSolicitante, EstatusSolicitud, Activo "
            "FROM dbo.CRM_ClientesSolicitudesAlta "
            "WHERE SolicitudID = %s AND Activo = 1",
            (solicitud_id,),
        )
        if not rows:
            return None
        row = rows[0]
        env = _parse_state_envelope(row.get("ObservacionesSolicitante"))
        if env is None:
            raise ValueError(f"CRM_SOLICITUD_ESTADO_ENVELOPE_NO_ENCONTRADO:{solicitud_id}")

        sql_est = str(row.get("EstatusSolicitud") or "").strip().upper()
        estado_sql = CRM_SQL_ESTATUS_TO_ESTADO.get(sql_est)
        estado_env = EstadoSolicitudAlta(str(env["estado"]))
        estado_final = estado_sql or estado_env
        if estado_sql is not None and estado_sql != estado_env:
            estado_final = estado_sql

        destinos = {
            k: EstadoIntegracionDestino.from_dict(v)
            for k, v in (env.get("estados_destinos") or {}).items()
            if isinstance(v, Mapping)
        }
        return ExpedienteAltaCanonico(
            expediente_id=str(row["SolicitudID"]),
            folio=str(row["FolioSolicitud"]),
            tipo_alta=TipoAltaMaestra.CLIENTE,
            empresa_id=str(env["empresa_id"]),
            unidad_negocio_pk=env.get("unidad_negocio_pk"),
            solicitante_id=int(env["solicitante_id"]),
            solicitante_email=str(env["solicitante_email"]),
            estado=estado_final,
            version_numero=int(env["version_numero"]),
            payload=dict(env.get("payload") or {}),
            payload_version_hash=str(env["payload_version_hash"]),
            sistemas_destino=tuple(SistemaDestinoAlta(s) for s in (env.get("sistemas_destino") or ())),
            creado_en_utc=str(env.get("creado_en_utc") or ""),
            actualizado_en_utc=str(env.get("actualizado_en_utc") or ""),
            auditor_id=env.get("auditor_id"),
            auditor_email=env.get("auditor_email"),
            validacion_auditor_version_hash=env.get("validacion_auditor_version_hash"),
            observaciones_auditoria=tuple(
                ObservacionAuditoria.from_dict(o) for o in (env.get("observaciones_auditoria") or ())
            ),
            autorizacion_sql_id=env.get("autorizacion_sql_id"),
            autorizacion_sql_folio=env.get("autorizacion_sql_folio"),
            autorizador_id=env.get("autorizador_id"),
            autorizador_email=env.get("autorizador_email"),
            autorizacion_version_hash=env.get("autorizacion_version_hash"),
            autorizacion_evidencia=dict(env["autorizacion_evidencia"]) if env.get("autorizacion_evidencia") else None,
            entidad_canonica_id=int(row["ClienteIDGenerado"]) if row.get("ClienteIDGenerado") is not None else env.get("entidad_canonica_id"),
            tarea_activa_ref=env.get("tarea_activa_ref"),
            estados_destinos=destinos,
        )


class ProveedorCanonicoSQLBridge:
    """Reuses dbo.Proveedor_Catalogo, Documentos, CuentasBancarias, Bancos & Integracion.

    Eliminates MAX(ProveedorID) + 1 via transactional sp_getapplock + IDENTITY-derived
    CodigoProveedor (PROV-######) assigned atomically inside the same transaction.
    """

    def __init__(self, runner: SQLRunnerProtocol | None = None) -> None:
        self._runner = runner or CanonicalCoreSQLRunner()

    def verificar_duplicados_proveedor(
        self,
        *,
        tx: SQLTransactionContext,
        rfc: str,
        clabes: Sequence[str],
        excluir_proveedor_id: int | None = None,
    ) -> None:
        clean_rfc = str(rfc or "").strip().upper()
        sql_rfc = "SELECT TOP 1 ProveedorID, CodigoProveedor FROM dbo.Proveedor_Catalogo WHERE UPPER(RFC) = %s AND Activo = 1"
        params_rfc: list[Any] = [clean_rfc]
        if excluir_proveedor_id is not None:
            sql_rfc += " AND ProveedorID <> %s"
            params_rfc.append(int(excluir_proveedor_id))
        dup_rfc = tx.fetch_all(sql_rfc, tuple(params_rfc))
        if dup_rfc:
            raise DuplicateMasterDataError(
                f"DUPLICADO_RFC_PROVEEDOR_CATALOGO:{clean_rfc}:{dup_rfc[0].get('CodigoProveedor') or dup_rfc[0].get('ProveedorID')}"
            )
        for clabe in clabes:
            clean_clabe = str(clabe or "").strip()
            if not clean_clabe:
                continue
            sql_clabe = "SELECT TOP 1 ProveedorID FROM dbo.Proveedor_CuentasBancarias WHERE CLABE = %s AND Activa = 1"
            params_clabe: list[Any] = [clean_clabe]
            if excluir_proveedor_id is not None:
                sql_clabe += " AND ProveedorID <> %s"
                params_clabe.append(int(excluir_proveedor_id))
            dup_clabe = tx.fetch_all(sql_clabe, tuple(params_clabe))
            if dup_clabe:
                raise DuplicateMasterDataError(
                    f"DUPLICADO_CLABE_PROVEEDOR:****{clean_clabe[-4:]}:{dup_clabe[0].get('ProveedorID')}"
                )

    def crear_proveedor_en_revision(
        self,
        *,
        tx: SQLTransactionContext,
        catalogos: CatalogoDinamicoSnapshot,
        actor: ActorAutenticadoSQL,
        payload: Mapping[str, Any],
    ) -> tuple[int, str]:
        """Concurrency-safe supplier insert: sp_getapplock + IDENTITY PK -> atomic PROV-###### code."""
        _acquire_sql_applock(tx, "EDARSAHUB:PROVEEDOR_CODIGO_GEN")
        clabes = [str(c.get("clabe") or "").strip() for c in (payload.get("cuentas_bancarias") or ())]
        self.verificar_duplicados_proveedor(tx=tx, rfc=str(payload.get("rfc") or ""), clabes=clabes)

        estatus_rev_id = catalogos.require_estatus_proveedor_id("EN REVISION")
        regimen_id = catalogos.require_regimen_fiscal_id(str(payload["clave_regimen_fiscal_sat"]))
        tipo_prov_id = catalogos.require_tipo_proveedor_id(str(payload["tipo_proveedor_descripcion"]))
        moneda_id = catalogos.require_moneda_id(str(payload["clave_moneda"]))
        temp_code = f"TMP-{uuid.uuid4().hex[:14].upper()}"

        rows = tx.fetch_all(
            "INSERT INTO dbo.Proveedor_Catalogo "
            "(CodigoProveedor, RFC, CURP, RazonSocial, NombreComercial, TipoPersona, "
            "RegimenFiscalID, TipoProveedorID, EstatusProveedorID, DiasCredito, LimiteCredito, MonedaID, "
            "EmailPrincipal, TelefonoPrincipal, Ciudad, Estado, Pais, CodigoPostal, "
            "PortalHabilitado, ExpedienteCompleto, Activo, FechaAlta, FechaModificacion) "
            "OUTPUT INSERTED.ProveedorID "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0, 1, 1, SYSUTCDATETIME(), SYSUTCDATETIME())",
            (
                temp_code,
                payload.get("rfc"),
                payload.get("curp"),
                payload.get("razon_social"),
                payload.get("nombre_comercial"),
                payload.get("tipo_persona", "M"),
                regimen_id,
                tipo_prov_id,
                estatus_rev_id,
                int(payload.get("dias_credito", 0)),
                float(payload.get("limite_credito", 0.0)),
                moneda_id,
                payload.get("email_principal"),
                payload.get("telefono_principal"),
                payload.get("ciudad"),
                payload.get("estado"),
                payload.get("pais", "MEXICO"),
                payload.get("codigo_postal"),
            ),
        )
        if not rows or not rows[0].get("ProveedorID"):
            raise RuntimeError("PROVEEDOR_CATALOGO_INSERT_SIN_IDENTITY")
        proveedor_id = int(rows[0]["ProveedorID"])
        codigo = f"PROV-{proveedor_id:06d}"
        affected = tx.execute(
            "UPDATE dbo.Proveedor_Catalogo "
            "SET CodigoProveedor = %s, FechaModificacion = SYSUTCDATETIME() "
            "WHERE ProveedorID = %s AND CodigoProveedor = %s",
            (codigo, proveedor_id, temp_code),
        )
        if affected != 1:
            raise ConcurrencyConflictError(f"CONCURRENCY_CONFLICT_PROVEEDOR_CODIGO:{proveedor_id}")

        self.sincronizar_documentos_y_cuentas(
            tx=tx,
            proveedor_id=proveedor_id,
            catalogos=catalogos,
            actor=actor,
            payload=payload,
            reemplazar_anteriores=False,
        )
        return proveedor_id, codigo

    def actualizar_datos_proveedor_en_revision(
        self,
        *,
        tx: SQLTransactionContext,
        proveedor_id: int,
        catalogos: CatalogoDinamicoSnapshot,
        actor: ActorAutenticadoSQL,
        payload: Mapping[str, Any],
    ) -> None:
        """Atomically updates supplier master, supersedes old docs/accounts, and returns status to EN REVISION."""
        clabes = [str(c.get("clabe") or "").strip() for c in (payload.get("cuentas_bancarias") or ())]
        self.verificar_duplicados_proveedor(
            tx=tx,
            rfc=str(payload.get("rfc") or ""),
            clabes=clabes,
            excluir_proveedor_id=proveedor_id,
        )
        estatus_rev_id = catalogos.require_estatus_proveedor_id("EN REVISION")
        regimen_id = catalogos.require_regimen_fiscal_id(str(payload["clave_regimen_fiscal_sat"]))
        tipo_prov_id = catalogos.require_tipo_proveedor_id(str(payload["tipo_proveedor_descripcion"]))
        moneda_id = catalogos.require_moneda_id(str(payload["clave_moneda"]))

        affected = tx.execute(
            "UPDATE dbo.Proveedor_Catalogo "
            "SET RFC = %s, CURP = %s, RazonSocial = %s, NombreComercial = %s, TipoPersona = %s, "
            "RegimenFiscalID = %s, TipoProveedorID = %s, EstatusProveedorID = %s, "
            "DiasCredito = %s, LimiteCredito = %s, MonedaID = %s, "
            "EmailPrincipal = %s, TelefonoPrincipal = %s, Ciudad = %s, Estado = %s, Pais = %s, CodigoPostal = %s, "
            "FechaModificacion = SYSUTCDATETIME() "
            "WHERE ProveedorID = %s AND Activo = 1",
            (
                payload.get("rfc"),
                payload.get("curp"),
                payload.get("razon_social"),
                payload.get("nombre_comercial"),
                payload.get("tipo_persona", "M"),
                regimen_id,
                tipo_prov_id,
                estatus_rev_id,
                int(payload.get("dias_credito", 0)),
                float(payload.get("limite_credito", 0.0)),
                moneda_id,
                payload.get("email_principal"),
                payload.get("telefono_principal"),
                payload.get("ciudad"),
                payload.get("estado"),
                payload.get("pais", "MEXICO"),
                payload.get("codigo_postal"),
                int(proveedor_id),
            ),
        )
        if affected != 1:
            raise ConcurrencyConflictError(f"CONCURRENCY_CONFLICT_PROVEEDOR_UPDATE:{proveedor_id}")
        self.sincronizar_documentos_y_cuentas(
            tx=tx,
            proveedor_id=proveedor_id,
            catalogos=catalogos,
            actor=actor,
            payload=payload,
            reemplazar_anteriores=True,
        )

    def sincronizar_documentos_y_cuentas(
        self,
        *,
        tx: SQLTransactionContext,
        proveedor_id: int,
        catalogos: CatalogoDinamicoSnapshot,
        actor: ActorAutenticadoSQL,
        payload: Mapping[str, Any],
        reemplazar_anteriores: bool = False,
    ) -> None:
        if reemplazar_anteriores:
            tx.execute(
                "UPDATE dbo.Proveedor_Documentos SET Vigente = 0, Activo = 0 WHERE ProveedorID = %s AND Activo = 1",
                (int(proveedor_id),),
            )
            tx.execute(
                "UPDATE dbo.Proveedor_CuentasBancarias SET Activa = 0 WHERE ProveedorID = %s AND Activa = 1",
                (int(proveedor_id),),
            )
        for doc in payload.get("documentos") or ():
            tipo_doc_id = catalogos.require_tipo_documento_id(str(doc["tipo_documento_descripcion"]))
            nombre_arch = str(doc["nombre_archivo"])
            ext = nombre_arch[nombre_arch.rfind("."):].lower() if "." in nombre_arch else None
            tx.execute(
                "INSERT INTO dbo.Proveedor_Documentos "
                "(ProveedorID, TipoDocumentoID, NombreArchivo, NombreOriginalArchivo, RutaArchivo, "
                "ExtensionArchivo, TamanoBytes, FechaEmision, FechaVencimiento, Vigente, Validado, "
                "FechaCarga, UsuarioCarga, HashArchivo, Activo) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 1, 0, SYSUTCDATETIME(), %s, %s, 1)",
                (
                    int(proveedor_id),
                    tipo_doc_id,
                    nombre_arch,
                    nombre_arch,
                    doc["ruta_archivo"],
                    ext[:10] if ext else None,
                    doc.get("tamano_bytes"),
                    doc.get("fecha_emision"),
                    doc.get("fecha_vencimiento"),
                    actor.normalized_email,
                    doc["hash_archivo"],
                ),
            )
        for cta in payload.get("cuentas_bancarias") or ():
            cta_moneda_id = catalogos.require_moneda_id(str(cta["clave_moneda"]))
            banco_id, _ = catalogos.resolve_banco_id(
                clave_banco=cta.get("clave_banco"),
                banco_id=cta.get("banco_id"),
            )
            tx.execute(
                "INSERT INTO dbo.Proveedor_CuentasBancarias "
                "(ProveedorID, BancoID, MonedaID, TitularCuenta, RFC_Titular, Cuenta, CLABE, EsPrincipal, Validada, Activa) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 0, 1)",
                (
                    int(proveedor_id),
                    banco_id,
                    cta_moneda_id,
                    cta["titular_cuenta"],
                    cta["rfc_titular"],
                    cta["cuenta"],
                    cta["clabe"],
                    1 if cta.get("es_principal", True) else 0,
                ),
            )

    def activar_proveedor_en_edarsahub(
        self,
        *,
        tx: SQLTransactionContext,
        proveedor_id: int,
        catalogos: CatalogoDinamicoSnapshot,
    ) -> None:
        estatus_rev_id = catalogos.require_estatus_proveedor_id("EN REVISION")
        estatus_activo_id = catalogos.require_estatus_proveedor_id("ACTIVO")
        affected = tx.execute(
            "UPDATE dbo.Proveedor_Catalogo "
            "SET EstatusProveedorID = %s, FechaModificacion = SYSUTCDATETIME() "
            "WHERE ProveedorID = %s AND EstatusProveedorID IN (%s, %s) AND Activo = 1",
            (estatus_activo_id, int(proveedor_id), estatus_rev_id, estatus_activo_id),
        )
        if affected != 1:
            raise ConcurrencyConflictError(f"CONCURRENCY_CONFLICT_PROVEEDOR_CATALOGO:{proveedor_id}")

    def upsert_integracion_destino(
        self,
        *,
        tx: SQLTransactionContext,
        proveedor_id: int,
        sistema_id: int,
        clave_externa: str | None,
        estatus_sync_id: int,
        idempotency_key: str,
        payload_version_hash: str,
        verificado_post_escritura: bool,
        codigo_bloqueo: str | None,
    ) -> None:
        """Persistent idempotent per-destination reconciliation state in dbo.Proveedor_Integracion.

        Respects ClaveExterna VARCHAR(50) NOT NULL using deterministic pending marker when unverified.
        """
        non_null_key = (
            str(clave_externa).strip()[:50]
            if clave_externa and str(clave_externa).strip()
            else f"{_PENDING_EXTERNAL_KEY_PREFIX}{idempotency_key[:16]}"
        )
        meta_msg = json.dumps(
            {
                "idempotency_key": idempotency_key,
                "payload_version_hash": payload_version_hash,
                "verificado_post_escritura": bool(verificado_post_escritura),
                "codigo_bloqueo": codigo_bloqueo,
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )[:1000]
        existing = tx.fetch_all(
            "SELECT IntegracionID FROM dbo.Proveedor_Integracion WITH (UPDLOCK, HOLDLOCK) "
            "WHERE ProveedorID = %s AND SistemaID = %s AND Activo = 1",
            (int(proveedor_id), int(sistema_id)),
        )
        if existing:
            tx.execute(
                "UPDATE dbo.Proveedor_Integracion "
                "SET ClaveExterna = %s, UltimaSincronizacion = SYSUTCDATETIME(), "
                "EstatusSincronizacionID = %s, MensajeError = %s "
                "WHERE IntegracionID = %s",
                (non_null_key, int(estatus_sync_id), meta_msg, int(existing[0]["IntegracionID"])),
            )
        else:
            tx.execute(
                "INSERT INTO dbo.Proveedor_Integracion "
                "(ProveedorID, SistemaID, ClaveExterna, UltimaSincronizacion, EstatusSincronizacionID, MensajeError, Activo) "
                "VALUES (%s, %s, %s, SYSUTCDATETIME(), %s, %s, 1)",
                (int(proveedor_id), int(sistema_id), non_null_key, int(estatus_sync_id), meta_msg),
            )

    def consultar_integraciones(
        self,
        *,
        proveedor_id: int,
        tx: SQLTransactionContext | None = None,
    ) -> list[dict[str, Any]]:
        db = tx or self._runner
        return db.fetch_all(
            "SELECT pi.IntegracionID, pi.ProveedorID, pi.SistemaID, s.Descripcion AS SistemaDesc, "
            "pi.ClaveExterna, pi.EstatusSincronizacionID, es.Descripcion AS EstatusSyncDesc, pi.MensajeError "
            "FROM dbo.Proveedor_Integracion pi "
            "INNER JOIN dbo.Proveedor_SistemasIntegracion s ON s.SistemaID = pi.SistemaID "
            "INNER JOIN dbo.Proveedor_EstatusSincronizacion es ON es.EstatusSincronizacionID = pi.EstatusSincronizacionID "
            "WHERE pi.ProveedorID = %s AND pi.Activo = 1",
            (int(proveedor_id),),
        )

    def recuperar_expediente_proveedor(
        self,
        *,
        proveedor_id: int,
        checkpoint: Mapping[str, Any] | None,
        catalogos: CatalogoDinamicoSnapshot,
        tx: SQLTransactionContext | None = None,
    ) -> ExpedienteAltaCanonico | None:
        """Full SQL restart recovery of a Proveedor onboarding expediente from canonical tables."""
        db = tx or self._runner
        rows = db.fetch_all(
            "SELECT ProveedorID, CodigoProveedor, RFC, CURP, RazonSocial, NombreComercial, TipoPersona, "
            "RegimenFiscalID, TipoProveedorID, EstatusProveedorID, DiasCredito, LimiteCredito, MonedaID, "
            "EmailPrincipal, TelefonoPrincipal, Ciudad, Estado, Pais, CodigoPostal, Activo "
            "FROM dbo.Proveedor_Catalogo WHERE ProveedorID = %s AND Activo = 1",
            (int(proveedor_id),),
        )
        if not rows or not checkpoint:
            return None
        row = rows[0]

        # Rehydrate authoritative fiscal docs & bank accounts directly from canonical SQL tables
        doc_rows = db.fetch_all(
            "SELECT d.TipoDocumentoID, td.Descripcion AS TipoDocDesc, d.NombreArchivo, d.RutaArchivo, "
            "d.FechaEmision, d.FechaVencimiento, d.HashArchivo, d.TamanoBytes "
            "FROM dbo.Proveedor_Documentos d "
            "INNER JOIN dbo.Proveedor_TipoDocumento td ON td.TipoDocumentoID = d.TipoDocumentoID "
            "WHERE d.ProveedorID = %s AND d.Activo = 1 AND d.Vigente = 1",
            (int(proveedor_id),),
        )
        cta_rows = db.fetch_all(
            "SELECT c.BancoID, b.ClaveBanco, m.ClaveMoneda, c.TitularCuenta, c.RFC_Titular, "
            "c.Cuenta, c.CLABE, c.EsPrincipal "
            "FROM dbo.Proveedor_CuentasBancarias c "
            "LEFT JOIN dbo.Proveedor_Bancos b ON b.BancoID = c.BancoID "
            "INNER JOIN dbo.Proveedor_Monedas m ON m.MonedaID = c.MonedaID "
            "WHERE c.ProveedorID = %s AND c.Activa = 1",
            (int(proveedor_id),),
        )

        # Hydrate persisted per-destination reconciliation state from dbo.Proveedor_Integracion
        estados_destinos: dict[str, EstadoIntegracionDestino] = {
            k: EstadoIntegracionDestino.from_dict(v)
            for k, v in (checkpoint.get("estados_destinos") or {}).items()
            if isinstance(v, Mapping)
        }
        for ir in self.consultar_integraciones(proveedor_id=int(proveedor_id), tx=tx):
            sis_desc = str(ir.get("SistemaDesc") or "").strip().upper()
            if not sis_desc:
                continue
            raw_key = str(ir.get("ClaveExterna") or "").strip()
            real_key = None if raw_key.startswith(_PENDING_EXTERNAL_KEY_PREFIX) or not raw_key else raw_key
            meta = {}
            try:
                if ir.get("MensajeError"):
                    meta = json.loads(str(ir["MensajeError"]))
            except Exception:
                meta = {}
            prev = estados_destinos.get(sis_desc)
            estados_destinos[sis_desc] = EstadoIntegracionDestino(
                sistema_destino=sis_desc,
                sistema_integracion_id=int(ir["SistemaID"]),
                tabla_destino=prev.tabla_destino if prev else ("dbo.proveedores" if sis_desc == "SOFTRESTAURANT" else "dbo.Proveedor"),
                estatus_sincronizacion_desc=str(ir.get("EstatusSyncDesc") or "PENDIENTE").strip().upper(),
                estatus_sincronizacion_id=int(ir["EstatusSincronizacionID"]),
                idempotency_key=str(meta.get("idempotency_key") or (prev.idempotency_key if prev else "")),
                clave_externa=real_key,
                verificado_post_escritura=bool(meta.get("verificado_post_escritura", False)),
                codigo_bloqueo=meta.get("codigo_bloqueo"),
                mensaje_error=prev.mensaje_error if prev else None,
                actualizado_en_utc=prev.actualizado_en_utc if prev else "",
            )

        # Merge full payload from canonical SQL tables (so unmasked fiscal/banking data is never in Sistema_Tareas)
        moneda_by_id = {v: k for k, v in catalogos.monedas_por_clave.items()}
        regimen_by_id = {v: k for k, v in catalogos.regimenes_por_clave_sat.items()}
        tipo_by_id = {v: k for k, v in catalogos.tipos_proveedor_por_desc.items()}

        rehydrated_payload = dict(checkpoint.get("payload") or {})
        rehydrated_payload.update({
            "rfc": str(row["RFC"]).strip().upper(),
            "curp": str(row.get("CURP") or "").strip().upper(),
            "razon_social": str(row["RazonSocial"]).strip(),
            "nombre_comercial": str(row.get("NombreComercial") or "").strip(),
            "tipo_persona": str(row.get("TipoPersona") or "M").strip().upper()[:1],
            "clave_regimen_fiscal_sat": regimen_by_id.get(int(row["RegimenFiscalID"]), rehydrated_payload.get("clave_regimen_fiscal_sat", "")) if row.get("RegimenFiscalID") is not None else rehydrated_payload.get("clave_regimen_fiscal_sat", ""),
            "tipo_proveedor_descripcion": tipo_by_id.get(int(row["TipoProveedorID"]), rehydrated_payload.get("tipo_proveedor_descripcion", "")) if row.get("TipoProveedorID") is not None else rehydrated_payload.get("tipo_proveedor_descripcion", ""),
            "clave_moneda": moneda_by_id.get(int(row["MonedaID"]), rehydrated_payload.get("clave_moneda", "")) if row.get("MonedaID") is not None else rehydrated_payload.get("clave_moneda", ""),
            "dias_credito": int(row.get("DiasCredito") or 0),
            "limite_credito": round(float(row.get("LimiteCredito") or 0.0), 2),
            "email_principal": str(row.get("EmailPrincipal") or "").strip().lower(),
            "telefono_principal": str(row.get("TelefonoPrincipal") or "").strip(),
            "ciudad": str(row.get("Ciudad") or "").strip(),
            "estado": str(row.get("Estado") or "").strip(),
            "pais": str(row.get("Pais") or "MEXICO").strip(),
            "codigo_postal": str(row.get("CodigoPostal") or "").strip(),
            "documentos": [
                {
                    "tipo_documento_descripcion": str(d["TipoDocDesc"]).strip().upper(),
                    "nombre_archivo": str(d["NombreArchivo"]).strip(),
                    "ruta_archivo": str(d["RutaArchivo"]).strip(),
                    "hash_archivo": str(d["HashArchivo"]).strip().lower(),
                    "fecha_emision": d.get("FechaEmision"),
                    "fecha_vencimiento": d.get("FechaVencimiento"),
                    "tamano_bytes": d.get("TamanoBytes"),
                }
                for d in doc_rows
            ],
            "cuentas_bancarias": [
                {
                    "clave_banco": str(c.get("ClaveBanco") or "").strip().upper(),
                    "banco_id": int(c["BancoID"]) if c.get("BancoID") is not None else None,
                    "clave_moneda": str(c["ClaveMoneda"]).strip().upper(),
                    "titular_cuenta": str(c["TitularCuenta"]).strip(),
                    "rfc_titular": str(c.get("RFC_Titular") or "").strip().upper(),
                    "cuenta": str(c.get("Cuenta") or "").strip(),
                    "clabe": str(c.get("CLABE") or "").strip(),
                    "es_principal": bool(c.get("EsPrincipal", True)),
                }
                for c in cta_rows
            ],
        })

        return ExpedienteAltaCanonico(
            expediente_id=str(row["ProveedorID"]),
            folio=str(row["CodigoProveedor"]),
            tipo_alta=TipoAltaMaestra.PROVEEDOR,
            empresa_id=str(checkpoint["empresa_id"]),
            unidad_negocio_pk=checkpoint.get("unidad_negocio_pk"),
            solicitante_id=int(checkpoint["solicitante_id"]),
            solicitante_email=str(checkpoint["solicitante_email"]),
            estado=EstadoSolicitudAlta(str(checkpoint["estado"])),
            version_numero=int(checkpoint["version_numero"]),
            payload=rehydrated_payload,
            payload_version_hash=str(checkpoint["payload_version_hash"]),
            sistemas_destino=tuple(SistemaDestinoAlta(s) for s in (checkpoint.get("sistemas_destino") or ())),
            creado_en_utc=str(checkpoint.get("creado_en_utc") or ""),
            actualizado_en_utc=str(checkpoint.get("actualizado_en_utc") or ""),
            auditor_id=checkpoint.get("auditor_id"),
            auditor_email=checkpoint.get("auditor_email"),
            validacion_auditor_version_hash=checkpoint.get("validacion_auditor_version_hash"),
            observaciones_auditoria=tuple(
                ObservacionAuditoria.from_dict(o) for o in (checkpoint.get("observaciones_auditoria") or ())
            ),
            autorizacion_sql_id=checkpoint.get("autorizacion_sql_id"),
            autorizacion_sql_folio=checkpoint.get("autorizacion_sql_folio"),
            autorizador_id=checkpoint.get("autorizador_id"),
            autorizador_email=checkpoint.get("autorizador_email"),
            autorizacion_version_hash=checkpoint.get("autorizacion_version_hash"),
            autorizacion_evidencia=dict(checkpoint["autorizacion_evidencia"]) if checkpoint.get("autorizacion_evidencia") else None,
            entidad_canonica_id=int(row["ProveedorID"]),
            tarea_activa_ref=checkpoint.get("tarea_activa_ref"),
            estados_destinos=estados_destinos,
        )


class RepositorioAltasSQLCanonico:
    """Unified SQL-First transactional facade coordinating CRM, Proveedores, Authorizations, Tasks, and Catalogs."""

    def __init__(
        self,
        *,
        runner: SQLRunnerProtocol | None = None,
        catalogos: CatalogosSQLDinamicos | None = None,
        crm_bridge: ClienteCRMWorkflowBridge | None = None,
        proveedor_bridge: ProveedorCanonicoSQLBridge | None = None,
        autorizaciones: PuenteAutorizacionesOficialSQL | None = None,
        tareas: PuenteTareasOficialSQL | None = None,
        notificaciones: PuenteNotificacionesOficial | None = None,
    ) -> None:
        self.runner = runner or CanonicalCoreSQLRunner()
        self.catalogos = catalogos or CatalogosSQLDinamicos(self.runner)
        self.crm = crm_bridge or ClienteCRMWorkflowBridge(self.runner)
        self.proveedores = proveedor_bridge or ProveedorCanonicoSQLBridge(self.runner)
        self.autorizaciones = autorizaciones or PuenteAutorizacionesOficialSQL(self.runner)
        self.tareas = tareas or PuenteTareasOficialSQL(self.runner)
        self.notificaciones = notificaciones or PuenteNotificacionesOficial()

    @contextmanager
    def transaction(self) -> Iterator[SQLTransactionContext]:
        with self.runner.transaction() as tx:
            yield tx
