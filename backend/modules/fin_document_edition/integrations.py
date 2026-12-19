"""Adaptadores G3B-R2 hacia motores canonicos existentes (sin duplicacion).

Reutiliza:
- Motor de autorizaciones SQL: dbo.Usuario_Autorizaciones, dbo.Usuario_AutorizacionesDetalle,
  dbo.Usuario_TiposAutorizacion, dbo.Usuario_MatrizAutorizacion,
  dbo.sp_Usuario_CrearAutorizacion y dbo.sp_Usuario_ResolverAutorizacion.
- Tareas: dbo.Sistema_Tareas (con alta y cierre/revocacion de tareas obsoletas).
- Notificaciones: core.communications (ChannelType, SendMode, deduplicacion y
  destinatarios resueltos exclusivamente en servidor).
- Adaptadores por sistema origen: RegistroAdaptadoresOrigen desacoplado del motor
  universal, fail-closed para cualquier sistema sin adaptador certificado BD SDK.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Protocol, Sequence
from urllib.parse import urlsplit

from core.communications import ChannelType, SendMode
from core.sql_first.db import execute_sql, fetch_all_dict

from .contracts import (
    EvidenciaReconciliacionOrigen,
    ResultadoConsultaOrigen,
    SistemaOrigenDocumento,
    SnapshotAutorizacionSQL,
    SolicitudCorreccionDocumento,
)
from .policy import ErrorPoliticaEdicion


class AdaptadorOrigenNoCertificadoError(RuntimeError):
    """Frontera fail-closed mientras BD SDK no entregue adaptador certificado."""


@dataclass(frozen=True)
class SolicitudAutorizacionCanonicaPayload:
    """Parametros exactos para dbo.sp_Usuario_CrearAutorizacion (con @UnidadNegocioID)."""

    tipo_autorizacion_codigo: str
    entidad_nombre: str
    entidad_id: str
    folio_referencia: str
    unidad_negocio_pk: str
    empresa_id: str
    usuario_solicitante_id: int
    descripcion: str
    campo: str
    valor_original: str
    nuevo_valor: str
    version_solicitud: int
    monto_referencia: float = 0.0
    requiere_unidad_negocio: bool = True


@dataclass(frozen=True)
class EstadoAutorizacionProyectado:
    autorizacion_id: str
    estatus_canonico: str
    entidad_nombre: str
    entidad_id: str
    aprobada: bool
    rechazada: bool


@dataclass(frozen=True)
class TareaSistemaPayload:
    """Contrato exacto para dbo.Sistema_Tareas (sin crear motor paralelo)."""

    origen_modulo: str
    entidad_nombre: str
    entidad_id: str
    folio_referencia: str
    titulo: str
    descripcion: str
    empresa_id: str
    unidad_negocio_pk: str
    usuario_solicitante_id: int
    rol_destino_parametrico: str
    idempotency_key: str
    accion_tarea: str = "CREAR"
    tarea_objetivo_ref: Optional[str] = None
    motivo_cierre: Optional[str] = None


@dataclass(frozen=True)
class DestinatarioNotificacion:
    usuario_id: int
    rol_destinatario: str
    canal: ChannelType


@dataclass(frozen=True)
class IntencionNotificacionEdicion:
    """Intencion de notificacion compatible con core.communications (sin envio directo)."""

    modulo: str
    evento: str
    canal: str
    modo_envio: str
    solicitud_id: str
    folio_solicitud: str
    destinatario_usuario_id: int
    rol_destinatario: str
    url_segura_edarsahub: Optional[str]
    deduplication_key: str
    resumen_seguro: str


_ESTADOS_AUTORIZACION_CANONICOS = {
    "PENDIENTE": (False, False),
    "EN_PROCESO": (False, False),
    "AUTORIZADA": (True, False),
    "RECHAZADA": (False, True),
    "REVOCADA": (False, True),
    "CANCELADA": (False, True),
}

_EVENTOS_NOTIFICACION_PERMITIDOS = frozenset({
    "SOLICITUD_REGISTRADA",
    "AUTORIZADA",
    "RECHAZADA",
    "AUTORIZACION_INVALIDADA",
    "INFO_ADICIONAL_REQUERIDA",
    "EJECUTADA",
    "ERROR_EJECUCION",
    "PENDIENTE_RECONCILIACION_ORIGEN",
    "CANCELADA",
    "CONCILIADA",
})


def construir_payload_autorizacion_canonica(
    solicitud: SolicitudCorreccionDocumento,
) -> SolicitudAutorizacionCanonicaPayload:
    """Genera los parametros exactos para dbo.sp_Usuario_CrearAutorizacion."""
    ident = solicitud.identidad_documento
    meta = json.dumps(
        {
            "empresa_id": ident.empresa_id,
            "unidad_negocio_pk": ident.unidad_negocio_pk,
            "sucursal_id": ident.sucursal_id,
            "servidor_origen_id": ident.servidor_origen_id,
            "almacen_id": ident.almacen_id,
            "sistema_origen": ident.sistema_origen,
            "tipo_documento": ident.tipo_documento,
            "documento_id": ident.documento_id,
            "campo": solicitud.campo_codigo,
            "valor_original": solicitud.valor_original_verificado,
            "nuevo_valor": solicitud.nuevo_valor,
            "version_solicitud": solicitud.version,
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return SolicitudAutorizacionCanonicaPayload(
        tipo_autorizacion_codigo=solicitud.tipo_autorizacion_codigo,
        entidad_nombre=solicitud.entidad_nombre_canonica,
        entidad_id=solicitud.entidad_id_canonica,
        folio_referencia=solicitud.folio_solicitud,
        unidad_negocio_pk=ident.unidad_negocio_pk,
        empresa_id=ident.empresa_id,
        usuario_solicitante_id=solicitud.solicitante_usuario_id,
        descripcion=(
            f"Correccion {solicitud.campo_codigo} en {ident.tipo_documento}/{ident.sistema_origen} "
            f"{ident.folio_actual}: '{solicitud.valor_original_verificado}' -> '{solicitud.nuevo_valor}' | {meta}"
        ),
        campo=solicitud.campo_codigo,
        valor_original=solicitud.valor_original_verificado,
        nuevo_valor=solicitud.nuevo_valor,
        version_solicitud=solicitud.version,
    )


def proyectar_autorizacion_edicion(
    fila: Optional[Mapping[str, Any]],
    *,
    entidad_id_esperada: str,
    entidad_nombre_esperada: str = "Compras_Recepciones",
) -> EstadoAutorizacionProyectado:
    """Proyecta fila de dbo.Usuario_Autorizaciones de forma fail-closed."""
    if not isinstance(fila, Mapping):
        raise ErrorPoliticaEdicion("AUTORIZACION_SQL_NO_DISPONIBLE")
    raw_id = fila.get("AutorizacionID")
    if isinstance(raw_id, bool):
        raise ErrorPoliticaEdicion("AUTORIZACION_ID_INVALIDA")
    try:
        aid = int(raw_id)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ErrorPoliticaEdicion("AUTORIZACION_ID_INVALIDA") from exc
    if aid <= 0 or str(raw_id).strip() != str(aid):
        raise ErrorPoliticaEdicion("AUTORIZACION_ID_INVALIDA")
    if fila.get("EntidadNombre") != entidad_nombre_esperada or fila.get("EntidadID") != entidad_id_esperada:
        raise ErrorPoliticaEdicion("AUTORIZACION_ENTIDAD_NO_COINCIDE")
    if fila.get("Activo") not in (True, 1):
        raise ErrorPoliticaEdicion("AUTORIZACION_NO_ACTIVA")
    raw_est = str(fila.get("EstatusAutorizacion") or "").strip().upper()
    if raw_est not in _ESTADOS_AUTORIZACION_CANONICOS:
        raise ErrorPoliticaEdicion("AUTORIZACION_ESTADO_NO_RECONOCIDO", raw_est)
    aprobada, rechazada = _ESTADOS_AUTORIZACION_CANONICOS[raw_est]
    return EstadoAutorizacionProyectado(
        autorizacion_id=str(aid),
        estatus_canonico=raw_est,
        entidad_nombre=entidad_nombre_esperada,
        entidad_id=entidad_id_esperada,
        aprobada=aprobada,
        rechazada=rechazada,
    )


def construir_payload_tarea_sistema(
    solicitud: SolicitudCorreccionDocumento,
    *,
    rol_destino_parametrico: str,
    etapa: str,
) -> TareaSistemaPayload:
    """Genera contrato para dbo.Sistema_Tareas (sin crear motor paralelo de tareas)."""
    rol_clean = str(rol_destino_parametrico or "").strip().upper()
    if not rol_clean:
        raise ErrorPoliticaEdicion("ROL_DESTINO_PARAMETRICO_REQUERIDO")
    ident = solicitud.identidad_documento
    dedup = hashlib.sha256(
        f"{solicitud.solicitud_id}:{etapa}:{rol_clean}:{solicitud.version}".encode("utf-8")
    ).hexdigest()[:32]
    return TareaSistemaPayload(
        origen_modulo="FIN_DOCUMENT_EDITION",
        entidad_nombre=solicitud.entidad_nombre_canonica,
        entidad_id=solicitud.entidad_id_canonica,
        folio_referencia=solicitud.folio_solicitud,
        titulo=f"[{etapa}] Correccion {solicitud.campo_codigo} - {ident.folio_actual}",
        descripcion=(
            f"Documento {ident.documento_id} ({ident.sistema_origen}/{ident.tipo_documento}). "
            f"Motivo: {solicitud.motivo}"
        ),
        empresa_id=ident.empresa_id,
        unidad_negocio_pk=ident.unidad_negocio_pk,
        usuario_solicitante_id=solicitud.solicitante_usuario_id,
        rol_destino_parametrico=rol_clean,
        idempotency_key=f"TAREA-FIN-DOC-{dedup}",
        accion_tarea="CREAR",
    )


def construir_payload_cierre_tarea_obsoleta(
    solicitud: SolicitudCorreccionDocumento,
    *,
    tarea_ref_obsoleta: str,
    motivo_cierre: str,
) -> TareaSistemaPayload:
    """Genera cierre/revocacion de tarea obsoleta en dbo.Sistema_Tareas (Hallazgo G)."""
    ref_clean = str(tarea_ref_obsoleta or "").strip()
    if not ref_clean:
        raise ErrorPoliticaEdicion("TAREA_OBSOLETA_REF_REQUERIDA")
    ident = solicitud.identidad_documento
    dedup = hashlib.sha256(
        f"CLOSE:{solicitud.solicitud_id}:{ref_clean}:{solicitud.version}".encode("utf-8")
    ).hexdigest()[:32]
    return TareaSistemaPayload(
        origen_modulo="FIN_DOCUMENT_EDITION",
        entidad_nombre=solicitud.entidad_nombre_canonica,
        entidad_id=solicitud.entidad_id_canonica,
        folio_referencia=solicitud.folio_solicitud,
        titulo=f"[REVOCAR_TAREA] {solicitud.folio_solicitud}",
        descripcion=f"Cierre automatico por invalidacion de autorizacion previa: {motivo_cierre}",
        empresa_id=ident.empresa_id,
        unidad_negocio_pk=ident.unidad_negocio_pk,
        usuario_solicitante_id=solicitud.solicitante_usuario_id,
        rol_destino_parametrico="SISTEMA",
        idempotency_key=f"TAREA-CLOSE-{dedup}",
        accion_tarea="REVOCAR",
        tarea_objetivo_ref=ref_clean,
        motivo_cierre=str(motivo_cierre or "").strip()[:500],
    )


class DestinatariosNotificacionResolverProtocol(Protocol):
    """Resuelve destinatarios de notificacion exclusivamente desde configuracion de servidor."""

    def resolver_destinatarios(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        evento: str,
    ) -> Sequence[DestinatarioNotificacion]:
        ...


def construir_intencion_notificacion(
    solicitud: SolicitudCorreccionDocumento,
    *,
    evento: str,
    canal: ChannelType,
    destinatario_usuario_id: int,
    rol_destinatario: str,
    origen_https_permitido: Optional[str] = None,
    url_expediente: Optional[str] = None,
    modo_envio: SendMode = SendMode.REAL,
) -> IntencionNotificacionEdicion:
    """Construye evento deduplicado para core.communications sin enviar directamente."""
    ev_norm = str(evento or "").strip().upper()
    if ev_norm not in _EVENTOS_NOTIFICACION_PERMITIDOS:
        raise ErrorPoliticaEdicion("EVENTO_NOTIFICACION_NO_PERMITIDO", ev_norm)
    if destinatario_usuario_id <= 0 or not str(rol_destinatario or "").strip():
        raise ErrorPoliticaEdicion("DESTINATARIO_NOTIFICACION_INVALIDO")

    safe_url: Optional[str] = None
    if url_expediente is not None:
        if not origen_https_permitido:
            raise ErrorPoliticaEdicion("ORIGEN_HTTPS_REQUERIDO")
        expected = urlsplit(origen_https_permitido)
        target = urlsplit(url_expediente)
        if (
            expected.scheme != "https"
            or not expected.netloc
            or target.scheme != "https"
            or target.netloc != expected.netloc
            or target.query
            or target.fragment
            or not target.path.startswith("/compras/edicion-documentos/")
        ):
            raise ErrorPoliticaEdicion("URL_EXPEDIENTE_NO_AUTORIZADA")
        safe_url = url_expediente

    dedup_raw = f"{solicitud.solicitud_id}:{ev_norm}:{solicitud.version}:{canal.value}:{destinatario_usuario_id}"
    dedup_key = hashlib.sha256(dedup_raw.encode("utf-8")).hexdigest()
    return IntencionNotificacionEdicion(
        modulo="FIN_DOCUMENT_EDITION",
        evento=ev_norm,
        canal=canal.value,
        modo_envio=modo_envio.value,
        solicitud_id=solicitud.solicitud_id,
        folio_solicitud=solicitud.folio_solicitud,
        destinatario_usuario_id=destinatario_usuario_id,
        rol_destinatario=str(rol_destinatario).strip().upper(),
        url_segura_edarsahub=safe_url,
        deduplication_key=dedup_key,
        resumen_seguro=(
            f"Solicitud {solicitud.folio_solicitud} ({solicitud.estado.value}) "
            f"- {solicitud.campo_codigo} en documento {solicitud.identidad_documento.folio_actual}."
        ),
    )


class MotorAutorizacionesSQLProtocol(Protocol):
    """Puente hacia dbo.Usuario_Autorizaciones / Detalle / Matriz y SPs existentes."""

    def crear_autorizacion(
        self,
        payload: SolicitudAutorizacionCanonicaPayload,
    ) -> SnapshotAutorizacionSQL:
        ...

    def obtener_autorizacion_vigente(
        self,
        solicitud: SolicitudCorreccionDocumento,
    ) -> Optional[SnapshotAutorizacionSQL]:
        ...

    def resolver_autorizacion(
        self,
        *,
        solicitud: SolicitudCorreccionDocumento,
        autorizacion_id: int,
        usuario_autorizador_id: int,
        aprobar: bool,
        comentario: str,
    ) -> SnapshotAutorizacionSQL:
        ...

    def invalidar_autorizacion(
        self,
        *,
        autorizacion_id: int,
        motivo: str,
        actor_usuario_id: int,
    ) -> None:
        ...


class MotorAutorizacionesSQLCanonico:
    """Implementacion canonica sobre dbo.Usuario_Autorizaciones y SPs existentes.

    Reutiliza exactamente el mismo patron que Finanzas CxP (sp_Usuario_CrearAutorizacion
    con @UnidadNegocioID y sp_Usuario_ResolverAutorizacion), sin crear un segundo motor.
    """

    def _parse_metadata_from_justificacion(self, justificacion: str) -> dict[str, Any]:
        text = str(justificacion or "")
        sep = " | {"
        idx = text.rfind(sep)
        if idx < 0:
            return {}
        try:
            data = json.loads(text[idx + 3 :])
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _row_to_snapshot(
        self,
        row: Mapping[str, Any],
        detalles: Sequence[Mapping[str, Any]],
        *,
        fallback_empresa_id: str,
        fallback_unidad_pk: str,
        fallback_campo: str,
        fallback_orig: str,
        fallback_nuevo: str,
        fallback_version: int,
    ) -> SnapshotAutorizacionSQL:
        meta = self._parse_metadata_from_justificacion(str(row.get("Justificacion") or ""))
        autorizadores = tuple(
            int(d["UsuarioAutorizadorID"])
            for d in detalles
            if d.get("Activo") in (True, 1)
            and str(d.get("Resultado") or "").strip().upper() == "AUTORIZADA"
            and d.get("UsuarioAutorizadorID") is not None
        )
        estatus = str(row.get("EstatusAutorizacion") or "").strip().upper()
        activo = bool(row.get("Activo") in (True, 1))
        return SnapshotAutorizacionSQL(
            autorizacion_id=int(row["AutorizacionID"]),
            tipo_autorizacion_codigo=str(row.get("CodigoTipoAutorizacion") or "").strip().upper(),
            entidad_nombre=str(row.get("EntidadNombre") or "").strip(),
            entidad_id=str(row.get("EntidadID") or "").strip(),
            empresa_id=str(meta.get("empresa_id") or fallback_empresa_id),
            unidad_negocio_pk=str(meta.get("unidad_negocio_pk") or fallback_unidad_pk),
            campo=str(meta.get("campo") or fallback_campo).upper(),
            valor_original_autorizado=str(meta.get("valor_original") if "valor_original" in meta else fallback_orig),
            nuevo_valor_autorizado=str(meta.get("nuevo_valor") if "nuevo_valor" in meta else fallback_nuevo),
            version_solicitud_autorizada=int(meta.get("version_solicitud") or fallback_version),
            estatus_canonico=estatus,
            activo=activo,
            revocada=(not activo or estatus in {"REVOCADA", "CANCELADA", "RECHAZADA"}),
            usuario_solicitante_id=int(row.get("UsuarioSolicitanteID") or 0),
            autorizadores_ids=autorizadores,
            nivel_actual=int(row.get("NivelActual") or 0),
            nivel_final_requerido=int(row.get("NivelFinalRequerido") or 1),
            politica_aplicable=str(row.get("CodigoTipoAutorizacion") or "").strip().upper(),
            politica_activa=bool(row.get("TipoActivo") in (True, 1)),
        )

    def _fetch_active_row(
        self,
        *,
        tipo_codigo: str,
        entidad_nombre: str,
        entidad_id: str,
    ) -> Optional[tuple[Mapping[str, Any], list[Mapping[str, Any]]]]:
        rows = fetch_all_dict(
            """
            SELECT TOP 2
                A.AutorizacionID,
                A.FolioAutorizacion,
                A.EstatusAutorizacion,
                A.ModoAutorizacion,
                A.NivelActual,
                A.NivelFinalRequerido,
                A.UsuarioSolicitanteID,
                A.EntidadNombre,
                A.EntidadID,
                A.Justificacion,
                A.Activo,
                TA.CodigoTipoAutorizacion,
                TA.Activo AS TipoActivo
            FROM dbo.Usuario_Autorizaciones AS A
            INNER JOIN dbo.Usuario_TiposAutorizacion AS TA
                ON TA.TipoAutorizacionID = A.TipoAutorizacionID
            WHERE TA.CodigoTipoAutorizacion = %s
              AND A.EntidadNombre = %s
              AND A.EntidadID = %s
              AND A.Activo = 1
            ORDER BY A.AutorizacionID DESC;
            """,
            (tipo_codigo, entidad_nombre, entidad_id),
        )
        if not rows:
            return None
        if len(rows) != 1:
            raise ErrorPoliticaEdicion(
                "AUTORIZACION_DUPLICADA_EN_SQL",
                "Existe mas de una autorizacion activa para el mismo expediente.",
            )
        row = rows[0]
        detalles = fetch_all_dict(
            """
            SELECT
                D.UsuarioAutorizadorID,
                D.NivelAutorizacion,
                D.Resultado,
                D.Activo
            FROM dbo.Usuario_AutorizacionesDetalle AS D
            WHERE D.AutorizacionID = %s
              AND D.Activo = 1
            ORDER BY D.NivelAutorizacion ASC, D.AutorizacionDetalleID ASC;
            """,
            (int(row["AutorizacionID"]),),
        )
        return row, detalles

    def crear_autorizacion(
        self,
        payload: SolicitudAutorizacionCanonicaPayload,
    ) -> SnapshotAutorizacionSQL:
        folio_aut = f"FDE-{payload.folio_referencia[-14:]}-V{payload.version_solicitud}"[:30]
        execute_sql(
            """
            DECLARE @AutorizacionID BIGINT;
            DECLARE @UnidadNegocioID UNIQUEIDENTIFIER;
            SET @UnidadNegocioID = CONVERT(UNIQUEIDENTIFIER, %s);
            EXEC dbo.sp_Usuario_CrearAutorizacion
                @FolioAutorizacion = %s,
                @TipoAutorizacionCodigo = %s,
                @EntidadNombre = %s,
                @EntidadID = %s,
                @FolioReferencia = %s,
                @UsuarioSolicitanteID = %s,
                @Monto = %s,
                @MonedaID = NULL,
                @Justificacion = %s,
                @UnidadNegocioID = @UnidadNegocioID,
                @AutorizacionID = @AutorizacionID OUTPUT;
            """,
            (
                payload.unidad_negocio_pk,
                folio_aut,
                payload.tipo_autorizacion_codigo,
                payload.entidad_nombre,
                payload.entidad_id,
                payload.folio_referencia[:50],
                payload.usuario_solicitante_id,
                str(payload.monto_referencia),
                payload.descripcion[:2000],
            ),
        )
        found = self._fetch_active_row(
            tipo_codigo=payload.tipo_autorizacion_codigo,
            entidad_nombre=payload.entidad_nombre,
            entidad_id=payload.entidad_id,
        )
        if found is None:
            raise ErrorPoliticaEdicion("AUTORIZACION_SQL_NO_CREADA")
        row, detalles = found
        return self._row_to_snapshot(
            row,
            detalles,
            fallback_empresa_id=payload.empresa_id,
            fallback_unidad_pk=payload.unidad_negocio_pk,
            fallback_campo=payload.campo,
            fallback_orig=payload.valor_original,
            fallback_nuevo=payload.nuevo_valor,
            fallback_version=payload.version_solicitud,
        )

    def obtener_autorizacion_vigente(
        self,
        solicitud: SolicitudCorreccionDocumento,
    ) -> Optional[SnapshotAutorizacionSQL]:
        found = self._fetch_active_row(
            tipo_codigo=solicitud.tipo_autorizacion_codigo,
            entidad_nombre=solicitud.entidad_nombre_canonica,
            entidad_id=solicitud.entidad_id_canonica,
        )
        if found is None:
            return None
        row, detalles = found
        return self._row_to_snapshot(
            row,
            detalles,
            fallback_empresa_id=solicitud.identidad_documento.empresa_id,
            fallback_unidad_pk=solicitud.identidad_documento.unidad_negocio_pk,
            fallback_campo=solicitud.campo_codigo,
            fallback_orig=solicitud.valor_original_verificado,
            fallback_nuevo=solicitud.nuevo_valor,
            fallback_version=solicitud.version_autorizada or solicitud.version,
        )

    def resolver_autorizacion(
        self,
        *,
        solicitud: SolicitudCorreccionDocumento,
        autorizacion_id: int,
        usuario_autorizador_id: int,
        aprobar: bool,
        comentario: str,
    ) -> SnapshotAutorizacionSQL:
        resultado = "AUTORIZADA" if aprobar else "RECHAZADA"
        execute_sql(
            """
            EXEC dbo.sp_Usuario_ResolverAutorizacion
                @AutorizacionID = %s,
                @UsuarioAutorizadorID = %s,
                @Resultado = %s,
                @Comentarios = %s;
            """,
            (
                int(autorizacion_id),
                int(usuario_autorizador_id),
                resultado,
                (comentario or "").strip()[:2000] or None,
            ),
        )
        snap = self.obtener_autorizacion_vigente(solicitud)
        if snap is None:
            raise ErrorPoliticaEdicion("AUTORIZACION_SQL_NO_RECUPERABLE")
        return snap

    def invalidar_autorizacion(
        self,
        *,
        autorizacion_id: int,
        motivo: str,
        actor_usuario_id: int,
    ) -> None:
        execute_sql(
            """
            UPDATE dbo.Usuario_Autorizaciones
            SET
                Activo = 0,
                EstatusAutorizacion = 'REVOCADA',
                ComentariosResolucionFinal = LEFT(CONCAT(ISNULL(ComentariosResolucionFinal, ''), ' | REVOCADA: ', %s, ' (UsuarioID=', %s, ')'), 2000)
            WHERE AutorizacionID = %s
              AND Activo = 1;
            """,
            (str(motivo or "MODIFICACION_POSTERIOR").strip(), int(actor_usuario_id), int(autorizacion_id)),
        )


class AdaptadorEscrituraOrigenProtocol(Protocol):
    """Frontera contractual universal para adaptadores certificados por sistema origen."""

    @property
    def sistema_origen(self) -> str:
        ...

    @property
    def certificado(self) -> bool:
        ...

    def consultar_estado_ejecucion(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        idempotency_key_externa: str,
    ) -> EvidenciaReconciliacionOrigen:
        """Verifica de forma idempotente si el efecto externo ya ocurrio en el sistema origen."""
        ...

    def ejecutar_y_verificar_correccion(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        idempotency_key_externa: str,
    ) -> Mapping[str, Any]:
        """Ejecuta y verifica la correccion exclusivamente en el sistema origen certificado."""
        ...


# Alias compatible con G3A-R1
AdaptadorEscrituraSoftRestaurantProtocol = AdaptadorEscrituraOrigenProtocol


class AdaptadorSoftRestaurantNoCertificado:
    """Adaptador por defecto fail-closed hasta que BD SDK entregue su contrato certificado."""

    @property
    def sistema_origen(self) -> str:
        return SistemaOrigenDocumento.SOFTRESTAURANT.value

    @property
    def certificado(self) -> bool:
        return False

    def consultar_estado_ejecucion(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        idempotency_key_externa: str,
    ) -> EvidenciaReconciliacionOrigen:
        del solicitud
        return EvidenciaReconciliacionOrigen(
            idempotency_key_externa=idempotency_key_externa,
            resultado=ResultadoConsultaOrigen.DESCONOCIDO,
            autoritativo=False,
            detalle={"motivo": "BD_SDK_ADAPTER_NOT_CERTIFIED"},
        )

    def ejecutar_y_verificar_correccion(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        idempotency_key_externa: str = "",
    ) -> Mapping[str, Any]:
        del solicitud, idempotency_key_externa
        raise AdaptadorOrigenNoCertificadoError(
            "BD_SDK_ADAPTER_NOT_CERTIFIED: no se permite escritura en SoftRestaurant "
            "hasta certificar el adaptador de INTEGRACIONES_EXTERNAS "
            "(HO-FINDOCUMENTEDI-INTEGRACIONESE-9A215B8B1D79CA0A)."
        )


class AdaptadorMProNoCertificado:
    """Adaptador fail-closed para MPro: no habilita escrituras operativas en V1.0."""

    @property
    def sistema_origen(self) -> str:
        return SistemaOrigenDocumento.MPRO.value

    @property
    def certificado(self) -> bool:
        return False

    def consultar_estado_ejecucion(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        idempotency_key_externa: str,
    ) -> EvidenciaReconciliacionOrigen:
        del solicitud
        return EvidenciaReconciliacionOrigen(
            idempotency_key_externa=idempotency_key_externa,
            resultado=ResultadoConsultaOrigen.DESCONOCIDO,
            autoritativo=False,
            detalle={"motivo": "MPRO_ADAPTER_NOT_AUTHORIZED_V1"},
        )

    def ejecutar_y_verificar_correccion(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        idempotency_key_externa: str = "",
    ) -> Mapping[str, Any]:
        del solicitud, idempotency_key_externa
        raise AdaptadorOrigenNoCertificadoError(
            "BD_SDK_ADAPTER_NOT_CERTIFIED: MPro no tiene adaptador de escritura certificado en V1.0."
        )


class RegistroAdaptadoresOrigen:
    """Registro desacoplado de adaptadores por sistema origen (fail-closed por defecto)."""

    def __init__(self, adaptadores: Sequence[AdaptadorEscrituraOrigenProtocol] = ()):
        self._por_sistema: dict[str, AdaptadorEscrituraOrigenProtocol] = {}
        for ad in adaptadores:
            self.registrar(ad)

    def registrar(self, adaptador: AdaptadorEscrituraOrigenProtocol) -> None:
        key = str(adaptador.sistema_origen or "").strip().upper()
        if not key:
            raise ValueError("ADAPTADOR_SISTEMA_ORIGEN_VACIO")
        self._por_sistema[key] = adaptador

    def obtener(self, sistema_origen: str) -> Optional[AdaptadorEscrituraOrigenProtocol]:
        return self._por_sistema.get(str(sistema_origen or "").strip().upper())

    def exigir_certificado(self, sistema_origen: str) -> AdaptadorEscrituraOrigenProtocol:
        sis = str(sistema_origen or "").strip().upper()
        adaptador = self._por_sistema.get(sis)
        if adaptador is None or not bool(adaptador.certificado):
            raise AdaptadorOrigenNoCertificadoError(
                f"BD_SDK_ADAPTER_NOT_CERTIFIED: no existe adaptador certificado para '{sis}'."
            )
        return adaptador


def construir_registro_adaptadores_v1() -> RegistroAdaptadoresOrigen:
    """Registro V1.0 por defecto: fail-closed sin adaptadores ficticios."""
    return RegistroAdaptadoresOrigen(
        adaptadores=(
            AdaptadorSoftRestaurantNoCertificado(),
            AdaptadorMProNoCertificado(),
        )
    )
