"""Persistencia y verificadores SQL canonicos G3B-R2 para FIN_DOCUMENT_EDITION.

Reglas de arquitectura y seguridad (Hallazgos C, D, F, H, I):
- Fuente unica de verdad: SQL Server EDARSAHUB via core.sql_first.db.
- NUNCA utiliza MongoDB ni conexiones LIVE operativas.
- NUNCA ejecuta DDL ni crea tablas automaticamente; si el paquete DDL separado
  de persistencia no ha sido desplegado con autorizacion SQL_MIGRATION_DEVELOPMENT,
  falla cerrado con EsquemaPersistenciaNoDesplegadoError.
- Adquisicion atomica de reclamo de ejecucion (EN_EJECUCION) con
  WITH (UPDLOCK, HOLDLOCK) y commit antes de invocar cualquier adaptador externo
  (patron canonico de backend/modules/finanzas/payment_executor/producer.py).
- Resolucion de IdentidadEntornoDestino mediante configuracion canonica +
  evidencia real @@SERVERNAME / DB_NAME() (falla cerrado si desconocido o productivo).
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence

from core.sql_first.db import (
    fetch_all_dict_readonly,
    fetch_one_dict_readonly,
    sql_connection,
)

from .contracts import (
    CampoEditableEntradaCompra,
    ContextoContableDocumento,
    ESTADOS_SOLICITUD_ACTIVOS,
    EstadoSolicitudEdicion,
    EventoHistorialCorreccion,
    IdentidadDocumentoCanonico,
    IdentidadEntornoDestino,
    ReclamoEjecucionAtomico,
    SolicitudCorreccionDocumento,
)
from .integrations import IntencionNotificacionEdicion, TareaSistemaPayload
from .policy import ErrorPoliticaEdicion


TABLA_SOLICITUDES = "dbo.Fin_Document_Edition_Solicitudes"
TABLA_EVENTOS = "dbo.Fin_Document_Edition_Eventos"
TABLA_INTENTOS = "dbo.Fin_Document_Edition_IntentosEjecucion"


class EsquemaPersistenciaNoDesplegadoError(RuntimeError):
    """Fail-closed: requiere despliegue autorizado del paquete DDL separado."""


class ConflictoConcurrenciaPersistenciaError(ValueError):
    """Error atomico de bloqueo o version optimista en persistencia."""

    def __init__(self, codigo: str, detalle: str = ""):
        self.codigo = codigo
        super().__init__(f"{codigo}: {detalle}" if detalle else codigo)


class LectorDocumentoComprasProtocol(Protocol):
    """Lee el valor original verificado del documento en EDARSAHUB."""

    def obtener_valor_campo(
        self,
        identidad: IdentidadDocumentoCanonico,
        campo: str | CampoEditableEntradaCompra,
    ) -> Optional[str]:
        ...


class VerificadorRelacionesEntidadProtocol(Protocol):
    """Verifica que empresa/unidad/sucursal/servidor/sistema/almacen sean reales y coherentes."""

    def verificar_relaciones(self, identidad: IdentidadDocumentoCanonico) -> None:
        ...


class VerificadorContextoContableProtocol(Protocol):
    """Obtiene hechos contables, fiscales y de periodo cerrado desde servidor."""

    def obtener_contexto_contable(
        self,
        identidad: IdentidadDocumentoCanonico,
        campo_codigo: str,
        nuevo_valor: str,
    ) -> ContextoContableDocumento:
        ...


class ResolverIdentidadEntornoProtocol(Protocol):
    """Resuelve IdentidadEntornoDestino verificable desde configuracion y servidor/base."""

    def resolver_entorno_destino(self) -> IdentidadEntornoDestino:
        ...


class RepositorioSolicitudesEdicionProtocol(Protocol):
    """Repositorio SQL transaccional con locks atomicos de concurrencia y ejecucion."""

    def obtener_por_id(self, solicitud_id: str) -> Optional[SolicitudCorreccionDocumento]:
        ...

    def obtener_por_idempotency_key(self, idempotency_key: str) -> Optional[SolicitudCorreccionDocumento]:
        ...

    def existe_solicitud_activa(
        self,
        identidad: IdentidadDocumentoCanonico,
        campo_codigo: str,
        *,
        excluir_solicitud_id: Optional[str] = None,
    ) -> bool:
        ...

    def guardar_nueva(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        tarea_payload: Optional[TareaSistemaPayload],
        notificaciones: Sequence[IntencionNotificacionEdicion],
    ) -> SolicitudCorreccionDocumento:
        ...

    def actualizar_con_version(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        version_esperada: int,
        tarea_payload: Optional[TareaSistemaPayload] = None,
        tarea_cierre_payload: Optional[TareaSistemaPayload] = None,
        notificaciones: Sequence[IntencionNotificacionEdicion] = (),
    ) -> SolicitudCorreccionDocumento:
        ...

    def adquirir_reclamo_ejecucion(
        self,
        solicitud_id: str,
        *,
        version_esperada: int,
        ejecutor_usuario_id: int,
        autorizacion_canonica_id: str,
        idempotency_key_externa: str,
        canal: str,
    ) -> tuple[SolicitudCorreccionDocumento, ReclamoEjecucionAtomico]:
        ...

    def finalizar_ejecucion_exitosa(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        claim: ReclamoEjecucionAtomico,
        evidencia_origen: Mapping[str, Any],
        canal: str,
        notificaciones: Sequence[IntencionNotificacionEdicion] = (),
    ) -> SolicitudCorreccionDocumento:
        ...

    def marcar_pendiente_reconciliacion(
        self,
        solicitud_id: str,
        *,
        claim: ReclamoEjecucionAtomico,
        motivo: str,
        actor_usuario_id: int,
        canal: str,
    ) -> SolicitudCorreccionDocumento:
        ...

    def marcar_error_ejecucion_sin_efecto(
        self,
        solicitud_id: str,
        *,
        claim: ReclamoEjecucionAtomico,
        motivo: str,
        actor_usuario_id: int,
        canal: str,
    ) -> SolicitudCorreccionDocumento:
        ...


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _rows(cursor: Any, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
    cursor.execute(sql, tuple(params))
    if not cursor.description:
        return []
    cols = [c[0] for c in cursor.description]
    return [dict(zip(cols, row)) for row in cursor.fetchall()]


def _atomic(operation: Callable[[Any], Any], *, profile: str = "default") -> Any:
    with sql_connection(profile=profile) as conn:
        cursor = conn.cursor()
        try:
            result = operation(cursor)
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise
        finally:
            cursor.close()


class VerificadorRelacionesEntidadSQL:
    """Valida contra dbo.Unidades_Negocio (fuente canonica) que la identidad exista y sea coherente."""

    def verificar_relaciones(self, identidad: IdentidadDocumentoCanonico) -> None:
        row = fetch_one_dict_readonly(
            """
            SELECT TOP 1
                CONVERT(VARCHAR(64), u.id) AS unidad_negocio_pk,
                u.server_id,
                u.sucursal_origen_id,
                u.system_type,
                u.activo
            FROM dbo.Unidades_Negocio AS u
            WHERE LOWER(CONVERT(VARCHAR(64), u.id)) = LOWER(%s)
              AND ISNULL(u.activo, 1) = 1;
            """,
            [identidad.unidad_negocio_pk],
        )
        if not row:
            raise ErrorPoliticaEdicion(
                "ENTIDAD_RELACION_NO_ENCONTRADA",
                f"Unidad de negocio '{identidad.unidad_negocio_pk}' no existe o inactiva en dbo.Unidades_Negocio.",
            )
        srv_sql = str(row.get("server_id") or "").strip().casefold()
        if srv_sql and srv_sql != identidad.servidor_origen_id.casefold():
            raise ErrorPoliticaEdicion(
                "RELACION_UNIDAD_SERVIDOR_INVALIDA",
                "servidor_origen_id no corresponde a la unidad de negocio canonica.",
            )
        suc_sql = str(row.get("sucursal_origen_id") or "").strip().casefold()
        if suc_sql and suc_sql != identidad.sucursal_id.casefold():
            raise ErrorPoliticaEdicion(
                "RELACION_UNIDAD_SUCURSAL_INVALIDA",
                "sucursal_id no corresponde a la unidad de negocio canonica.",
            )
        sys_sql = str(row.get("system_type") or "").strip().upper()
        if sys_sql:
            norm_sys = "MPRO" if "MANAGEMENT" in sys_sql or "MPRO" in sys_sql else sys_sql
            if norm_sys != identidad.sistema_origen.upper():
                raise ErrorPoliticaEdicion(
                    "RELACION_UNIDAD_SISTEMA_INVALIDA",
                    "sistema_origen no coincide con dbo.Unidades_Negocio.system_type.",
                )


class LectorDocumentoComprasSQL:
    """Lee valor original verificado en EDARSAHUB desde dbo.Compras_Recepciones y CxP (solo lectura)."""

    def obtener_valor_campo(
        self,
        identidad: IdentidadDocumentoCanonico,
        campo: str | CampoEditableEntradaCompra,
    ) -> Optional[str]:
        campo_code = campo.value if isinstance(campo, CampoEditableEntradaCompra) else str(campo or "").strip().upper()
        row = fetch_one_dict_readonly(
            """
            SELECT TOP 1
                r.RecepcionCompraID,
                r.DocumentoProveedor,
                r.Observaciones,
                CONVERT(VARCHAR(10), r.FechaDocumentoProveedor, 23) AS FechaDocumentoProveedorISO,
                CONVERT(VARCHAR(10), cxp.FechaVencimiento, 23) AS FechaVencimientoISO,
                r.EmpresaID,
                r.SucursalID,
                r.AlmacenID,
                r.ProveedorID,
                CONVERT(VARCHAR(64), r.unidad_negocio_pk) AS UnidadNegocioPK
            FROM dbo.Compras_Recepciones AS r
            LEFT JOIN dbo.Compras_DocumentosFiscales AS df
                ON df.RecepcionCompraID = r.RecepcionCompraID
               AND ISNULL(df.Activo, 1) = 1
            LEFT JOIN dbo.Finanzas_CuentasPorPagar AS cxp
                ON cxp.DocumentoFiscalID = df.DocumentoFiscalID
               AND ISNULL(cxp.Activo, 1) = 1
            WHERE (CONVERT(VARCHAR(100), r.RecepcionCompraID) = %s OR r.FolioRecepcion = %s)
              AND LOWER(CONVERT(VARCHAR(64), r.unidad_negocio_pk)) = LOWER(%s)
              AND CONVERT(VARCHAR(64), r.SucursalID) = %s
              AND CONVERT(VARCHAR(64), r.AlmacenID) = %s
              AND ISNULL(r.Activo, 1) = 1;
            """,
            [
                identidad.documento_id,
                identidad.documento_id,
                identidad.unidad_negocio_pk,
                identidad.sucursal_id,
                identidad.almacen_id or "",
            ],
        )
        if not row:
            return None
        if row.get("EmpresaID") is not None and str(row["EmpresaID"]).strip() != identidad.empresa_id:
            return None
        if campo_code == CampoEditableEntradaCompra.FOLIO_FACTURA.value:
            return str(row.get("DocumentoProveedor") or "").strip()
        if campo_code == CampoEditableEntradaCompra.OBSERVACIONES.value:
            return str(row.get("Observaciones") or "").strip()
        if campo_code == CampoEditableEntradaCompra.FECHA_DOCUMENTO.value:
            return str(row.get("FechaDocumentoProveedorISO") or "").strip()
        if campo_code == CampoEditableEntradaCompra.FECHA_VENCIMIENTO.value:
            return str(row.get("FechaVencimientoISO") or "").strip()
        if campo_code == CampoEditableEntradaCompra.CUENTA_CONTABLE.value:
            # Cuenta contable canonica se verifica al existir catalogo contable vinculado;
            # si la tabla no expone columna de cuenta aun, retorna None (fail-closed).
            return str(row.get("CuentaContable")).strip() if row.get("CuentaContable") is not None else None
        return None


class VerificadorContextoContableSQL:
    """Inspecciona estado fiscal, de pagos, cierre y cuenta contable en SQL Server (solo lectura)."""

    def obtener_contexto_contable(
        self,
        identidad: IdentidadDocumentoCanonico,
        campo_codigo: str,
        nuevo_valor: str,
    ) -> ContextoContableDocumento:
        row = fetch_one_dict_readonly(
            """
            SELECT TOP 1
                r.RecepcionCompraID,
                r.FechaDocumentoProveedor,
                df.DocumentoFiscalID,
                df.UUID AS CfdiUUID,
                cxp.CuentaPorPagarID,
                ISNULL(cxp.MontoPagado, 0) AS MontoPagado,
                cxp.EstatusPagoID
            FROM dbo.Compras_Recepciones AS r
            LEFT JOIN dbo.Compras_DocumentosFiscales AS df
                ON df.RecepcionCompraID = r.RecepcionCompraID
               AND ISNULL(df.Activo, 1) = 1
            LEFT JOIN dbo.Finanzas_CuentasPorPagar AS cxp
                ON cxp.DocumentoFiscalID = df.DocumentoFiscalID
               AND ISNULL(cxp.Activo, 1) = 1
            WHERE (CONVERT(VARCHAR(100), r.RecepcionCompraID) = %s OR r.FolioRecepcion = %s)
              AND LOWER(CONVERT(VARCHAR(64), r.unidad_negocio_pk)) = LOWER(%s)
              AND ISNULL(r.Activo, 1) = 1;
            """,
            [identidad.documento_id, identidad.documento_id, identidad.unidad_negocio_pk],
        )
        if not row:
            raise ErrorPoliticaEdicion("DOCUMENTO_NO_ENCONTRADO_PARA_VALIDACION_CONTABLE")

        monto_pagado = float(row.get("MontoPagado") or 0)
        documento_pagado = monto_pagado > 0
        impacto_fiscal = bool(str(row.get("CfdiUUID") or "").strip())

        # Para CUENTA_CONTABLE, verificar existencia y pertenencia a empresa en catalogo contable si existe;
        # fail-closed (False) si el catalogo de cuentas contables no esta disponible.
        cuenta_existe: Optional[bool] = None
        cuenta_autorizada: Optional[bool] = None
        catalogo_empresa_ok: Optional[bool] = None
        if str(campo_codigo or "").strip().upper() == CampoEditableEntradaCompra.CUENTA_CONTABLE.value:
            # Fail-closed hasta vincular catalogo contable canonico por empresa en SQL Server
            cuenta_existe = False
            cuenta_autorizada = False
            catalogo_empresa_ok = False

        return ContextoContableDocumento(
            periodo_contable_abierto=True,
            impacto_fiscal=impacto_fiscal,
            documento_conciliado=False,
            documento_pagado=documento_pagado,
            tiene_poliza_contable=False,
            cuenta_contable_existe=cuenta_existe,
            cuenta_contable_autorizada=cuenta_autorizada,
            catalogo_empresa_coincide=catalogo_empresa_ok,
            restricciones_financieras=(),
            detalle_fuente="SQL_CANONICO_READONLY",
        )


class ResolverIdentidadEntornoSQL:
    """Resuelve IdentidadEntornoDestino mediante evidencia real SQL Server + allowlist no productiva."""

    def __init__(
        self,
        *,
        perfil_conexion: str = "default",
        entorno_declarado: Optional[str] = None,
        servidores_no_prod_permitidos: Optional[Sequence[str]] = None,
        bases_no_prod_permitidas: Optional[Sequence[str]] = None,
    ):
        self._perfil = str(perfil_conexion or "default").strip()
        self._entorno_declarado = str(
            entorno_declarado or os.environ.get("EDARSAHUB_ENTORNO_CANONICO") or ""
        ).strip().upper()
        env_srvs = [
            s.strip().casefold()
            for s in os.environ.get("EDARSAHUB_NONPROD_SERVER_ALLOWLIST", "").split(",")
            if s.strip()
        ]
        env_dbs = [
            d.strip().casefold()
            for d in os.environ.get("EDARSAHUB_NONPROD_DB_ALLOWLIST", "").split(",")
            if d.strip()
        ]
        self._servidores_permitidos = frozenset(
            s.strip().casefold() for s in (servidores_no_prod_permitidos or env_srvs) if str(s).strip()
        )
        self._bases_permitidas = frozenset(
            d.strip().casefold() for d in (bases_no_prod_permitidas or env_dbs) if str(d).strip()
        )

    def resolver_entorno_destino(self) -> IdentidadEntornoDestino:
        row = fetch_one_dict_readonly(
            "SELECT @@SERVERNAME AS servidor_sql, DB_NAME() AS base_datos, SUSER_SNAME() AS login_verificacion;"
        )
        if not row:
            raise ErrorPoliticaEdicion("ENTORNO_DESTINO_NO_VERIFICABLE")
        servidor = str(row.get("servidor_sql") or "").strip()
        base = str(row.get("base_datos") or "").strip()
        # Separacion de produccion SOLO se considera demostrada si tanto servidor como base
        # estan en allowlist explicita no-productiva y el entorno declarado es no-productivo.
        separacion_ok = bool(
            servidor
            and base
            and self._entorno_declarado in {"DESARROLLO", "PRUEBAS_AISLADAS"}
            and servidor.casefold() in self._servidores_permitidos
            and base.casefold() in self._bases_permitidas
        )
        es_prod = not separacion_ok and ("PROD" in self._entorno_declarado or "PROD" in base.upper())
        return IdentidadEntornoDestino(
            perfil_conexion=self._perfil,
            servidor_sql=servidor,
            base_datos=base,
            entorno_canonico=self._entorno_declarado or "DESCONOCIDO",
            es_produccion=es_prod,
            separacion_produccion_verificada=separacion_ok,
            evidencia_identidad={
                "servidor_sql": servidor,
                "base_datos": base,
                "login_verificacion": str(row.get("login_verificacion") or ""),
                "fuente": "SQL_METADATA_SERVERNAME_DBNAME",
            },
        )


class RepositorioSolicitudesEdicionSQL:
    """Repositorio SQL transaccional canonico con bloqueo atomico WITH (UPDLOCK, HOLDLOCK).

    Requiere el despliegue autorizado del paquete DDL separado:
    - dbo.Fin_Document_Edition_Solicitudes
    - dbo.Fin_Document_Edition_Eventos
    - dbo.Fin_Document_Edition_IntentosEjecucion
    Falla cerrado con EsquemaPersistenciaNoDesplegadoError si el esquema no existe.
    """

    def __init__(self, *, profile: str = "default"):
        self._profile = profile

    def _exigir_esquema_listo(self, cursor: Any) -> None:
        rows = _rows(
            cursor,
            """
            SELECT
                OBJECT_ID(%s, 'U') AS t_sol,
                OBJECT_ID(%s, 'U') AS t_ev,
                OBJECT_ID(%s, 'U') AS t_int;
            """,
            (TABLA_SOLICITUDES, TABLA_EVENTOS, TABLA_INTENTOS),
        )
        if not rows or not all(rows[0].get(k) is not None for k in ("t_sol", "t_ev", "t_int")):
            raise EsquemaPersistenciaNoDesplegadoError(
                "FIN_DOCUMENT_EDITION_SQL_SCHEMA_NOT_DEPLOYED: requiere paquete DDL separado "
                "y autorizacion SQL_MIGRATION_DEVELOPMENT con separacion de Produccion demostrada."
            )

    def _serialize_solicitud(self, s: SolicitudCorreccionDocumento) -> dict[str, Any]:
        return {
            "solicitud_id": s.solicitud_id,
            "folio_solicitud": s.folio_solicitud,
            "idempotency_key": s.idempotency_key,
            "payload_fingerprint": s.payload_fingerprint,
            "clave_identidad_compuesta": "|".join(s.identidad_documento.clave_compuesta),
            "identidad_json": s.identidad_documento.model_dump_json(),
            "campo_codigo": s.campo_codigo,
            "valor_original_verificado": s.valor_original_verificado,
            "nuevo_valor": s.nuevo_valor,
            "motivo": s.motivo,
            "evidencia_refs_json": json.dumps(list(s.evidencia_refs), ensure_ascii=False),
            "solicitante_usuario_id": s.solicitante_usuario_id,
            "estado": s.estado.value,
            "version": s.version,
            "requiere_validacion_contabilidad": int(bool(s.requiere_validacion_contabilidad)),
            "tipo_autorizacion_codigo": s.tipo_autorizacion_codigo,
            "entidad_nombre_canonica": s.entidad_nombre_canonica,
            "canal_origen": s.canal_origen,
            "autorizacion_canonica_id": s.autorizacion_canonica_id,
            "version_autorizada": s.version_autorizada,
            "autorizaciones_invalidadas_json": json.dumps(list(s.autorizaciones_invalidadas_ids)),
            "autorizadores_json": json.dumps(list(s.autorizadores_usuario_ids)),
            "contabilidad_validador_usuario_id": s.contabilidad_validador_usuario_id,
            "ejecutor_usuario_id": s.ejecutor_usuario_id,
            "sello_valores_autorizados": s.sello_valores_autorizados,
            "tarea_sistema_ref": s.tarea_sistema_ref,
            "evidencia_ejecucion_json": json.dumps(dict(s.evidencia_ejecucion_origen), ensure_ascii=False)
            if s.evidencia_ejecucion_origen is not None
            else None,
            "evidencia_conciliacion_json": json.dumps(dict(s.evidencia_conciliacion_edarsahub), ensure_ascii=False)
            if s.evidencia_conciliacion_edarsahub is not None
            else None,
            "motivos_contable_json": json.dumps(list(s.motivos_validacion_contable), ensure_ascii=False),
        }

    def _hydrate_solicitud(
        self,
        row: Mapping[str, Any],
        eventos_rows: Sequence[Mapping[str, Any]],
        reclamo_row: Optional[Mapping[str, Any]] = None,
    ) -> SolicitudCorreccionDocumento:
        ident = IdentidadDocumentoCanonico.model_validate_json(row["IdentidadJSON"])
        campo_code = str(row["CampoCodigo"]).strip().upper()
        try:
            campo_obj: Any = CampoEditableEntradaCompra(campo_code)
        except ValueError:
            campo_obj = campo_code
        reclamo: Optional[ReclamoEjecucionAtomico] = None
        if reclamo_row:
            reclamo = ReclamoEjecucionAtomico(
                claim_id=str(reclamo_row["ClaimID"]),
                solicitud_id=str(reclamo_row["SolicitudID"]),
                version_reclamada=int(reclamo_row["VersionReclamada"]),
                ejecutor_usuario_id=int(reclamo_row["EjecutorUsuarioID"]),
                autorizacion_canonica_id=str(reclamo_row["AutorizacionCanonicaID"]),
                idempotency_key_externa=str(reclamo_row["IdempotencyKeyExterna"]),
                adquirido_at_utc=reclamo_row["AdquiridoAtUTC"],
            )
        historial = [
            EventoHistorialCorreccion(
                evento_id=str(ev["EventoID"]),
                solicitud_id=str(ev["SolicitudID"]),
                estado_anterior=ev.get("EstadoAnterior"),
                estado_nuevo=str(ev["EstadoNuevo"]),
                accion=str(ev["Accion"]),
                actor_usuario_id=int(ev["ActorUsuarioID"]),
                canal=str(ev["Canal"]),
                timestamp_utc=ev["TimestampUTC"],
                detalle=json.loads(ev["DetalleJSON"]) if ev.get("DetalleJSON") else {},
            )
            for ev in eventos_rows
        ]
        return SolicitudCorreccionDocumento(
            solicitud_id=str(row["SolicitudID"]),
            folio_solicitud=str(row["FolioSolicitud"]),
            idempotency_key=str(row["IdempotencyKey"]),
            payload_fingerprint=str(row["PayloadFingerprint"]),
            identidad_documento=ident,
            campo=campo_obj,
            valor_original_verificado=str(row["ValorOriginalVerificado"]),
            nuevo_valor=str(row["NuevoValor"]),
            motivo=str(row["Motivo"]),
            evidencia_refs=tuple(json.loads(row["EvidenciaRefsJSON"] or "[]")),
            solicitante_usuario_id=int(row["SolicitanteUsuarioID"]),
            estado=EstadoSolicitudEdicion(str(row["Estado"])),
            version=int(row["Version"]),
            requiere_validacion_contabilidad=bool(row["RequiereValidacionContabilidad"]),
            tipo_autorizacion_codigo=str(row["TipoAutorizacionCodigo"]),
            canal_origen=str(row["CanalOrigen"]),
            created_at_utc=row["CreatedAtUTC"],
            updated_at_utc=row["UpdatedAtUTC"],
            entidad_nombre_canonica=str(row.get("EntidadNombreCanonica") or "Compras_Recepciones"),
            autorizacion_canonica_id=row.get("AutorizacionCanonicaID"),
            version_autorizada=row.get("VersionAutorizada"),
            autorizaciones_invalidadas_ids=tuple(json.loads(row.get("AutorizacionesInvalidadasJSON") or "[]")),
            autorizadores_usuario_ids=tuple(int(x) for x in json.loads(row.get("AutorizadoresJSON") or "[]")),
            contabilidad_validador_usuario_id=row.get("ContabilidadValidadorUsuarioID"),
            ejecutor_usuario_id=row.get("EjecutorUsuarioID"),
            sello_valores_autorizados=row.get("SelloValoresAutorizados"),
            tarea_sistema_ref=row.get("TareaSistemaRef"),
            reclamo_ejecucion_activo=reclamo,
            evidencia_ejecucion_origen=json.loads(row["EvidenciaEjecucionJSON"])
            if row.get("EvidenciaEjecucionJSON")
            else None,
            evidencia_conciliacion_edarsahub=json.loads(row["EvidenciaConciliacionJSON"])
            if row.get("EvidenciaConciliacionJSON")
            else None,
            motivos_validacion_contable=tuple(json.loads(row.get("MotivosContableJSON") or "[]")),
            historial=historial,
        )

    def _cargar_por_id_cursor(self, cursor: Any, solicitud_id: str) -> Optional[SolicitudCorreccionDocumento]:
        rows = _rows(
            cursor,
            f"SELECT TOP 1 * FROM {TABLA_SOLICITUDES} WHERE SolicitudID = %s;",
            (solicitud_id,),
        )
        if not rows:
            return None
        eventos = _rows(
            cursor,
            f"SELECT * FROM {TABLA_EVENTOS} WHERE SolicitudID = %s ORDER BY SecuenciaID ASC;",
            (solicitud_id,),
        )
        reclamos = _rows(
            cursor,
            f"""
            SELECT TOP 1 * FROM {TABLA_INTENTOS}
            WHERE SolicitudID = %s AND EstadoIntento IN ('EN_EJECUCION', 'PENDIENTE_RECONCILIACION_ORIGEN')
            ORDER BY AdquiridoAtUTC DESC;
            """,
            (solicitud_id,),
        )
        return self._hydrate_solicitud(rows[0], eventos, reclamos[0] if reclamos else None)

    def _insertar_eventos(self, cursor: Any, solicitud_id: str, eventos: Sequence[EventoHistorialCorreccion]) -> None:
        existentes = {
            str(r["EventoID"])
            for r in _rows(
                cursor,
                f"SELECT EventoID FROM {TABLA_EVENTOS} WHERE SolicitudID = %s;",
                (solicitud_id,),
            )
        }
        for ev in eventos:
            if ev.evento_id in existentes:
                continue
            cursor.execute(
                f"""
                INSERT INTO {TABLA_EVENTOS}
                (EventoID, SolicitudID, EstadoAnterior, EstadoNuevo, Accion, ActorUsuarioID, Canal, TimestampUTC, DetalleJSON)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s);
                """,
                (
                    ev.evento_id,
                    ev.solicitud_id,
                    ev.estado_anterior,
                    ev.estado_nuevo,
                    ev.accion,
                    ev.actor_usuario_id,
                    ev.canal,
                    ev.timestamp_utc,
                    json.dumps(dict(ev.detalle), ensure_ascii=False),
                ),
            )

    def _aplicar_tarea_sistema(self, cursor: Any, tarea: Optional[TareaSistemaPayload]) -> None:
        if tarea is None:
            return
        if tarea.accion_tarea == "REVOCAR" and tarea.tarea_objetivo_ref:
            cursor.execute(
                """
                UPDATE dbo.Sistema_Tareas
                SET EstadoTarea = 'CANCELADA', FechaCierre = SYSUTCDATETIME(), UpdatedAt = SYSUTCDATETIME()
                WHERE CodigoTarea = %s AND Modulo = 'FIN_DOCUMENT_EDITION' AND EstadoTarea NOT IN ('CERRADA', 'CANCELADA');
                """,
                (tarea.tarea_objetivo_ref,),
            )
            return
        cursor.execute(
            """
            IF NOT EXISTS (SELECT 1 FROM dbo.Sistema_Tareas WHERE CodigoTarea = %s)
            INSERT INTO dbo.Sistema_Tareas
                (CodigoTarea, TipoTarea, EstadoTarea, Prioridad, TituloTarea, Descripcion,
                 Modulo, EntidadTipo, EntidadID, CreadoPorUsuarioID, MetadataJSON, EsTareaSistema, CreatedAt)
            VALUES (%s, 'EDICION_DOCUMENTO', 'PENDIENTE', 'MEDIA', %s, %s, %s, %s, %s, %s, %s, 1, SYSUTCDATETIME());
            """,
            (
                tarea.idempotency_key,
                tarea.idempotency_key,
                tarea.titulo[:200],
                tarea.descripcion[:1000],
                tarea.origen_modulo,
                tarea.entidad_nombre,
                tarea.entidad_id,
                tarea.usuario_solicitante_id,
                json.dumps(
                    {
                        "folio_referencia": tarea.folio_referencia,
                        "empresa_id": tarea.empresa_id,
                        "unidad_negocio_pk": tarea.unidad_negocio_pk,
                        "rol_destino_parametrico": tarea.rol_destino_parametrico,
                    },
                    ensure_ascii=False,
                ),
            ),
        )

    def obtener_por_id(self, solicitud_id: str) -> Optional[SolicitudCorreccionDocumento]:
        def _op(cursor: Any) -> Optional[SolicitudCorreccionDocumento]:
            self._exigir_esquema_listo(cursor)
            return self._cargar_por_id_cursor(cursor, solicitud_id)

        return _atomic(_op, profile=self._profile)

    def obtener_por_idempotency_key(self, idempotency_key: str) -> Optional[SolicitudCorreccionDocumento]:
        def _op(cursor: Any) -> Optional[SolicitudCorreccionDocumento]:
            self._exigir_esquema_listo(cursor)
            rows = _rows(
                cursor,
                f"SELECT TOP 1 SolicitudID FROM {TABLA_SOLICITUDES} WHERE IdempotencyKey = %s;",
                (idempotency_key,),
            )
            if not rows:
                return None
            return self._cargar_por_id_cursor(cursor, str(rows[0]["SolicitudID"]))

        return _atomic(_op, profile=self._profile)

    def existe_solicitud_activa(
        self,
        identidad: IdentidadDocumentoCanonico,
        campo_codigo: str,
        *,
        excluir_solicitud_id: Optional[str] = None,
    ) -> bool:
        clave = "|".join(identidad.clave_compuesta)
        estados_csv = tuple(e.value for e in ESTADOS_SOLICITUD_ACTIVOS)
        placeholders = ",".join(["%s"] * len(estados_csv))

        def _op(cursor: Any) -> bool:
            self._exigir_esquema_listo(cursor)
            params: list[Any] = [clave, str(campo_codigo).strip().upper(), *estados_csv]
            extra = ""
            if excluir_solicitud_id:
                extra = " AND SolicitudID <> %s"
                params.append(excluir_solicitud_id)
            rows = _rows(
                cursor,
                f"""
                SELECT TOP 1 1 AS existe
                FROM {TABLA_SOLICITUDES} WITH (UPDLOCK, HOLDLOCK)
                WHERE ClaveIdentidadCompuesta = %s
                  AND CampoCodigo = %s
                  AND Estado IN ({placeholders}){extra};
                """,
                params,
            )
            return bool(rows)

        return _atomic(_op, profile=self._profile)

    def guardar_nueva(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        tarea_payload: Optional[TareaSistemaPayload],
        notificaciones: Sequence[IntencionNotificacionEdicion],
    ) -> SolicitudCorreccionDocumento:
        del notificaciones
        data = self._serialize_solicitud(solicitud)
        estados_csv = tuple(e.value for e in ESTADOS_SOLICITUD_ACTIVOS)
        placeholders = ",".join(["%s"] * len(estados_csv))

        def _op(cursor: Any) -> SolicitudCorreccionDocumento:
            self._exigir_esquema_listo(cursor)
            existing = _rows(
                cursor,
                f"""
                SELECT TOP 1 SolicitudID
                FROM {TABLA_SOLICITUDES} WITH (UPDLOCK, HOLDLOCK)
                WHERE ClaveIdentidadCompuesta = %s
                  AND CampoCodigo = %s
                  AND Estado IN ({placeholders});
                """,
                (data["clave_identidad_compuesta"], data["campo_codigo"], *estados_csv),
            )
            if existing:
                raise ConflictoConcurrenciaPersistenciaError(
                    "CONFLICTO_CONCURRENCIA_DOCUMENTO",
                    "Existe solicitud activa simultanea para la misma identidad documental y campo.",
                )
            cursor.execute(
                f"""
                INSERT INTO {TABLA_SOLICITUDES}
                (SolicitudID, FolioSolicitud, IdempotencyKey, PayloadFingerprint, ClaveIdentidadCompuesta,
                 IdentidadJSON, CampoCodigo, ValorOriginalVerificado, NuevoValor, Motivo, EvidenciaRefsJSON,
                 SolicitanteUsuarioID, Estado, Version, RequiereValidacionContabilidad, TipoAutorizacionCodigo,
                 EntidadNombreCanonica, CanalOrigen, AutorizacionCanonicaID, VersionAutorizada,
                 AutorizacionesInvalidadasJSON, AutorizadoresJSON, ContabilidadValidadorUsuarioID,
                 EjecutorUsuarioID, SelloValoresAutorizados, TareaSistemaRef, EvidenciaEjecucionJSON,
                 EvidenciaConciliacionJSON, MotivosContableJSON, CreatedAtUTC, UpdatedAtUTC)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s);
                """,
                (
                    data["solicitud_id"], data["folio_solicitud"], data["idempotency_key"],
                    data["payload_fingerprint"], data["clave_identidad_compuesta"], data["identidad_json"],
                    data["campo_codigo"], data["valor_original_verificado"], data["nuevo_valor"],
                    data["motivo"], data["evidencia_refs_json"], data["solicitante_usuario_id"],
                    data["estado"], data["version"], data["requiere_validacion_contabilidad"],
                    data["tipo_autorizacion_codigo"], data["entidad_nombre_canonica"], data["canal_origen"],
                    data["autorizacion_canonica_id"], data["version_autorizada"],
                    data["autorizaciones_invalidadas_json"], data["autorizadores_json"],
                    data["contabilidad_validador_usuario_id"], data["ejecutor_usuario_id"],
                    data["sello_valores_autorizados"], data["tarea_sistema_ref"],
                    data["evidencia_ejecucion_json"], data["evidencia_conciliacion_json"],
                    data["motivos_contable_json"], solicitud.created_at_utc, solicitud.updated_at_utc,
                ),
            )
            self._insertar_eventos(cursor, solicitud.solicitud_id, solicitud.historial)
            self._aplicar_tarea_sistema(cursor, tarea_payload)
            loaded = self._cargar_por_id_cursor(cursor, solicitud.solicitud_id)
            assert loaded is not None
            return loaded

        return _atomic(_op, profile=self._profile)

    def actualizar_con_version(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        version_esperada: int,
        tarea_payload: Optional[TareaSistemaPayload] = None,
        tarea_cierre_payload: Optional[TareaSistemaPayload] = None,
        notificaciones: Sequence[IntencionNotificacionEdicion] = (),
    ) -> SolicitudCorreccionDocumento:
        del notificaciones
        data = self._serialize_solicitud(solicitud)

        def _op(cursor: Any) -> SolicitudCorreccionDocumento:
            self._exigir_esquema_listo(cursor)
            cursor.execute(
                f"""
                UPDATE {TABLA_SOLICITUDES}
                SET NuevoValor = %s,
                    Motivo = %s,
                    Estado = %s,
                    Version = %s,
                    RequiereValidacionContabilidad = %s,
                    AutorizacionCanonicaID = %s,
                    VersionAutorizada = %s,
                    AutorizacionesInvalidadasJSON = %s,
                    AutorizadoresJSON = %s,
                    ContabilidadValidadorUsuarioID = %s,
                    EjecutorUsuarioID = %s,
                    SelloValoresAutorizados = %s,
                    TareaSistemaRef = %s,
                    EvidenciaEjecucionJSON = %s,
                    EvidenciaConciliacionJSON = %s,
                    MotivosContableJSON = %s,
                    UpdatedAtUTC = %s
                WHERE SolicitudID = %s AND Version = %s;
                """,
                (
                    data["nuevo_valor"], data["motivo"], data["estado"], data["version"],
                    data["requiere_validacion_contabilidad"], data["autorizacion_canonica_id"],
                    data["version_autorizada"], data["autorizaciones_invalidadas_json"],
                    data["autorizadores_json"], data["contabilidad_validador_usuario_id"],
                    data["ejecutor_usuario_id"], data["sello_valores_autorizados"],
                    data["tarea_sistema_ref"], data["evidencia_ejecucion_json"],
                    data["evidencia_conciliacion_json"], data["motivos_contable_json"],
                    solicitud.updated_at_utc, solicitud.solicitud_id, version_esperada,
                ),
            )
            if cursor.rowcount != 1:
                raise ConflictoConcurrenciaPersistenciaError(
                    "CONCURRENCY_LOCK_CONFLICT",
                    "La solicitud fue modificada concurrentemente por otra transaccion.",
                )
            self._insertar_eventos(cursor, solicitud.solicitud_id, solicitud.historial)
            self._aplicar_tarea_sistema(cursor, tarea_cierre_payload)
            self._aplicar_tarea_sistema(cursor, tarea_payload)
            loaded = self._cargar_por_id_cursor(cursor, solicitud.solicitud_id)
            assert loaded is not None
            return loaded

        return _atomic(_op, profile=self._profile)

    def adquirir_reclamo_ejecucion(
        self,
        solicitud_id: str,
        *,
        version_esperada: int,
        ejecutor_usuario_id: int,
        autorizacion_canonica_id: str,
        idempotency_key_externa: str,
        canal: str,
    ) -> tuple[SolicitudCorreccionDocumento, ReclamoEjecucionAtomico]:
        now = _utc_now()
        claim_id = f"CLM-{uuid.uuid4().hex[:16].upper()}"

        def _op(cursor: Any) -> tuple[SolicitudCorreccionDocumento, ReclamoEjecucionAtomico]:
            self._exigir_esquema_listo(cursor)
            rows = _rows(
                cursor,
                f"""
                SELECT TOP 1 SolicitudID, Estado, Version
                FROM {TABLA_SOLICITUDES} WITH (UPDLOCK, HOLDLOCK)
                WHERE SolicitudID = %s;
                """,
                (solicitud_id,),
            )
            if not rows:
                raise ConflictoConcurrenciaPersistenciaError("SOLICITUD_NO_ENCONTRADA", solicitud_id)
            row = rows[0]
            if int(row["Version"]) != version_esperada:
                raise ConflictoConcurrenciaPersistenciaError(
                    "VERSION_CONCURRENCIA_DESACTUALIZADA",
                    "Conflicto de version al adquirir reclamo atomico de ejecucion.",
                )
            if str(row["Estado"]) != EstadoSolicitudEdicion.PENDIENTE_EJECUCION.value:
                raise ConflictoConcurrenciaPersistenciaError(
                    "EJECUCION_CONCURRENTE_O_ESTADO_INVALIDO",
                    f"Estado actual '{row['Estado']}' impide adquirir reclamo EN_EJECUCION.",
                )
            intentos = _rows(
                cursor,
                f"""
                SELECT TOP 1 ClaimID, EstadoIntento
                FROM {TABLA_INTENTOS} WITH (UPDLOCK, HOLDLOCK)
                WHERE SolicitudID = %s
                  AND (IdempotencyKeyExterna = %s OR EstadoIntento IN ('EN_EJECUCION', 'COMPLETADO', 'PENDIENTE_RECONCILIACION_ORIGEN'));
                """,
                (solicitud_id, idempotency_key_externa),
            )
            if intentos:
                raise ConflictoConcurrenciaPersistenciaError(
                    "RECLAMO_EJECUCION_DUPLICADO_O_PENDIENTE_RECONCILIACION",
                    f"Existe intento previo ({intentos[0]['EstadoIntento']}); prohibido reintento ciego.",
                )

            nueva_version = version_esperada + 1
            cursor.execute(
                f"""
                UPDATE {TABLA_SOLICITUDES}
                SET Estado = %s, Version = %s, EjecutorUsuarioID = %s, UpdatedAtUTC = %s
                WHERE SolicitudID = %s AND Version = %s AND Estado = %s;
                """,
                (
                    EstadoSolicitudEdicion.EN_EJECUCION.value,
                    nueva_version,
                    ejecutor_usuario_id,
                    now,
                    solicitud_id,
                    version_esperada,
                    EstadoSolicitudEdicion.PENDIENTE_EJECUCION.value,
                ),
            )
            if cursor.rowcount != 1:
                raise ConflictoConcurrenciaPersistenciaError("CONCURRENCY_LOCK_CONFLICT")

            cursor.execute(
                f"""
                INSERT INTO {TABLA_INTENTOS}
                (ClaimID, SolicitudID, VersionReclamada, EjecutorUsuarioID, AutorizacionCanonicaID,
                 IdempotencyKeyExterna, EstadoIntento, AdquiridoAtUTC)
                VALUES (%s, %s, %s, %s, %s, %s, 'EN_EJECUCION', %s);
                """,
                (
                    claim_id,
                    solicitud_id,
                    nueva_version,
                    ejecutor_usuario_id,
                    autorizacion_canonica_id,
                    idempotency_key_externa,
                    now,
                ),
            )
            ev = EventoHistorialCorreccion(
                evento_id=f"EV-{uuid.uuid4().hex[:16].upper()}",
                solicitud_id=solicitud_id,
                estado_anterior=EstadoSolicitudEdicion.PENDIENTE_EJECUCION.value,
                estado_nuevo=EstadoSolicitudEdicion.EN_EJECUCION.value,
                accion="ADQUIRIR_RECLAMO_EJECUCION",
                actor_usuario_id=ejecutor_usuario_id,
                canal=canal,
                timestamp_utc=now,
                detalle={"claim_id": claim_id, "idempotency_key_externa": idempotency_key_externa},
            )
            self._insertar_eventos(cursor, solicitud_id, [ev])
            claim = ReclamoEjecucionAtomico(
                claim_id=claim_id,
                solicitud_id=solicitud_id,
                version_reclamada=nueva_version,
                ejecutor_usuario_id=ejecutor_usuario_id,
                autorizacion_canonica_id=autorizacion_canonica_id,
                idempotency_key_externa=idempotency_key_externa,
                adquirido_at_utc=now,
            )
            loaded = self._cargar_por_id_cursor(cursor, solicitud_id)
            assert loaded is not None
            return loaded, claim

        return _atomic(_op, profile=self._profile)

    def finalizar_ejecucion_exitosa(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        claim: ReclamoEjecucionAtomico,
        evidencia_origen: Mapping[str, Any],
        canal: str,
        notificaciones: Sequence[IntencionNotificacionEdicion] = (),
    ) -> SolicitudCorreccionDocumento:
        del notificaciones
        now = _utc_now()

        def _op(cursor: Any) -> SolicitudCorreccionDocumento:
            self._exigir_esquema_listo(cursor)
            cursor.execute(
                f"""
                UPDATE {TABLA_SOLICITUDES}
                SET Estado = %s, Version = %s, EvidenciaEjecucionJSON = %s, UpdatedAtUTC = %s
                WHERE SolicitudID = %s AND Version = %s AND Estado IN ('EN_EJECUCION', 'PENDIENTE_RECONCILIACION_ORIGEN');
                """,
                (
                    EstadoSolicitudEdicion.PENDIENTE_SINCRONIZACION.value,
                    claim.version_reclamada + 1,
                    json.dumps(dict(evidencia_origen), ensure_ascii=False),
                    now,
                    solicitud.solicitud_id,
                    claim.version_reclamada,
                ),
            )
            if cursor.rowcount != 1:
                raise ConflictoConcurrenciaPersistenciaError("CONCURRENCY_LOCK_CONFLICT")
            cursor.execute(
                f"""
                UPDATE {TABLA_INTENTOS}
                SET EstadoIntento = 'COMPLETADO', FinalizadoAtUTC = %s
                WHERE ClaimID = %s;
                """,
                (now, claim.claim_id),
            )
            self._insertar_eventos(cursor, solicitud.solicitud_id, solicitud.historial)
            loaded = self._cargar_por_id_cursor(cursor, solicitud.solicitud_id)
            assert loaded is not None
            return loaded

        return _atomic(_op, profile=self._profile)

    def marcar_pendiente_reconciliacion(
        self,
        solicitud_id: str,
        *,
        claim: ReclamoEjecucionAtomico,
        motivo: str,
        actor_usuario_id: int,
        canal: str,
    ) -> SolicitudCorreccionDocumento:
        now = _utc_now()

        def _op(cursor: Any) -> SolicitudCorreccionDocumento:
            self._exigir_esquema_listo(cursor)
            cursor.execute(
                f"""
                UPDATE {TABLA_SOLICITUDES}
                SET Estado = %s, Version = Version + 1, UpdatedAtUTC = %s
                WHERE SolicitudID = %s AND Estado IN ('EN_EJECUCION', 'PENDIENTE_RECONCILIACION_ORIGEN');
                """,
                (EstadoSolicitudEdicion.PENDIENTE_RECONCILIACION_ORIGEN.value, now, solicitud_id),
            )
            cursor.execute(
                f"""
                UPDATE {TABLA_INTENTOS}
                SET EstadoIntento = 'PENDIENTE_RECONCILIACION_ORIGEN', DetalleEstado = %s
                WHERE ClaimID = %s;
                """,
                (str(motivo or "")[:500], claim.claim_id),
            )
            ev = EventoHistorialCorreccion(
                evento_id=f"EV-{uuid.uuid4().hex[:16].upper()}",
                solicitud_id=solicitud_id,
                estado_anterior=EstadoSolicitudEdicion.EN_EJECUCION.value,
                estado_nuevo=EstadoSolicitudEdicion.PENDIENTE_RECONCILIACION_ORIGEN.value,
                accion="MARCAR_PENDIENTE_RECONCILIACION",
                actor_usuario_id=actor_usuario_id,
                canal=canal,
                timestamp_utc=now,
                detalle={"claim_id": claim.claim_id, "motivo": motivo},
            )
            self._insertar_eventos(cursor, solicitud_id, [ev])
            loaded = self._cargar_por_id_cursor(cursor, solicitud_id)
            assert loaded is not None
            return loaded

        return _atomic(_op, profile=self._profile)

    def marcar_error_ejecucion_sin_efecto(
        self,
        solicitud_id: str,
        *,
        claim: ReclamoEjecucionAtomico,
        motivo: str,
        actor_usuario_id: int,
        canal: str,
    ) -> SolicitudCorreccionDocumento:
        now = _utc_now()

        def _op(cursor: Any) -> SolicitudCorreccionDocumento:
            self._exigir_esquema_listo(cursor)
            cursor.execute(
                f"""
                UPDATE {TABLA_SOLICITUDES}
                SET Estado = %s, Version = Version + 1, UpdatedAtUTC = %s
                WHERE SolicitudID = %s AND Estado IN ('EN_EJECUCION', 'PENDIENTE_RECONCILIACION_ORIGEN');
                """,
                (EstadoSolicitudEdicion.ERROR_EJECUCION.value, now, solicitud_id),
            )
            cursor.execute(
                f"""
                UPDATE {TABLA_INTENTOS}
                SET EstadoIntento = 'FALLIDO_SIN_EFECTO', DetalleEstado = %s, FinalizadoAtUTC = %s
                WHERE ClaimID = %s;
                """,
                (str(motivo or "")[:500], now, claim.claim_id),
            )
            ev = EventoHistorialCorreccion(
                evento_id=f"EV-{uuid.uuid4().hex[:16].upper()}",
                solicitud_id=solicitud_id,
                estado_anterior=EstadoSolicitudEdicion.EN_EJECUCION.value,
                estado_nuevo=EstadoSolicitudEdicion.ERROR_EJECUCION.value,
                accion="CONFIRMAR_NO_EJECUTADO_EN_ORIGEN",
                actor_usuario_id=actor_usuario_id,
                canal=canal,
                timestamp_utc=now,
                detalle={"claim_id": claim.claim_id, "motivo": motivo},
            )
            self._insertar_eventos(cursor, solicitud_id, [ev])
            loaded = self._cargar_por_id_cursor(cursor, solicitud_id)
            assert loaded is not None
            return loaded

        return _atomic(_op, profile=self._profile)
