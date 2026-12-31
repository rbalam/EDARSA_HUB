"""Servicio de aplicacion G3A-G3B-R2 para FIN_DOCUMENT_EDITION.

Remediacion integral de hallazgos criticos A-I:
- A: Motor universal desacoplado via RegistroCapacidadesEdicion + RegistroAdaptadoresOrigen
     (V1.0 habilita solo SoftRestaurant ENTRADA_COMPRA 5 campos; MPro compatible sin escrituras).
- B: Autorizacion SQL efectiva completa via MotorAutorizacionesSQLProtocol
     (sello SHA-256 es complementario, nunca sustituye Usuario_Autorizaciones).
- C: Adquisicion atomica persistente (EN_EJECUCION) ANTES de invocar adaptador externo,
     idempotencia externa, deteccion de efecto previo, recuperacion ante caidas y
     prohibicion absoluta de reintentos ciegos.
- D: Identidad documental canonica completa, verificacion de relaciones de entidades,
     idempotencia ligada a usuario solicitante + contexto autorizado + payload completo.
- E: RBAC SQL canonico sin overrides de permisos/roles/destinatarios/alcances del cliente.
- F: Validacion contable determinada exclusivamente en servidor por politica canonica.
- G: Modificacion posterior exige ownership, invalida autorizacion SQL previa + sello,
     revoca tareas obsoletas y genera nueva autorizacion canonica conservando historial.
- H: Frontera de entorno basada en IdentidadEntornoDestino verificada (fail-closed).
- I: Persistencia y verificadores SQL canonicos por defecto (sin mocks productivos).
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Optional, Sequence

from .access import (
    POLITICA_PERMISOS_DEFECTO,
    PoliticaPermisosEdicion,
    verificar_permiso_y_alcance_edicion,
)
from .contracts import (
    EstadoSolicitudEdicion,
    EventoHistorialCorreccion,
    IdentidadEntornoDestino,
    ReclamoEjecucionAtomico,
    RegistroCapacidadesEdicion,
    ResultadoConsultaOrigen,
    SnapshotAutorizacionSQL,
    SolicitudCorreccionCreate,
    SolicitudCorreccionDocumento,
    construir_registro_capacidades_v1,
    validar_nuevo_valor_por_campo,
)
from .integrations import (
    AdaptadorEscrituraOrigenProtocol,
    AdaptadorOrigenNoCertificadoError,
    DestinatariosNotificacionResolverProtocol,
    IntencionNotificacionEdicion,
    MotorAutorizacionesSQLCanonico,
    MotorAutorizacionesSQLProtocol,
    RegistroAdaptadoresOrigen,
    SolicitudAutorizacionCanonicaPayload,
    TareaSistemaPayload,
    construir_intencion_notificacion,
    construir_payload_autorizacion_canonica,
    construir_payload_cierre_tarea_obsoleta,
    construir_payload_tarea_sistema,
    construir_registro_adaptadores_v1,
)
from .policy import (
    ErrorPoliticaEdicion,
    calcular_sello_valores_autorizados,
    evaluar_frontera_ejecucion_origen,
    evaluar_politica_validacion_contable,
    resolver_elegibilidad_documento,
    validar_autorizacion_sql_efectiva,
    validar_segregacion_funciones,
    validar_transicion_estado,
    verificar_integridad_valores_autorizados,
)
from .repository_sql import (
    ConflictoConcurrenciaPersistenciaError,
    LectorDocumentoComprasProtocol,
    LectorDocumentoComprasSQL,
    RepositorioSolicitudesEdicionProtocol,
    RepositorioSolicitudesEdicionSQL,
    ResolverIdentidadEntornoProtocol,
    ResolverIdentidadEntornoSQL,
    VerificadorContextoContableProtocol,
    VerificadorContextoContableSQL,
    VerificadorRelacionesEntidadProtocol,
    VerificadorRelacionesEntidadSQL,
)


class ErrorDominioEdicion(ValueError):
    def __init__(self, codigo: str, detalle: str = ""):
        self.codigo = codigo
        super().__init__(f"{codigo}: {detalle}" if detalle else codigo)


class PersistenciaEdicionNoDisponibleError(RuntimeError):
    pass


class ErrorIdempotenciaError(ErrorDominioEdicion):
    pass


class ConflictoConcurrenciaError(ErrorDominioEdicion):
    pass


class ValorOriginalObsoletoError(ErrorDominioEdicion):
    pass


class ErrorReconciliacionEjecucionRequerida(RuntimeError):
    """Indica que el estado externo es incierto o fallo persistencia post-escritura; prohibido reintento ciego."""

    def __init__(self, codigo: str, detalle: str = ""):
        self.codigo = codigo
        super().__init__(f"{codigo}: {detalle}" if detalle else codigo)


@dataclass(frozen=True)
class ResultadoOperacionEdicion:
    solicitud: SolicitudCorreccionDocumento
    idempotente_reutilizada: bool = False
    autorizacion_payload: Optional[SolicitudAutorizacionCanonicaPayload] = None
    autorizacion_snapshot: Optional[SnapshotAutorizacionSQL] = None
    tarea_payload: Optional[TareaSistemaPayload] = None
    tarea_cierre_payload: Optional[TareaSistemaPayload] = None
    notificaciones: tuple[IntencionNotificacionEdicion, ...] = ()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _fingerprint_create(
    req: SolicitudCorreccionCreate,
    *,
    solicitante_usuario_id: int,
    campo_codigo: str,
    nuevo_valor: str,
) -> str:
    """Huella determinista de idempotencia ligada a solicitante, identidad completa y payload."""
    ident = req.identidad_documento
    data = {
        "solicitante_usuario_id": solicitante_usuario_id,
        "empresa_id": ident.empresa_id,
        "unidad_negocio_pk": ident.unidad_negocio_pk,
        "sucursal_id": ident.sucursal_id,
        "servidor_origen_id": ident.servidor_origen_id,
        "almacen_id": ident.almacen_id or "",
        "sistema_origen": ident.sistema_origen,
        "tipo_documento": ident.tipo_documento,
        "documento_id": ident.documento_id,
        "folio_actual": ident.folio_actual,
        "proveedor_id": ident.proveedor_id or "",
        "campo": campo_codigo,
        "valor_original_esperado": str(req.valor_original_esperado).strip(),
        "nuevo_valor": nuevo_valor,
        "motivo": req.motivo.strip(),
        "evidencia_refs": list(req.evidencia_refs),
        "canal_origen": req.canal_origen,
        "tipo_autorizacion_codigo": req.tipo_autorizacion_codigo,
        "enviar_a_autorizacion": bool(req.enviar_a_autorizacion),
    }
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _clave_idempotencia_externa(solicitud: SolicitudCorreccionDocumento) -> str:
    ver_aut = solicitud.version_autorizada or solicitud.version
    aut_id = solicitud.autorizacion_canonica_id or "NONE"
    return f"FDE-EXEC:{solicitud.solicitud_id}:V{ver_aut}:AUT{aut_id}"


def _nuevo_evento(
    solicitud_id: str,
    estado_anterior: Optional[EstadoSolicitudEdicion],
    estado_nuevo: EstadoSolicitudEdicion,
    accion: str,
    actor_usuario_id: int,
    canal: str,
    detalle: Optional[Mapping[str, Any]] = None,
) -> EventoHistorialCorreccion:
    return EventoHistorialCorreccion(
        evento_id=f"EV-{uuid.uuid4().hex[:16].upper()}",
        solicitud_id=solicitud_id,
        estado_anterior=estado_anterior.value if estado_anterior else None,
        estado_nuevo=estado_nuevo.value,
        accion=accion,
        actor_usuario_id=actor_usuario_id,
        canal=str(canal or "WEB").strip().upper(),
        timestamp_utc=_utc_now(),
        detalle=dict(detalle or {}),
    )


class FinDocumentEditionService:
    """Orquestador universal G3A-G3B-R2 para edicion documental gobernada."""

    def __init__(
        self,
        *,
        repositorio: Optional[RepositorioSolicitudesEdicionProtocol] = None,
        lector_documento: Optional[LectorDocumentoComprasProtocol] = None,
        motor_autorizaciones: Optional[MotorAutorizacionesSQLProtocol] = None,
        verificador_relaciones: Optional[VerificadorRelacionesEntidadProtocol] = None,
        verificador_contable: Optional[VerificadorContextoContableProtocol] = None,
        resolver_entorno: Optional[ResolverIdentidadEntornoProtocol] = None,
        registro_capacidades: Optional[RegistroCapacidadesEdicion] = None,
        registro_adaptadores: Optional[RegistroAdaptadoresOrigen] = None,
        adaptador_origen: Optional[AdaptadorEscrituraOrigenProtocol] = None,
        politica_permisos: PoliticaPermisosEdicion = POLITICA_PERMISOS_DEFECTO,
        destinatarios_resolver: Optional[DestinatariosNotificacionResolverProtocol] = None,
        permission_resolver: Optional[Callable[[int, str], Optional[Mapping[str, Any]]]] = None,
        scope_resolver: Optional[Callable[[int], Mapping[str, Any]]] = None,
        entorno_destino: Optional[str] = None,
        usar_persistencia_sql_defecto: bool = False,
    ):
        self._repo = repositorio if repositorio is not None else (RepositorioSolicitudesEdicionSQL() if usar_persistencia_sql_defecto else None)
        self._lector = lector_documento if lector_documento is not None else (LectorDocumentoComprasSQL() if usar_persistencia_sql_defecto else None)
        self._motor_aut = motor_autorizaciones if motor_autorizaciones is not None else (MotorAutorizacionesSQLCanonico() if usar_persistencia_sql_defecto else None)
        self._verificador_relaciones = verificador_relaciones if verificador_relaciones is not None else (VerificadorRelacionesEntidadSQL() if usar_persistencia_sql_defecto else None)
        self._verificador_contable = verificador_contable if verificador_contable is not None else (VerificadorContextoContableSQL() if usar_persistencia_sql_defecto else None)
        self._resolver_entorno = resolver_entorno if resolver_entorno is not None else (ResolverIdentidadEntornoSQL() if usar_persistencia_sql_defecto else None)

        self._registro_capacidades = registro_capacidades or construir_registro_capacidades_v1()
        self._registro_adaptadores = registro_adaptadores or construir_registro_adaptadores_v1()
        if adaptador_origen is not None:
            self._registro_adaptadores.registrar(adaptador_origen)

        self._politica_permisos = politica_permisos
        self._destinatarios_resolver = destinatarios_resolver
        self._permission_resolver = permission_resolver
        self._scope_resolver = scope_resolver
        self._entorno_destino_raw = entorno_destino

    def _require_repo(self) -> RepositorioSolicitudesEdicionProtocol:
        if self._repo is None:
            raise PersistenciaEdicionNoDisponibleError("FIN_DOCUMENT_EDITION_SQL_PERSISTENCE_NOT_CONFIGURED")
        return self._repo

    def _require_lector(self) -> LectorDocumentoComprasProtocol:
        if self._lector is None:
            raise PersistenciaEdicionNoDisponibleError("COMPRAS_RECEPCIONES_READER_NOT_CONFIGURED")
        return self._lector

    def _require_motor_autorizaciones(self) -> MotorAutorizacionesSQLProtocol:
        if self._motor_aut is None:
            raise ErrorPoliticaEdicion("MOTOR_AUTORIZACIONES_SQL_NO_CONFIGURADO")
        return self._motor_aut

    def _require_verificador_relaciones(self) -> VerificadorRelacionesEntidadProtocol:
        if self._verificador_relaciones is None:
            raise ErrorPoliticaEdicion("VERIFICADOR_RELACIONES_ENTIDAD_NO_CONFIGURADO")
        return self._verificador_relaciones

    def _require_verificador_contable(self) -> VerificadorContextoContableProtocol:
        if self._verificador_contable is None:
            raise ErrorPoliticaEdicion("VERIFICADOR_CONTABLE_NO_CONFIGURADO")
        return self._verificador_contable

    def _construir_notificaciones_servidor(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        evento: str,
    ) -> tuple[IntencionNotificacionEdicion, ...]:
        """Resuelve destinatarios exclusivamente en servidor (nunca desde el cliente)."""
        if self._destinatarios_resolver is None:
            return ()
        destinatarios = self._destinatarios_resolver.resolver_destinatarios(solicitud, evento=evento) or ()
        return tuple(
            construir_intencion_notificacion(
                solicitud,
                evento=evento,
                canal=dest.canal,
                destinatario_usuario_id=dest.usuario_id,
                rol_destinatario=dest.rol_destinatario,
            )
            for dest in destinatarios
        )

    def _resolver_entorno_verificado(self) -> Optional[IdentidadEntornoDestino]:
        if self._resolver_entorno is None:
            return None
        return self._resolver_entorno.resolver_entorno_destino()

    def crear_solicitud(
        self,
        req: SolicitudCorreccionCreate,
        current_user: Mapping[str, Any],
        *,
        rol_autorizador_parametrico: str = "TESORERIA",
    ) -> ResultadoOperacionEdicion:
        repo = self._require_repo()
        lector = self._require_lector()
        verif_rel = self._require_verificador_relaciones()
        verif_cont = self._require_verificador_contable()
        motor_aut = self._require_motor_autorizaciones()

        # 1. Elegibilidad desacoplada por politica de capacidad
        eleg = resolver_elegibilidad_documento(
            req.identidad_documento,
            req.campo,
            registro_capacidades=self._registro_capacidades,
        )
        nuevo_valor = validar_nuevo_valor_por_campo(
            eleg.campo_codigo,
            req.nuevo_valor,
            politica_capacidad=eleg.politica_capacidad,
        )

        # 2. Verificar que las relaciones empresa/unidad/sucursal/servidor/sistema/almacen sean reales
        verif_rel.verificar_relaciones(req.identidad_documento)

        # 3. RBAC SQL + aislamiento empresa/unidad/sucursal/servidor (sin overrides de cliente)
        actor = verificar_permiso_y_alcance_edicion(
            current_user,
            accion="SOLICITAR",
            empresa_id=req.identidad_documento.empresa_id,
            unidad_negocio_pk=req.identidad_documento.unidad_negocio_pk,
            sucursal_id=req.identidad_documento.sucursal_id,
            servidor_origen_id=req.identidad_documento.servidor_origen_id,
            politica_permisos=self._politica_permisos,
            permission_resolver=self._permission_resolver,
            scope_resolver=self._scope_resolver,
        )

        # 4. Idempotencia fail-closed ligada al solicitante, contexto y payload completo
        fingerprint = _fingerprint_create(
            req,
            solicitante_usuario_id=actor.usuario_id,
            campo_codigo=eleg.campo_codigo,
            nuevo_valor=nuevo_valor,
        )
        existente = repo.obtener_por_idempotency_key(req.idempotency_key)
        if existente is not None:
            if existente.solicitante_usuario_id != actor.usuario_id:
                raise ErrorIdempotenciaError(
                    "IDEMPOTENCY_CROSS_USER_FORBIDDEN",
                    "La clave de idempotencia pertenece a otro usuario; acceso denegado.",
                )
            if existente.payload_fingerprint != fingerprint:
                raise ErrorIdempotenciaError(
                    "IDEMPOTENCY_PAYLOAD_CONFLICT",
                    "La clave de idempotencia ya existe con contenido o contexto diferente.",
                )
            return ResultadoOperacionEdicion(solicitud=existente, idempotente_reutilizada=True)

        # 5. Concurrencia sobre identidad documental completa + campo
        if repo.existe_solicitud_activa(req.identidad_documento, eleg.campo_codigo):
            raise ConflictoConcurrenciaError(
                "CONFLICTO_CONCURRENCIA_DOCUMENTO",
                f"Ya existe una solicitud activa para {req.identidad_documento.documento_id}/{eleg.campo_codigo}.",
            )

        # 6. Valor original verificado por backend
        valor_servidor = lector.obtener_valor_campo(req.identidad_documento, eleg.campo)
        if valor_servidor is None:
            raise ErrorDominioEdicion("DOCUMENTO_NO_ENCONTRADO_EN_EDARSAHUB")
        valor_servidor_clean = str(valor_servidor).strip()
        if str(req.valor_original_esperado).strip() != valor_servidor_clean:
            raise ValorOriginalObsoletoError(
                "VALOR_ORIGINAL_OBSOLETO",
                f"Esperado '{req.valor_original_esperado}' pero EDARSAHUB tiene '{valor_servidor_clean}'.",
            )
        if nuevo_valor == valor_servidor_clean:
            raise ErrorDominioEdicion("SIN_CAMBIO_EFECTIVO", "El nuevo valor es igual al valor actual.")

        # 7. Politica contable resuelta exclusivamente en servidor (ignora booleano del cliente)
        ctx_contable = verif_cont.obtener_contexto_contable(
            req.identidad_documento,
            eleg.campo_codigo,
            nuevo_valor,
        )
        dec_contable = evaluar_politica_validacion_contable(
            campo_codigo=eleg.campo_codigo,
            politica_capacidad=eleg.politica_capacidad,
            contexto_contable=ctx_contable,
        )
        if not dec_contable.permitido:
            raise ErrorPoliticaEdicion(
                dec_contable.codigo_bloqueo or "RESTRICCION_CONTABLE_BLOQUEADA",
                dec_contable.detalle_bloqueo,
            )

        now = _utc_now()
        solicitud_id = f"FDE-{uuid.uuid4().hex[:16].upper()}"
        folio_solicitud = f"EDC-{now.strftime('%Y%m%d')}-{solicitud_id[-6:]}"
        estado_inicial = (
            EstadoSolicitudEdicion.PENDIENTE_AUTORIZACION
            if req.enviar_a_autorizacion
            else EstadoSolicitudEdicion.BORRADOR
        )

        solicitud = SolicitudCorreccionDocumento(
            solicitud_id=solicitud_id,
            folio_solicitud=folio_solicitud,
            idempotency_key=req.idempotency_key,
            payload_fingerprint=fingerprint,
            identidad_documento=req.identidad_documento,
            campo=eleg.campo,
            valor_original_verificado=valor_servidor_clean,
            nuevo_valor=nuevo_valor,
            motivo=req.motivo.strip(),
            evidencia_refs=tuple(req.evidencia_refs),
            solicitante_usuario_id=actor.usuario_id,
            estado=estado_inicial,
            version=1,
            requiere_validacion_contabilidad=dec_contable.requiere_validacion_contabilidad,
            tipo_autorizacion_codigo=req.tipo_autorizacion_codigo,
            canal_origen=req.canal_origen,
            created_at_utc=now,
            updated_at_utc=now,
            entidad_nombre_canonica=eleg.politica_capacidad.entidad_nombre_canonica,
            motivos_validacion_contable=dec_contable.motivos,
            historial=[
                _nuevo_evento(
                    solicitud_id,
                    None,
                    estado_inicial,
                    "CREAR_SOLICITUD",
                    actor.usuario_id,
                    req.canal_origen,
                    {
                        "campo": eleg.campo_codigo,
                        "valor_original": valor_servidor_clean,
                        "nuevo_valor": nuevo_valor,
                        "requiere_validacion_contabilidad": dec_contable.requiere_validacion_contabilidad,
                        "motivos_validacion_contable": list(dec_contable.motivos),
                    },
                )
            ],
        )

        auth_payload: Optional[SolicitudAutorizacionCanonicaPayload] = None
        auth_snap: Optional[SnapshotAutorizacionSQL] = None
        tarea_payload: Optional[TareaSistemaPayload] = None
        if estado_inicial == EstadoSolicitudEdicion.PENDIENTE_AUTORIZACION:
            auth_payload = construir_payload_autorizacion_canonica(solicitud)
            auth_snap = motor_aut.crear_autorizacion(auth_payload)
            solicitud.autorizacion_canonica_id = str(auth_snap.autorizacion_id)
            tarea_payload = construir_payload_tarea_sistema(
                solicitud, rol_destino_parametrico=rol_autorizador_parametrico, etapa="AUTORIZACION"
            )
            solicitud.tarea_sistema_ref = tarea_payload.idempotency_key

        notifs = self._construir_notificaciones_servidor(solicitud, evento="SOLICITUD_REGISTRADA")

        try:
            guardada = repo.guardar_nueva(
                solicitud,
                tarea_payload=tarea_payload,
                notificaciones=notifs,
            )
        except ConflictoConcurrenciaPersistenciaError as exc:
            raise ConflictoConcurrenciaError(exc.codigo, str(exc)) from exc
        except Exception:
            # Si se creo autorizacion canonica pero fallo la persistencia de la solicitud, invalidarla
            if auth_snap is not None:
                try:
                    motor_aut.invalidar_autorizacion(
                        autorizacion_id=auth_snap.autorizacion_id,
                        motivo="ROLLBACK_CREACION_SOLICITUD",
                        actor_usuario_id=actor.usuario_id,
                    )
                except Exception:
                    pass
            raise

        return ResultadoOperacionEdicion(
            solicitud=guardada,
            autorizacion_payload=auth_payload,
            autorizacion_snapshot=auth_snap,
            tarea_payload=tarea_payload,
            notificaciones=notifs,
        )

    def resolver_autorizacion(
        self,
        solicitud_id: str,
        current_user: Mapping[str, Any],
        *,
        aprobar: bool,
        version_esperada: int,
        canal: str = "WEB",
        comentario: str = "",
        es_validacion_contabilidad: bool = False,
        rol_ejecutor_parametrico: str = "AUDITORIA",
    ) -> ResultadoOperacionEdicion:
        repo = self._require_repo()
        motor_aut = self._require_motor_autorizaciones()
        solicitud = repo.obtener_por_id(solicitud_id)
        if solicitud is None:
            raise ErrorDominioEdicion("SOLICITUD_NO_ENCONTRADA", solicitud_id)
        if solicitud.version != version_esperada:
            raise ConflictoConcurrenciaError("VERSION_CONCURRENCIA_DESACTUALIZADA")

        accion_rbac = "VALIDAR_CONTABILIDAD" if es_validacion_contabilidad else ("AUTORIZAR" if aprobar else "RECHAZAR")
        actor = verificar_permiso_y_alcance_edicion(
            current_user,
            accion=accion_rbac,
            empresa_id=solicitud.identidad_documento.empresa_id,
            unidad_negocio_pk=solicitud.identidad_documento.unidad_negocio_pk,
            sucursal_id=solicitud.identidad_documento.sucursal_id,
            servidor_origen_id=solicitud.identidad_documento.servidor_origen_id,
            politica_permisos=self._politica_permisos,
            permission_resolver=self._permission_resolver,
            scope_resolver=self._scope_resolver,
        )

        validar_segregacion_funciones(
            solicitante_usuario_id=solicitud.solicitante_usuario_id,
            actor_usuario_id=actor.usuario_id,
            accion=accion_rbac,
            autorizadores_usuario_ids=solicitud.autorizadores_usuario_ids,
            contabilidad_validador_usuario_id=solicitud.contabilidad_validador_usuario_id,
        )

        if (
            aprobar
            and solicitud.estado in (EstadoSolicitudEdicion.AUTORIZADA, EstadoSolicitudEdicion.PENDIENTE_EJECUCION)
            and not es_validacion_contabilidad
        ):
            raise ErrorPoliticaEdicion("AUTORIZACION_DUPLICADA_BLOQUEADA")

        estado_anterior = solicitud.estado
        tarea_payload: Optional[TareaSistemaPayload] = None
        auth_snap: Optional[SnapshotAutorizacionSQL] = None

        if not aprobar:
            if not str(comentario or "").strip():
                raise ErrorDominioEdicion("MOTIVO_RECHAZO_REQUERIDO")
            validar_transicion_estado(estado_anterior, EstadoSolicitudEdicion.RECHAZADA)
            if solicitud.autorizacion_canonica_id:
                auth_snap = motor_aut.resolver_autorizacion(
                    solicitud=solicitud,
                    autorizacion_id=int(solicitud.autorizacion_canonica_id),
                    usuario_autorizador_id=actor.usuario_id,
                    aprobar=False,
                    comentario=comentario,
                )
            solicitud.estado = EstadoSolicitudEdicion.RECHAZADA
            evento_notif = "RECHAZADA"
        else:
            if es_validacion_contabilidad:
                if estado_anterior != EstadoSolicitudEdicion.AUTORIZADA:
                    raise ErrorPoliticaEdicion("VALIDACION_CONTABILIDAD_REQUIERE_AUTORIZACION_PREVIA")
                # Verificar autorizacion SQL efectiva antes de validar contabilidad
                auth_snap = motor_aut.obtener_autorizacion_vigente(solicitud)
                validar_autorizacion_sql_efectiva(solicitud, auth_snap)
                solicitud.contabilidad_validador_usuario_id = actor.usuario_id
                validar_transicion_estado(estado_anterior, EstadoSolicitudEdicion.PENDIENTE_EJECUCION)
                solicitud.estado = EstadoSolicitudEdicion.PENDIENTE_EJECUCION
                evento_notif = "AUTORIZADA"
                tarea_payload = construir_payload_tarea_sistema(
                    solicitud, rol_destino_parametrico=rol_ejecutor_parametrico, etapa="EJECUCION"
                )
                solicitud.tarea_sistema_ref = tarea_payload.idempotency_key
            else:
                validar_transicion_estado(estado_anterior, EstadoSolicitudEdicion.AUTORIZADA)
                if not solicitud.autorizacion_canonica_id:
                    raise ErrorPoliticaEdicion("AUTORIZACION_SQL_AUSENTE")
                auth_snap = motor_aut.resolver_autorizacion(
                    solicitud=solicitud,
                    autorizacion_id=int(solicitud.autorizacion_canonica_id),
                    usuario_autorizador_id=actor.usuario_id,
                    aprobar=True,
                    comentario=comentario,
                )
                solicitud.autorizadores_usuario_ids = tuple(
                    sorted(set(solicitud.autorizadores_usuario_ids) | set(auth_snap.autorizadores_ids) | {actor.usuario_id})
                )
                solicitud.version_autorizada = auth_snap.version_solicitud_autorizada
                solicitud.sello_valores_autorizados = calcular_sello_valores_autorizados(solicitud)
                # Confirmar que el estado resultante en SQL Server cumple todos los criterios
                validar_autorizacion_sql_efectiva(solicitud, auth_snap)

                if solicitud.requiere_validacion_contabilidad:
                    solicitud.estado = EstadoSolicitudEdicion.AUTORIZADA
                    tarea_payload = construir_payload_tarea_sistema(
                        solicitud, rol_destino_parametrico="CONTABILIDAD", etapa="VALIDACION_CONTABILIDAD"
                    )
                else:
                    solicitud.estado = EstadoSolicitudEdicion.PENDIENTE_EJECUCION
                    tarea_payload = construir_payload_tarea_sistema(
                        solicitud, rol_destino_parametrico=rol_ejecutor_parametrico, etapa="EJECUCION"
                    )
                solicitud.tarea_sistema_ref = tarea_payload.idempotency_key
                evento_notif = "AUTORIZADA"

        solicitud.version += 1
        solicitud.updated_at_utc = _utc_now()
        solicitud.historial.append(
            _nuevo_evento(
                solicitud.solicitud_id,
                estado_anterior,
                solicitud.estado,
                accion_rbac,
                actor.usuario_id,
                canal,
                {"comentario": comentario, "autorizacion_canonica_id": solicitud.autorizacion_canonica_id},
            )
        )

        notifs = self._construir_notificaciones_servidor(solicitud, evento=evento_notif)
        try:
            actualizada = repo.actualizar_con_version(
                solicitud,
                version_esperada=version_esperada,
                tarea_payload=tarea_payload,
                notificaciones=notifs,
            )
        except ConflictoConcurrenciaPersistenciaError as exc:
            raise ConflictoConcurrenciaError(exc.codigo, str(exc)) from exc

        return ResultadoOperacionEdicion(
            solicitud=actualizada,
            autorizacion_snapshot=auth_snap,
            tarea_payload=tarea_payload,
            notificaciones=notifs,
        )

    def modificar_nuevo_valor(
        self,
        solicitud_id: str,
        current_user: Mapping[str, Any],
        *,
        nuevo_valor: str,
        motivo_cambio: str,
        version_esperada: int,
        canal: str = "WEB",
        rol_autorizador_parametrico: str = "TESORERIA",
    ) -> ResultadoOperacionEdicion:
        """Modifica el valor propuesto exigiendo ownership, invalidando autorizacion SQL,
        cerrando tareas obsoletas y generando nueva autorizacion canonica (Hallazgo G)."""
        repo = self._require_repo()
        motor_aut = self._require_motor_autorizaciones()
        verif_cont = self._require_verificador_contable()

        solicitud = repo.obtener_por_id(solicitud_id)
        if solicitud is None:
            raise ErrorDominioEdicion("SOLICITUD_NO_ENCONTRADA", solicitud_id)
        if solicitud.version != version_esperada:
            raise ConflictoConcurrenciaError("VERSION_CONCURRENCIA_DESACTUALIZADA")

        actor = verificar_permiso_y_alcance_edicion(
            current_user,
            accion="MODIFICAR",
            empresa_id=solicitud.identidad_documento.empresa_id,
            unidad_negocio_pk=solicitud.identidad_documento.unidad_negocio_pk,
            sucursal_id=solicitud.identidad_documento.sucursal_id,
            servidor_origen_id=solicitud.identidad_documento.servidor_origen_id,
            politica_permisos=self._politica_permisos,
            permission_resolver=self._permission_resolver,
            scope_resolver=self._scope_resolver,
        )

        # Verificar ownership estricto del solicitante
        if actor.usuario_id != solicitud.solicitante_usuario_id:
            raise ErrorPoliticaEdicion(
                "MODIFICACION_OWNERSHIP_DENEGADO",
                "Solo el solicitante propietario puede modificar el valor propuesto de la solicitud.",
            )

        eleg = resolver_elegibilidad_documento(
            solicitud.identidad_documento,
            solicitud.campo_codigo,
            registro_capacidades=self._registro_capacidades,
        )
        valor_validado = validar_nuevo_valor_por_campo(
            eleg.campo_codigo,
            nuevo_valor,
            politica_capacidad=eleg.politica_capacidad,
        )
        if valor_validado == solicitud.valor_original_verificado:
            raise ErrorDominioEdicion("SIN_CAMBIO_EFECTIVO")

        estado_anterior = solicitud.estado
        if estado_anterior in (
            EstadoSolicitudEdicion.EN_EJECUCION,
            EstadoSolicitudEdicion.PENDIENTE_RECONCILIACION_ORIGEN,
            EstadoSolicitudEdicion.EJECUTADA,
            EstadoSolicitudEdicion.PENDIENTE_SINCRONIZACION,
            EstadoSolicitudEdicion.CONCILIADA,
            EstadoSolicitudEdicion.RECHAZADA,
            EstadoSolicitudEdicion.CANCELADA,
        ):
            raise ErrorPoliticaEdicion("SOLICITUD_NO_MODIFICABLE_EN_ESTADO_ACTUAL", estado_anterior.value)

        # Reevaluar politica contable en servidor sobre el nuevo valor
        ctx_contable = verif_cont.obtener_contexto_contable(
            solicitud.identidad_documento,
            solicitud.campo_codigo,
            valor_validado,
        )
        dec_contable = evaluar_politica_validacion_contable(
            campo_codigo=solicitud.campo_codigo,
            politica_capacidad=eleg.politica_capacidad,
            contexto_contable=ctx_contable,
        )
        if not dec_contable.permitido:
            raise ErrorPoliticaEdicion(
                dec_contable.codigo_bloqueo or "RESTRICCION_CONTABLE_BLOQUEADA",
                dec_contable.detalle_bloqueo,
            )

        valor_anterior_propuesto = solicitud.nuevo_valor
        autorizacion_previa_id = solicitud.autorizacion_canonica_id
        tarea_obsoleta_ref = solicitud.tarea_sistema_ref

        solicitud.nuevo_valor = valor_validado
        solicitud.motivo = f"{solicitud.motivo} | Ajuste: {motivo_cambio.strip()}"
        solicitud.requiere_validacion_contabilidad = dec_contable.requiere_validacion_contabilidad
        solicitud.motivos_validacion_contable = dec_contable.motivos

        nueva_auth_payload: Optional[SolicitudAutorizacionCanonicaPayload] = None
        nueva_auth_snap: Optional[SnapshotAutorizacionSQL] = None
        tarea_cierre_payload: Optional[TareaSistemaPayload] = None
        nueva_tarea_payload: Optional[TareaSistemaPayload] = None
        estaba_autorizada = estado_anterior in (
            EstadoSolicitudEdicion.AUTORIZADA,
            EstadoSolicitudEdicion.PENDIENTE_EJECUCION,
        )

        # Avanzar version antes de emitir la nueva autorizacion canonica para vincular la nueva version
        solicitud.version += 1

        if estaba_autorizada or autorizacion_previa_id:
            if estaba_autorizada:
                validar_transicion_estado(estado_anterior, EstadoSolicitudEdicion.PENDIENTE_AUTORIZACION)
                solicitud.estado = EstadoSolicitudEdicion.PENDIENTE_AUTORIZACION
            if autorizacion_previa_id:
                motor_aut.invalidar_autorizacion(
                    autorizacion_id=int(autorizacion_previa_id),
                    motivo=f"MODIFICACION_VALOR: {motivo_cambio.strip()}",
                    actor_usuario_id=actor.usuario_id,
                )
                solicitud.autorizaciones_invalidadas_ids = tuple(
                    list(solicitud.autorizaciones_invalidadas_ids) + [str(autorizacion_previa_id)]
                )
            # Invalidar sello y aprobadores previos
            solicitud.sello_valores_autorizados = None
            solicitud.autorizacion_canonica_id = None
            solicitud.version_autorizada = None
            solicitud.autorizadores_usuario_ids = ()
            solicitud.contabilidad_validador_usuario_id = None

            if tarea_obsoleta_ref:
                tarea_cierre_payload = construir_payload_cierre_tarea_obsoleta(
                    solicitud,
                    tarea_ref_obsoleta=tarea_obsoleta_ref,
                    motivo_cierre=motivo_cambio.strip(),
                )

            if solicitud.estado == EstadoSolicitudEdicion.PENDIENTE_AUTORIZACION:
                nueva_auth_payload = construir_payload_autorizacion_canonica(solicitud)
                nueva_auth_snap = motor_aut.crear_autorizacion(nueva_auth_payload)
                solicitud.autorizacion_canonica_id = str(nueva_auth_snap.autorizacion_id)
                nueva_tarea_payload = construir_payload_tarea_sistema(
                    solicitud,
                    rol_destino_parametrico=rol_autorizador_parametrico,
                    etapa="REAUTORIZACION",
                )
                solicitud.tarea_sistema_ref = nueva_tarea_payload.idempotency_key

        solicitud.updated_at_utc = _utc_now()
        solicitud.historial.append(
            _nuevo_evento(
                solicitud.solicitud_id,
                estado_anterior,
                solicitud.estado,
                "MODIFICAR_VALOR_INVALIDA_AUTORIZACION" if estaba_autorizada else "MODIFICAR_VALOR",
                actor.usuario_id,
                canal,
                {
                    "valor_propuesto_anterior": valor_anterior_propuesto,
                    "nuevo_valor": valor_validado,
                    "motivo_cambio": motivo_cambio,
                    "autorizacion_invalidada_id": autorizacion_previa_id,
                    "nueva_autorizacion_id": solicitud.autorizacion_canonica_id,
                    "tarea_obsoleta_revocada": tarea_obsoleta_ref,
                },
            )
        )

        notifs = self._construir_notificaciones_servidor(
            solicitud,
            evento="AUTORIZACION_INVALIDADA" if estaba_autorizada else "SOLICITUD_REGISTRADA",
        )
        try:
            actualizada = repo.actualizar_con_version(
                solicitud,
                version_esperada=version_esperada,
                tarea_payload=nueva_tarea_payload,
                tarea_cierre_payload=tarea_cierre_payload,
                notificaciones=notifs,
            )
        except ConflictoConcurrenciaPersistenciaError as exc:
            raise ConflictoConcurrenciaError(exc.codigo, str(exc)) from exc

        return ResultadoOperacionEdicion(
            solicitud=actualizada,
            autorizacion_payload=nueva_auth_payload,
            autorizacion_snapshot=nueva_auth_snap,
            tarea_payload=nueva_tarea_payload,
            tarea_cierre_payload=tarea_cierre_payload,
            notificaciones=notifs,
        )

    def ejecutar_correccion(
        self,
        solicitud_id: str,
        current_user: Mapping[str, Any],
        *,
        version_esperada: int,
        canal: str = "WEB",
    ) -> ResultadoOperacionEdicion:
        """Ejecuta exclusivamente correccion con autorizacion SQL verificada,
        entorno destino verificado y reclamo atomico persistente EN_EJECUCION (Hallazgos B, C, H)."""
        repo = self._require_repo()
        motor_aut = self._require_motor_autorizaciones()
        verif_rel = self._require_verificador_relaciones()

        solicitud = repo.obtener_por_id(solicitud_id)
        if solicitud is None:
            raise ErrorDominioEdicion("SOLICITUD_NO_ENCONTRADA", solicitud_id)
        if solicitud.estado in (
            EstadoSolicitudEdicion.EN_EJECUCION,
            EstadoSolicitudEdicion.PENDIENTE_RECONCILIACION_ORIGEN,
        ):
            raise ErrorReconciliacionEjecucionRequerida(
                "REINTENTO_CIEGO_PROHIBIDO_REQUIERE_RECONCILIACION",
                f"La solicitud {solicitud_id} esta en {solicitud.estado.value}; ejecutar reconciliar_ejecucion_interrumpida.",
            )
        if solicitud.version != version_esperada:
            raise ConflictoConcurrenciaError("VERSION_CONCURRENCIA_DESACTUALIZADA")
        if solicitud.estado != EstadoSolicitudEdicion.PENDIENTE_EJECUCION:
            raise ErrorPoliticaEdicion("SOLICITUD_NO_LISTA_PARA_EJECUCION", solicitud.estado.value)

        # 1. Revalidacion de elegibilidad, relaciones, RBAC, SoD
        resolver_elegibilidad_documento(
            solicitud.identidad_documento,
            solicitud.campo_codigo,
            registro_capacidades=self._registro_capacidades,
        )
        verif_rel.verificar_relaciones(solicitud.identidad_documento)
        actor = verificar_permiso_y_alcance_edicion(
            current_user,
            accion="EJECUTAR",
            empresa_id=solicitud.identidad_documento.empresa_id,
            unidad_negocio_pk=solicitud.identidad_documento.unidad_negocio_pk,
            sucursal_id=solicitud.identidad_documento.sucursal_id,
            servidor_origen_id=solicitud.identidad_documento.servidor_origen_id,
            politica_permisos=self._politica_permisos,
            permission_resolver=self._permission_resolver,
            scope_resolver=self._scope_resolver,
        )
        validar_segregacion_funciones(
            solicitante_usuario_id=solicitud.solicitante_usuario_id,
            actor_usuario_id=actor.usuario_id,
            accion="EJECUTAR",
            autorizadores_usuario_ids=solicitud.autorizadores_usuario_ids,
            contabilidad_validador_usuario_id=solicitud.contabilidad_validador_usuario_id,
        )

        # 2. Validacion de autorizacion SQL efectiva (sello SHA-256 NO es suficiente)
        snapshot_sql = motor_aut.obtener_autorizacion_vigente(solicitud)
        validar_autorizacion_sql_efectiva(
            solicitud,
            snapshot_sql,
            actor_ejecutor_usuario_id=actor.usuario_id,
        )

        # 3. Frontera de entorno verificado + adaptador certificado por sistema origen
        identidad_entorno = self._resolver_entorno_verificado()
        adaptador = self._registro_adaptadores.obtener(solicitud.identidad_documento.sistema_origen)
        decision = evaluar_frontera_ejecucion_origen(
            adaptador_certificado_disponible=bool(adaptador and adaptador.certificado),
            autorizacion_vigente=True,
            permiso_ejecutor=True,
            identidad_entorno=identidad_entorno,
            entorno_destino=self._entorno_destino_raw,
        )
        if not decision.permitido:
            if decision.codigo == "BD_SDK_ADAPTER_NOT_CERTIFIED":
                raise AdaptadorOrigenNoCertificadoError(f"{decision.codigo}: {decision.motivo}")
            raise ErrorPoliticaEdicion(decision.codigo, decision.motivo)
        adaptador_cert = self._registro_adaptadores.exigir_certificado(
            solicitud.identidad_documento.sistema_origen
        )

        # 4. Adquisicion atomica persistente (EN_EJECUCION) ANTES de llamar al adaptador externo
        idempotency_externa = _clave_idempotencia_externa(solicitud)
        try:
            sol_en_ejecucion, claim = repo.adquirir_reclamo_ejecucion(
                solicitud.solicitud_id,
                version_esperada=version_esperada,
                ejecutor_usuario_id=actor.usuario_id,
                autorizacion_canonica_id=str(solicitud.autorizacion_canonica_id),
                idempotency_key_externa=idempotency_externa,
                canal=canal,
            )
        except ConflictoConcurrenciaPersistenciaError as exc:
            raise ConflictoConcurrenciaError(exc.codigo, str(exc)) from exc

        # 5. Idempotencia del efecto externo: verificar ejecucion previa en el sistema origen
        consulta_previa = adaptador_cert.consultar_estado_ejecucion(
            sol_en_ejecucion,
            idempotency_key_externa=claim.idempotency_key_externa,
        )
        if consulta_previa.resultado == ResultadoConsultaOrigen.EJECUTADO_CONFIRMADO and consulta_previa.autoritativo:
            evidencia: Mapping[str, Any] = {
                "verificado_en_origen": True,
                "idempotente_efecto_previo": True,
                "idempotency_key_externa": claim.idempotency_key_externa,
                "referencia_externa": consulta_previa.referencia_externa,
                **dict(consulta_previa.detalle),
            }
        elif consulta_previa.resultado == ResultadoConsultaOrigen.DESCONOCIDO:
            repo.marcar_pendiente_reconciliacion(
                sol_en_ejecucion.solicitud_id,
                claim=claim,
                motivo="ESTADO_EXTERNO_DESCONOCIDO_PRE_EJECUCION",
                actor_usuario_id=actor.usuario_id,
                canal=canal,
            )
            raise ErrorReconciliacionEjecucionRequerida(
                "ESTADO_EXTERNO_DESCONOCIDO",
                "No se puede determinar si la correccion ya fue aplicada en origen; prohibido reintento ciego.",
            )
        else:
            # 6. Ejecutar en adaptador certificado con clave de idempotencia externa
            try:
                evidencia = adaptador_cert.ejecutar_y_verificar_correccion(
                    sol_en_ejecucion,
                    idempotency_key_externa=claim.idempotency_key_externa,
                )
            except Exception as exc:
                # Ante falla durante llamada externa, NO asumimos que no hubo efecto: marcar reconciliacion
                repo.marcar_pendiente_reconciliacion(
                    sol_en_ejecucion.solicitud_id,
                    claim=claim,
                    motivo=f"FALLO_DURANTE_LLAMADA_ADAPTADOR: {type(exc).__name__}",
                    actor_usuario_id=actor.usuario_id,
                    canal=canal,
                )
                raise ErrorReconciliacionEjecucionRequerida(
                    "FALLO_EJECUCION_REQUIERE_RECONCILIACION",
                    f"Error durante escritura en origen ({type(exc).__name__}); requiere reconciliacion antes de reintentar.",
                ) from exc

            if not isinstance(evidencia, Mapping) or evidencia.get("verificado_en_origen") is not True:
                repo.marcar_pendiente_reconciliacion(
                    sol_en_ejecucion.solicitud_id,
                    claim=claim,
                    motivo="EJECUCION_NO_VERIFICADA_EN_ORIGEN",
                    actor_usuario_id=actor.usuario_id,
                    canal=canal,
                )
                raise ErrorPoliticaEdicion(
                    "EJECUCION_NO_VERIFICADA_EN_ORIGEN",
                    "No se puede declarar EJECUTADA sin verificacion efectiva en el sistema origen.",
                )

        # 7. Persistir cierre de ejecucion en EDARSAHUB (si falla tras efecto externo -> reconciliacion)
        sol_en_ejecucion.ejecutor_usuario_id = actor.usuario_id
        sol_en_ejecucion.evidencia_ejecucion_origen = dict(evidencia)
        sol_en_ejecucion.estado = EstadoSolicitudEdicion.PENDIENTE_SINCRONIZACION
        sol_en_ejecucion.version = claim.version_reclamada + 1
        sol_en_ejecucion.updated_at_utc = _utc_now()
        sol_en_ejecucion.historial.append(
            _nuevo_evento(
                sol_en_ejecucion.solicitud_id,
                EstadoSolicitudEdicion.EN_EJECUCION,
                EstadoSolicitudEdicion.EJECUTADA,
                "EJECUTAR_Y_VERIFICAR_ORIGEN",
                actor.usuario_id,
                canal,
                dict(evidencia),
            )
        )
        sol_en_ejecucion.historial.append(
            _nuevo_evento(
                sol_en_ejecucion.solicitud_id,
                EstadoSolicitudEdicion.EJECUTADA,
                EstadoSolicitudEdicion.PENDIENTE_SINCRONIZACION,
                "ENVIAR_A_CONCILIACION",
                actor.usuario_id,
                canal,
            )
        )
        notifs = self._construir_notificaciones_servidor(sol_en_ejecucion, evento="EJECUTADA")
        try:
            actualizada = repo.finalizar_ejecucion_exitosa(
                sol_en_ejecucion,
                claim=claim,
                evidencia_origen=evidencia,
                canal=canal,
                notificaciones=notifs,
            )
        except Exception as exc:
            # El efecto externo ya ocurrio pero fallo la persistencia posterior en EDARSAHUB:
            # conservar estado EN_EJECUCION / PENDIENTE_RECONCILIACION_ORIGEN y prohibir reintento ciego.
            try:
                repo.marcar_pendiente_reconciliacion(
                    sol_en_ejecucion.solicitud_id,
                    claim=claim,
                    motivo=f"FALLO_PERSISTENCIA_POST_ESCRITURA_ORIGEN: {type(exc).__name__}",
                    actor_usuario_id=actor.usuario_id,
                    canal=canal,
                )
            except Exception:
                pass
            raise ErrorReconciliacionEjecucionRequerida(
                "POST_ESCRITURA_FALLO_REGISTRO_EDARSAHUB",
                "El origen confirmo la escritura pero fallo el registro en EDARSAHUB; usar reconciliar_ejecucion_interrumpida.",
            ) from exc

        return ResultadoOperacionEdicion(solicitud=actualizada, notificaciones=notifs)

    def reconciliar_ejecucion_interrumpida(
        self,
        solicitud_id: str,
        current_user: Mapping[str, Any],
        *,
        canal: str = "WEB",
    ) -> ResultadoOperacionEdicion:
        """Recuperacion segura tras caida de proceso o fallo post-escritura (Hallazgo C).

        Consulta el estado autoritativo en el adaptador certificado:
        - EJECUTADO_CONFIRMADO -> consolida a PENDIENTE_SINCRONIZACION sin re-ejecutar.
        - CONFIRMADO_NO_EJECUTADO -> pasa a ERROR_EJECUCION (sin efecto externo).
        - DESCONOCIDO -> permanece bloqueado en PENDIENTE_RECONCILIACION_ORIGEN (sin reintento ciego).
        """
        repo = self._require_repo()
        solicitud = repo.obtener_por_id(solicitud_id)
        if solicitud is None:
            raise ErrorDominioEdicion("SOLICITUD_NO_ENCONTRADA", solicitud_id)
        if solicitud.estado not in (
            EstadoSolicitudEdicion.EN_EJECUCION,
            EstadoSolicitudEdicion.PENDIENTE_RECONCILIACION_ORIGEN,
        ):
            raise ErrorPoliticaEdicion(
                "SOLICITUD_NO_REQUIERE_RECONCILIACION_ORIGEN",
                solicitud.estado.value,
            )
        claim = solicitud.reclamo_ejecucion_activo
        if claim is None:
            raise ErrorPoliticaEdicion("RECLAMO_EJECUCION_AUSENTE")

        actor = verificar_permiso_y_alcance_edicion(
            current_user,
            accion="EJECUTAR",
            empresa_id=solicitud.identidad_documento.empresa_id,
            unidad_negocio_pk=solicitud.identidad_documento.unidad_negocio_pk,
            sucursal_id=solicitud.identidad_documento.sucursal_id,
            servidor_origen_id=solicitud.identidad_documento.servidor_origen_id,
            politica_permisos=self._politica_permisos,
            permission_resolver=self._permission_resolver,
            scope_resolver=self._scope_resolver,
        )

        adaptador = self._registro_adaptadores.exigir_certificado(
            solicitud.identidad_documento.sistema_origen
        )
        evidencia_lookup = adaptador.consultar_estado_ejecucion(
            solicitud,
            idempotency_key_externa=claim.idempotency_key_externa,
        )

        if evidencia_lookup.resultado == ResultadoConsultaOrigen.EJECUTADO_CONFIRMADO and evidencia_lookup.autoritativo:
            evidencia = {
                "verificado_en_origen": True,
                "recuperado_por_reconciliacion": True,
                "idempotency_key_externa": claim.idempotency_key_externa,
                "referencia_externa": evidencia_lookup.referencia_externa,
                **dict(evidencia_lookup.detalle),
            }
            claim_actualizado = ReclamoEjecucionAtomico(
                claim_id=claim.claim_id,
                solicitud_id=claim.solicitud_id,
                version_reclamada=solicitud.version,
                ejecutor_usuario_id=claim.ejecutor_usuario_id,
                autorizacion_canonica_id=claim.autorizacion_canonica_id,
                idempotency_key_externa=claim.idempotency_key_externa,
                adquirido_at_utc=claim.adquirido_at_utc,
            )
            estado_ant = solicitud.estado
            solicitud.evidencia_ejecucion_origen = evidencia
            solicitud.estado = EstadoSolicitudEdicion.PENDIENTE_SINCRONIZACION
            solicitud.version += 1
            solicitud.updated_at_utc = _utc_now()
            solicitud.historial.append(
                _nuevo_evento(
                    solicitud.solicitud_id,
                    estado_ant,
                    EstadoSolicitudEdicion.EJECUTADA,
                    "RECONCILIAR_EJECUCION_CONFIRMADA_EN_ORIGEN",
                    actor.usuario_id,
                    canal,
                    evidencia,
                )
            )
            solicitud.historial.append(
                _nuevo_evento(
                    solicitud.solicitud_id,
                    EstadoSolicitudEdicion.EJECUTADA,
                    EstadoSolicitudEdicion.PENDIENTE_SINCRONIZACION,
                    "ENVIAR_A_CONCILIACION",
                    actor.usuario_id,
                    canal,
                )
            )
            actualizada = repo.finalizar_ejecucion_exitosa(
                solicitud,
                claim=claim_actualizado,
                evidencia_origen=evidencia,
                canal=canal,
            )
            return ResultadoOperacionEdicion(solicitud=actualizada)

        if evidencia_lookup.resultado == ResultadoConsultaOrigen.CONFIRMADO_NO_EJECUTADO and evidencia_lookup.autoritativo:
            actualizada = repo.marcar_error_ejecucion_sin_efecto(
                solicitud.solicitud_id,
                claim=claim,
                motivo="ORIGEN_CONFIRMO_NO_EJECUTADO",
                actor_usuario_id=actor.usuario_id,
                canal=canal,
            )
            return ResultadoOperacionEdicion(solicitud=actualizada)

        # DESCONOCIDO o no autoritativo: mantener bloqueado fail-closed
        repo.marcar_pendiente_reconciliacion(
            solicitud.solicitud_id,
            claim=claim,
            motivo="RECONCILIACION_RESULTADO_DESCONOCIDO",
            actor_usuario_id=actor.usuario_id,
            canal=canal,
        )
        raise ErrorReconciliacionEjecucionRequerida(
            "RECONCILIACION_INCONCLUSA_BLOQUEADA",
            "El origen no confirmo de forma autoritativa el estado; prohibido reintento ciego.",
        )

    def registrar_conciliacion(
        self,
        solicitud_id: str,
        current_user: Mapping[str, Any],
        *,
        version_esperada: int,
        canal: str = "SCHEDULER",
    ) -> ResultadoOperacionEdicion:
        """Solo declara CONCILIADA tras comprobar que EDARSAHUB refleja el nuevo valor autorizado."""
        repo = self._require_repo()
        lector = self._require_lector()
        solicitud = repo.obtener_por_id(solicitud_id)
        if solicitud is None:
            raise ErrorDominioEdicion("SOLICITUD_NO_ENCONTRADA", solicitud_id)
        if solicitud.version != version_esperada:
            raise ConflictoConcurrenciaError("VERSION_CONCURRENCIA_DESACTUALIZADA")
        validar_transicion_estado(solicitud.estado, EstadoSolicitudEdicion.CONCILIADA)

        actor = verificar_permiso_y_alcance_edicion(
            current_user,
            accion="CONCILIAR",
            empresa_id=solicitud.identidad_documento.empresa_id,
            unidad_negocio_pk=solicitud.identidad_documento.unidad_negocio_pk,
            sucursal_id=solicitud.identidad_documento.sucursal_id,
            servidor_origen_id=solicitud.identidad_documento.servidor_origen_id,
            politica_permisos=self._politica_permisos,
            permission_resolver=self._permission_resolver,
            scope_resolver=self._scope_resolver,
        )

        valor_edarsahub = lector.obtener_valor_campo(solicitud.identidad_documento, solicitud.campo)
        if str(valor_edarsahub or "").strip() != solicitud.nuevo_valor:
            raise ErrorPoliticaEdicion(
                "CONCILIACION_NO_VERIFICADA",
                f"EDARSAHUB aun muestra '{valor_edarsahub}' en lugar de '{solicitud.nuevo_valor}'.",
            )

        estado_anterior = solicitud.estado
        solicitud.estado = EstadoSolicitudEdicion.CONCILIADA
        solicitud.evidencia_conciliacion_edarsahub = {
            "valor_verificado": str(valor_edarsahub).strip(),
            "conciliado_utc": _utc_now().isoformat(),
        }
        solicitud.version += 1
        solicitud.updated_at_utc = _utc_now()
        solicitud.historial.append(
            _nuevo_evento(
                solicitud.solicitud_id,
                estado_anterior,
                EstadoSolicitudEdicion.CONCILIADA,
                "CONCILIAR_EDARSAHUB",
                actor.usuario_id,
                canal,
                solicitud.evidencia_conciliacion_edarsahub,
            )
        )
        notifs = self._construir_notificaciones_servidor(solicitud, evento="CONCILIADA")
        try:
            actualizada = repo.actualizar_con_version(
                solicitud,
                version_esperada=version_esperada,
                notificaciones=notifs,
            )
        except ConflictoConcurrenciaPersistenciaError as exc:
            raise ConflictoConcurrenciaError(exc.codigo, str(exc)) from exc
        return ResultadoOperacionEdicion(solicitud=actualizada, notificaciones=notifs)
