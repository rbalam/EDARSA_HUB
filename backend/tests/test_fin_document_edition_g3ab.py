"""Suite integral G3A-G3B-R2 — FIN_DOCUMENT_EDITION V1.0.

Incluye:
- Los 18 bloques historicos de certificacion (36 casos adaptados sin debilitar controles).
- 17+ pruebas negativas y de seguridad adicionales (hallazgos criticos A-I):
  * Autorizacion SQL ausente / revocada / ajena al documento / version obsoleta
  * Modificacion posterior a autorizacion (ownership, revocacion SQL, cierre tarea, nueva autorizacion)
  * Doble ejecucion concurrente real (threading + reclamo atomico EN_EJECUCION)
  * Caida posterior al efecto externo y recuperacion via reconciliar_ejecucion_interrumpida
  * Prohibicion de reintentos ciegos ante estado DESCONOCIDO
  * Identidad documental cruzada + verificacion de relaciones de entidad
  * Idempotencia entre usuarios (cross-user forbidden) y payload completo
  * Empresa / unidad / sucursal / servidor no autorizados
  * Validacion contable obligatoria determinada en servidor (ignora booleano cliente)
  * Manipulacion de permisos (*_VER prohibido, TES_PAGOS_* sin equivalencia, current_user ignorado)
  * Entorno destino desconocido / separacion no demostrada / Produccion prohibida
  * Adaptador no certificado y MPro deshabilitado operativamente en V1.0
  * Extensibilidad universal sin duplicacion (nuevo ERP/documento/campo en mismo motor)
  * Fail-closed de RepositorioSolicitudesEdicionSQL sin DDL + cero impacto a consultas MPro

Pruebas hermeticas, deterministas, sin LIVE, sin Mongo y sin tocar Produccion.
"""
from __future__ import annotations

import copy
import threading
import time
from datetime import datetime, timezone
from typing import Any, Mapping, Optional, Sequence
from unittest.mock import MagicMock, patch

import pytest

from core.communications import ChannelType, SendMode
from modules.fin_document_edition import (
    AdaptadorMProNoCertificado,
    AdaptadorOrigenNoCertificadoError,
    AdaptadorSoftRestaurantNoCertificado,
    CampoEditableEntradaCompra,
    ConflictoConcurrenciaError,
    ConflictoConcurrenciaPersistenciaError,
    ContextoContableDocumento,
    DestinatarioNotificacion,
    ESTADOS_SOLICITUD_ACTIVOS,
    ErrorDominioEdicion,
    ErrorIdempotenciaError,
    ErrorPoliticaEdicion,
    ErrorReconciliacionEjecucionRequerida,
    EsquemaPersistenciaNoDesplegadoError,
    EstadoSolicitudEdicion,
    EventoHistorialCorreccion,
    EvidenciaReconciliacionOrigen,
    FinDocumentEditionService,
    IdentidadDocumentoCanonico,
    IdentidadDocumentoEntradaCompra,
    IdentidadEntornoDestino,
    PERM_DOC_EDICION_AUTORIZAR,
    PERM_DOC_EDICION_CONCILIAR,
    PERM_DOC_EDICION_EJECUTAR,
    PERM_DOC_EDICION_SOLICITAR,
    PERM_DOC_EDICION_VALIDAR_CONTABILIDAD,
    PERM_DOC_EDICION_VER,
    PersistenciaEdicionNoDisponibleError,
    PoliticaCapacidadEdicion,
    PoliticaPermisosEdicion,
    ReclamoEjecucionAtomico,
    RegistroAdaptadoresOrigen,
    RegistroCapacidadesEdicion,
    RepositorioSolicitudesEdicionSQL,
    ResultadoConsultaOrigen,
    SnapshotAutorizacionSQL,
    SolicitudCorreccionCreate,
    SolicitudCorreccionDocumento,
    ValorOriginalObsoletoError,
    construir_intencion_notificacion,
    construir_registro_capacidades_v1,
    evaluar_frontera_ejecucion_origen,
    proyectar_autorizacion_edicion,
    validar_texto_generico,
)


# ---------------------------------------------------------------------------
# Dobles hermeticos deterministas para pruebas unitarias (NO productivos)
# ---------------------------------------------------------------------------


class _LectorDocumentoMemoria:
    def __init__(self, valores: dict[tuple[Any, ...], str]):
        self.valores = dict(valores)

    def obtener_valor_campo(
        self,
        identidad: IdentidadDocumentoCanonico,
        campo: str | CampoEditableEntradaCompra,
    ) -> Optional[str]:
        campo_code = campo.value if isinstance(campo, CampoEditableEntradaCompra) else str(campo).upper()
        # Soporta clave completa o clave simplificada (doc_id, campo) en pruebas
        if (identidad.clave_compuesta, campo_code) in self.valores:
            return self.valores[(identidad.clave_compuesta, campo_code)]
        return self.valores.get((identidad.documento_id, campo_code))


class _VerificadorRelacionesMemoria:
    def __init__(self, *, relaciones_invalidas: set[tuple[str, str, str, str]] | None = None):
        self._invalidas = relaciones_invalidas or set()

    def verificar_relaciones(self, identidad: IdentidadDocumentoCanonico) -> None:
        key = (
            identidad.empresa_id,
            identidad.unidad_negocio_pk,
            identidad.sucursal_id,
            identidad.servidor_origen_id,
        )
        if key in self._invalidas:
            raise ErrorPoliticaEdicion("RELACION_UNIDAD_SERVIDOR_INVALIDA", str(key))


class _VerificadorContableMemoria:
    def __init__(self, contexto: Optional[ContextoContableDocumento] = None):
        self.contexto = contexto or ContextoContableDocumento(
            periodo_contable_abierto=True,
            impacto_fiscal=False,
            documento_conciliado=False,
            documento_pagado=False,
            tiene_poliza_contable=False,
            cuenta_contable_existe=True,
            cuenta_contable_autorizada=True,
            catalogo_empresa_coincide=True,
            restricciones_financieras=(),
        )

    def obtener_contexto_contable(
        self,
        identidad: IdentidadDocumentoCanonico,
        campo_codigo: str,
        nuevo_valor: str,
    ) -> ContextoContableDocumento:
        del identidad, campo_codigo, nuevo_valor
        return self.contexto


class _ResolverEntornoMemoria:
    def __init__(self, identidad: Optional[IdentidadEntornoDestino] = None):
        self.identidad = identidad

    def resolver_entorno_destino(self) -> IdentidadEntornoDestino:
        if self.identidad is None:
            raise ErrorPoliticaEdicion("ENTORNO_DESTINO_NO_VERIFICADO")
        return self.identidad


def _entorno_desarrollo_verificado() -> IdentidadEntornoDestino:
    return IdentidadEntornoDestino(
        perfil_conexion="development_isolated",
        servidor_sql="SRV-DEV-SQL-01",
        base_datos="EDARSAHUB_DEV",
        entorno_canonico="DESARROLLO",
        es_produccion=False,
        separacion_produccion_verificada=True,
        evidencia_identidad={"servidor_sql": "SRV-DEV-SQL-01", "base_datos": "EDARSAHUB_DEV"},
    )


class _MotorAutorizacionesMemoria:
    def __init__(self):
        self._seq = 100
        self._por_id: dict[int, SnapshotAutorizacionSQL] = {}
        self._activa_por_entidad: dict[tuple[str, str], int] = {}
        self.creadas: list[SnapshotAutorizacionSQL] = []
        self.invalidadas: list[int] = []

    def crear_autorizacion(self, payload) -> SnapshotAutorizacionSQL:
        self._seq += 1
        snap = SnapshotAutorizacionSQL(
            autorizacion_id=self._seq,
            tipo_autorizacion_codigo=payload.tipo_autorizacion_codigo,
            entidad_nombre=payload.entidad_nombre,
            entidad_id=payload.entidad_id,
            empresa_id=payload.empresa_id,
            unidad_negocio_pk=payload.unidad_negocio_pk,
            campo=payload.campo,
            valor_original_autorizado=payload.valor_original,
            nuevo_valor_autorizado=payload.nuevo_valor,
            version_solicitud_autorizada=payload.version_solicitud,
            estatus_canonico="PENDIENTE",
            activo=True,
            revocada=False,
            usuario_solicitante_id=payload.usuario_solicitante_id,
            autorizadores_ids=(),
            nivel_actual=0,
            nivel_final_requerido=1,
            politica_aplicable=payload.tipo_autorizacion_codigo,
            politica_activa=True,
        )
        self._por_id[snap.autorizacion_id] = snap
        self._activa_por_entidad[(snap.entidad_nombre, snap.entidad_id)] = snap.autorizacion_id
        self.creadas.append(snap)
        return snap

    def obtener_autorizacion_vigente(self, solicitud: SolicitudCorreccionDocumento) -> Optional[SnapshotAutorizacionSQL]:
        key = (solicitud.entidad_nombre_canonica, solicitud.entidad_id_canonica)
        aid = self._activa_por_entidad.get(key)
        if aid is None:
            return None
        return self._por_id.get(aid)

    def resolver_autorizacion(
        self,
        *,
        solicitud: SolicitudCorreccionDocumento,
        autorizacion_id: int,
        usuario_autorizador_id: int,
        aprobar: bool,
        comentario: str,
    ) -> SnapshotAutorizacionSQL:
        del solicitud, comentario
        actual = self._por_id[autorizacion_id]
        updated = SnapshotAutorizacionSQL(
            autorizacion_id=actual.autorizacion_id,
            tipo_autorizacion_codigo=actual.tipo_autorizacion_codigo,
            entidad_nombre=actual.entidad_nombre,
            entidad_id=actual.entidad_id,
            empresa_id=actual.empresa_id,
            unidad_negocio_pk=actual.unidad_negocio_pk,
            campo=actual.campo,
            valor_original_autorizado=actual.valor_original_autorizado,
            nuevo_valor_autorizado=actual.nuevo_valor_autorizado,
            version_solicitud_autorizada=actual.version_solicitud_autorizada,
            estatus_canonico="AUTORIZADA" if aprobar else "RECHAZADA",
            activo=actual.activo,
            revocada=not aprobar,
            usuario_solicitante_id=actual.usuario_solicitante_id,
            autorizadores_ids=tuple(sorted(set(actual.autorizadores_ids) | {usuario_autorizador_id})) if aprobar else actual.autorizadores_ids,
            nivel_actual=1 if aprobar else 0,
            nivel_final_requerido=actual.nivel_final_requerido,
            politica_aplicable=actual.politica_aplicable,
            politica_activa=actual.politica_activa,
        )
        self._por_id[autorizacion_id] = updated
        return updated

    def invalidar_autorizacion(self, *, autorizacion_id: int, motivo: str, actor_usuario_id: int) -> None:
        del motivo, actor_usuario_id
        actual = self._por_id.get(autorizacion_id)
        if actual is None:
            return
        rev = SnapshotAutorizacionSQL(
            autorizacion_id=actual.autorizacion_id,
            tipo_autorizacion_codigo=actual.tipo_autorizacion_codigo,
            entidad_nombre=actual.entidad_nombre,
            entidad_id=actual.entidad_id,
            empresa_id=actual.empresa_id,
            unidad_negocio_pk=actual.unidad_negocio_pk,
            campo=actual.campo,
            valor_original_autorizado=actual.valor_original_autorizado,
            nuevo_valor_autorizado=actual.nuevo_valor_autorizado,
            version_solicitud_autorizada=actual.version_solicitud_autorizada,
            estatus_canonico="REVOCADA",
            activo=False,
            revocada=True,
            usuario_solicitante_id=actual.usuario_solicitante_id,
            autorizadores_ids=actual.autorizadores_ids,
            nivel_actual=actual.nivel_actual,
            nivel_final_requerido=actual.nivel_final_requerido,
            politica_aplicable=actual.politica_aplicable,
            politica_activa=actual.politica_activa,
        )
        self._por_id[autorizacion_id] = rev
        self.invalidadas.append(autorizacion_id)

    def sustituir_snapshot_para_prueba(self, solicitud: SolicitudCorreccionDocumento, snap: Optional[SnapshotAutorizacionSQL]) -> None:
        key = (solicitud.entidad_nombre_canonica, solicitud.entidad_id_canonica)
        if snap is None:
            self._activa_por_entidad.pop(key, None)
            return
        self._por_id[snap.autorizacion_id] = snap
        self._activa_por_entidad[key] = snap.autorizacion_id


class _DestinatariosServidorMemoria:
    def __init__(self, mapa: Optional[dict[str, list[DestinatarioNotificacion]]] = None):
        self._mapa = mapa or {}

    def resolver_destinatarios(self, solicitud: SolicitudCorreccionDocumento, *, evento: str):
        del solicitud
        return list(self._mapa.get(evento, []))


class _RepositorioTransaccionalMemoria:
    """Doble atomico con threading.Lock para simular UPDLOCK/HOLDLOCK de SQL Server."""

    def __init__(
        self,
        *,
        fallar_en_guardar: bool = False,
        fallar_en_actualizar: bool = False,
        fallar_en_finalizar_ejecucion: bool = False,
    ):
        self._lock = threading.Lock()
        self._por_id: dict[str, SolicitudCorreccionDocumento] = {}
        self._por_idem: dict[str, str] = {}
        self._intentos: dict[str, str] = {}  # idempotency_key_externa -> estado
        self.fallar_en_guardar = fallar_en_guardar
        self.fallar_en_actualizar = fallar_en_actualizar
        self.fallar_en_finalizar_ejecucion = fallar_en_finalizar_ejecucion
        self.tareas_emitidas = []
        self.tareas_cerradas = []
        self.notificaciones_emitidas = []

    def obtener_por_id(self, solicitud_id: str) -> Optional[SolicitudCorreccionDocumento]:
        with self._lock:
            item = self._por_id.get(solicitud_id)
            return copy.deepcopy(item) if item else None

    def obtener_por_idempotency_key(self, idempotency_key: str) -> Optional[SolicitudCorreccionDocumento]:
        with self._lock:
            sid = self._por_idem.get(idempotency_key)
            item = self._por_id.get(sid) if sid else None
            return copy.deepcopy(item) if item else None

    def existe_solicitud_activa(
        self,
        identidad: IdentidadDocumentoCanonico,
        campo_codigo: str,
        *,
        excluir_solicitud_id: Optional[str] = None,
    ) -> bool:
        with self._lock:
            clave = identidad.clave_compuesta
            code = str(campo_codigo).strip().upper()
            for s in self._por_id.values():
                if excluir_solicitud_id and s.solicitud_id == excluir_solicitud_id:
                    continue
                if (
                    s.identidad_documento.clave_compuesta == clave
                    and s.campo_codigo == code
                    and s.estado in ESTADOS_SOLICITUD_ACTIVOS
                ):
                    return True
            return False

    def guardar_nueva(self, solicitud, *, tarea_payload, notificaciones):
        with self._lock:
            if self.fallar_en_guardar:
                raise RuntimeError("SQL_WRITE_FAILED_ROLLBACK")
            snap = copy.deepcopy(solicitud)
            self._por_id[snap.solicitud_id] = snap
            self._por_idem[snap.idempotency_key] = snap.solicitud_id
            if tarea_payload:
                self.tareas_emitidas.append(tarea_payload)
            self.notificaciones_emitidas.extend(notificaciones)
            return copy.deepcopy(snap)

    def actualizar_con_version(
        self,
        solicitud,
        *,
        version_esperada,
        tarea_payload=None,
        tarea_cierre_payload=None,
        notificaciones=(),
    ):
        with self._lock:
            actual = self._por_id.get(solicitud.solicitud_id)
            if actual is None or actual.version != version_esperada:
                raise ConflictoConcurrenciaPersistenciaError("CONCURRENCY_LOCK_CONFLICT")
            if self.fallar_en_actualizar:
                raise RuntimeError("SQL_UPDATE_FAILED_ROLLBACK")
            snap = copy.deepcopy(solicitud)
            self._por_id[snap.solicitud_id] = snap
            if tarea_cierre_payload:
                self.tareas_cerradas.append(tarea_cierre_payload)
            if tarea_payload:
                self.tareas_emitidas.append(tarea_payload)
            self.notificaciones_emitidas.extend(notificaciones)
            return copy.deepcopy(snap)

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
        with self._lock:
            actual = self._por_id.get(solicitud_id)
            if actual is None:
                raise ConflictoConcurrenciaPersistenciaError("SOLICITUD_NO_ENCONTRADA", solicitud_id)
            if actual.version != version_esperada:
                raise ConflictoConcurrenciaPersistenciaError("VERSION_CONCURRENCIA_DESACTUALIZADA")
            if actual.estado != EstadoSolicitudEdicion.PENDIENTE_EJECUCION:
                raise ConflictoConcurrenciaPersistenciaError("EJECUCION_CONCURRENTE_O_ESTADO_INVALIDO")
            if self._intentos.get(idempotency_key_externa) in {"EN_EJECUCION", "COMPLETADO", "PENDIENTE_RECONCILIACION_ORIGEN"}:
                raise ConflictoConcurrenciaPersistenciaError("RECLAMO_EJECUCION_DUPLICADO_O_PENDIENTE_RECONCILIACION")

            now = datetime.now(timezone.utc)
            actual.estado = EstadoSolicitudEdicion.EN_EJECUCION
            actual.version += 1
            actual.ejecutor_usuario_id = ejecutor_usuario_id
            actual.updated_at_utc = now
            claim = ReclamoEjecucionAtomico(
                claim_id=f"CLM-{actual.version}",
                solicitud_id=solicitud_id,
                version_reclamada=actual.version,
                ejecutor_usuario_id=ejecutor_usuario_id,
                autorizacion_canonica_id=autorizacion_canonica_id,
                idempotency_key_externa=idempotency_key_externa,
                adquirido_at_utc=now,
            )
            actual.reclamo_ejecucion_activo = claim
            actual.historial.append(
                EventoHistorialCorreccion(
                    evento_id=f"EV-CLAIM-{actual.version}",
                    solicitud_id=solicitud_id,
                    estado_anterior=EstadoSolicitudEdicion.PENDIENTE_EJECUCION.value,
                    estado_nuevo=EstadoSolicitudEdicion.EN_EJECUCION.value,
                    accion="ADQUIRIR_RECLAMO_EJECUCION",
                    actor_usuario_id=ejecutor_usuario_id,
                    canal=canal,
                    timestamp_utc=now,
                    detalle={"claim_id": claim.claim_id},
                )
            )
            self._intentos[idempotency_key_externa] = "EN_EJECUCION"
            return copy.deepcopy(actual), claim

    def finalizar_ejecucion_exitosa(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        claim: ReclamoEjecucionAtomico,
        evidencia_origen: Mapping[str, Any],
        canal: str,
        notificaciones: Sequence = (),
    ) -> SolicitudCorreccionDocumento:
        del canal
        with self._lock:
            if self.fallar_en_finalizar_ejecucion:
                raise RuntimeError("SQL_POST_EXECUTION_CRASH")
            actual = self._por_id.get(solicitud.solicitud_id)
            if actual is None or actual.version != claim.version_reclamada:
                raise ConflictoConcurrenciaPersistenciaError("CONCURRENCY_LOCK_CONFLICT")
            snap = copy.deepcopy(solicitud)
            snap.evidencia_ejecucion_origen = dict(evidencia_origen)
            snap.reclamo_ejecucion_activo = None
            self._por_id[snap.solicitud_id] = snap
            self._intentos[claim.idempotency_key_externa] = "COMPLETADO"
            self.notificaciones_emitidas.extend(notificaciones)
            return copy.deepcopy(snap)

    def marcar_pendiente_reconciliacion(
        self,
        solicitud_id: str,
        *,
        claim: ReclamoEjecucionAtomico,
        motivo: str,
        actor_usuario_id: int,
        canal: str,
    ) -> SolicitudCorreccionDocumento:
        with self._lock:
            actual = self._por_id[solicitud_id]
            now = datetime.now(timezone.utc)
            ant = actual.estado
            actual.estado = EstadoSolicitudEdicion.PENDIENTE_RECONCILIACION_ORIGEN
            actual.version += 1
            actual.updated_at_utc = now
            actual.reclamo_ejecucion_activo = claim
            actual.historial.append(
                EventoHistorialCorreccion(
                    evento_id=f"EV-RECON-{actual.version}",
                    solicitud_id=solicitud_id,
                    estado_anterior=ant.value,
                    estado_nuevo=actual.estado.value,
                    accion="MARCAR_PENDIENTE_RECONCILIACION",
                    actor_usuario_id=actor_usuario_id,
                    canal=canal,
                    timestamp_utc=now,
                    detalle={"motivo": motivo},
                )
            )
            self._intentos[claim.idempotency_key_externa] = "PENDIENTE_RECONCILIACION_ORIGEN"
            return copy.deepcopy(actual)

    def marcar_error_ejecucion_sin_efecto(
        self,
        solicitud_id: str,
        *,
        claim: ReclamoEjecucionAtomico,
        motivo: str,
        actor_usuario_id: int,
        canal: str,
    ) -> SolicitudCorreccionDocumento:
        with self._lock:
            actual = self._por_id[solicitud_id]
            now = datetime.now(timezone.utc)
            ant = actual.estado
            actual.estado = EstadoSolicitudEdicion.ERROR_EJECUCION
            actual.version += 1
            actual.updated_at_utc = now
            actual.reclamo_ejecucion_activo = None
            actual.historial.append(
                EventoHistorialCorreccion(
                    evento_id=f"EV-ERR-{actual.version}",
                    solicitud_id=solicitud_id,
                    estado_anterior=ant.value,
                    estado_nuevo=actual.estado.value,
                    accion="CONFIRMAR_NO_EJECUTADO_EN_ORIGEN",
                    actor_usuario_id=actor_usuario_id,
                    canal=canal,
                    timestamp_utc=now,
                    detalle={"motivo": motivo},
                )
            )
            self._intentos[claim.idempotency_key_externa] = "FALLIDO_SIN_EFECTO"
            return copy.deepcopy(actual)


class _AdaptadorCertificadoFalso:
    def __init__(
        self,
        *,
        sistema: str = "SOFTRESTAURANT",
        verificado: bool = True,
        delay_sec: float = 0.0,
        lookup_forzado: Optional[ResultadoConsultaOrigen] = None,
    ):
        self._sistema = sistema
        self._verificado = verificado
        self._delay_sec = delay_sec
        self._lookup_forzado = lookup_forzado
        self._lock = threading.Lock()
        self.ejecuciones_count = 0
        self.claves_ejecutadas: dict[str, dict[str, Any]] = {}

    @property
    def sistema_origen(self) -> str:
        return self._sistema

    @property
    def certificado(self) -> bool:
        return True

    def consultar_estado_ejecucion(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        idempotency_key_externa: str,
    ) -> EvidenciaReconciliacionOrigen:
        del solicitud
        if self._lookup_forzado is not None:
            return EvidenciaReconciliacionOrigen(
                idempotency_key_externa=idempotency_key_externa,
                resultado=self._lookup_forzado,
                autoritativo=(self._lookup_forzado != ResultadoConsultaOrigen.DESCONOCIDO),
                referencia_externa="EXT-FORCED" if self._lookup_forzado == ResultadoConsultaOrigen.EJECUTADO_CONFIRMADO else None,
            )
        with self._lock:
            if idempotency_key_externa in self.claves_ejecutadas:
                return EvidenciaReconciliacionOrigen(
                    idempotency_key_externa=idempotency_key_externa,
                    resultado=ResultadoConsultaOrigen.EJECUTADO_CONFIRMADO,
                    autoritativo=True,
                    referencia_externa=f"EXT-{idempotency_key_externa}",
                    detalle=self.claves_ejecutadas[idempotency_key_externa],
                )
            return EvidenciaReconciliacionOrigen(
                idempotency_key_externa=idempotency_key_externa,
                resultado=ResultadoConsultaOrigen.CONFIRMADO_NO_EJECUTADO,
                autoritativo=True,
            )

    def ejecutar_y_verificar_correccion(
        self,
        solicitud: SolicitudCorreccionDocumento,
        *,
        idempotency_key_externa: str = "",
    ) -> Mapping[str, Any]:
        if self._delay_sec > 0:
            time.sleep(self._delay_sec)
        with self._lock:
            self.ejecuciones_count += 1
            ev = {
                "verificado_en_origen": self._verificado,
                "documento_id": solicitud.identidad_documento.documento_id,
                "campo": solicitud.campo_codigo,
                "nuevo_valor": solicitud.nuevo_valor,
                "idempotency_key_externa": idempotency_key_externa,
            }
            if idempotency_key_externa and self._verificado:
                self.claves_ejecutadas[idempotency_key_externa] = ev
            return ev


def _identidad(
    *,
    sistema: str = "SOFTRESTAURANT",
    tipo: str = "ENTRADA_COMPRA",
    empresa_id: str = "EMP-01",
    unidad_pk: str = "UNI-ESTELAR",
    sucursal_id: str = "SUC-01",
    servidor_id: str = "SRV-SR-01",
    almacen_id: Optional[str] = "ALM-CENTRAL",
    doc_id: str = "SR-COMP-1001",
    proveedor_id: Optional[str] = "PROV-99",
) -> IdentidadDocumentoCanonico:
    return IdentidadDocumentoCanonico(
        empresa_id=empresa_id,
        unidad_negocio_pk=unidad_pk,
        sucursal_id=sucursal_id,
        servidor_origen_id=servidor_id,
        almacen_id=almacen_id,
        sistema_origen=sistema,
        tipo_documento=tipo,
        documento_id=doc_id,
        folio_actual="FAC-0001",
        proveedor_id=proveedor_id,
    )


def _perm_resolver(permisos_por_usuario: dict[int, set[str]], *, restriccion: bool = True):
    def _resolve(uid: int, code: str):
        if code in permisos_por_usuario.get(uid, set()):
            return {"permitido": True, "restriccion_sucursal": restriccion}
        return None

    return _resolve


def _scope_resolver(alcances: dict[int, dict[str, Any]]):
    def _resolve(uid: int):
        return alcances.get(
            uid,
            {"acceso_global": False, "empresas": [], "unidades": [], "sucursales": [], "servidores": []},
        )

    return _resolve


def _make_service(
    *,
    valores: Optional[dict[tuple[Any, ...], str]] = None,
    repo: Optional[_RepositorioTransaccionalMemoria] = None,
    motor_aut: Optional[_MotorAutorizacionesMemoria] = None,
    verif_rel: Optional[_VerificadorRelacionesMemoria] = None,
    verif_cont: Optional[_VerificadorContableMemoria] = None,
    entorno_identidad: Optional[IdentidadEntornoDestino] = None,
    sin_resolver_entorno: bool = False,
    entorno_raw: Optional[str] = None,
    adaptador=None,
    registro_capacidades: Optional[RegistroCapacidadesEdicion] = None,
    perms_extra: Optional[dict[int, set[str]]] = None,
    alcances_extra: Optional[dict[int, dict[str, Any]]] = None,
    destinatarios_resolver=None,
):
    repo = repo if repo is not None else _RepositorioTransaccionalMemoria()
    motor_aut = motor_aut if motor_aut is not None else _MotorAutorizacionesMemoria()
    verif_rel = verif_rel if verif_rel is not None else _VerificadorRelacionesMemoria()
    verif_cont = verif_cont if verif_cont is not None else _VerificadorContableMemoria()
    resolver_ent = None if sin_resolver_entorno else _ResolverEntornoMemoria(entorno_identidad or _entorno_desarrollo_verificado())
    lector = _LectorDocumentoMemoria(
        valores
        if valores is not None
        else {
            ("SR-COMP-1001", "FOLIO_FACTURA"): "FAC-0001",
            ("SR-COMP-1001", "OBSERVACIONES"): "Recepcion parcial",
            ("SR-COMP-1001", "FECHA_DOCUMENTO"): "2026-11-28",
            ("SR-COMP-1001", "FECHA_VENCIMIENTO"): "2026-12-28",
            ("SR-COMP-1001", "CUENTA_CONTABLE"): "5101-001",
        }
    )
    perms = {
        10: {PERM_DOC_EDICION_SOLICITAR, PERM_DOC_EDICION_VER},
        11: {PERM_DOC_EDICION_SOLICITAR, PERM_DOC_EDICION_VER},
        20: {PERM_DOC_EDICION_AUTORIZAR, PERM_DOC_EDICION_VER},
        25: {PERM_DOC_EDICION_VALIDAR_CONTABILIDAD, PERM_DOC_EDICION_VER},
        30: {PERM_DOC_EDICION_EJECUTAR, PERM_DOC_EDICION_CONCILIAR, PERM_DOC_EDICION_VER},
        31: {PERM_DOC_EDICION_EJECUTAR, PERM_DOC_EDICION_CONCILIAR, PERM_DOC_EDICION_VER},
        99: set(),
    }
    if perms_extra:
        perms.update(perms_extra)
    base_scope = {
        "acceso_global": False,
        "empresas": ["EMP-01"],
        "unidades": ["UNI-ESTELAR"],
        "sucursales": ["SUC-01"],
        "servidores": ["SRV-SR-01"],
    }
    alcances = {uid: dict(base_scope) for uid in perms}
    if alcances_extra:
        alcances.update(alcances_extra)

    svc = FinDocumentEditionService(
        repositorio=repo,
        lector_documento=lector,
        motor_autorizaciones=motor_aut,
        verificador_relaciones=verif_rel,
        verificador_contable=verif_cont,
        resolver_entorno=resolver_ent,
        registro_capacidades=registro_capacidades,
        adaptador_origen=adaptador,
        destinatarios_resolver=destinatarios_resolver,
        permission_resolver=_perm_resolver(perms),
        scope_resolver=_scope_resolver(alcances),
        entorno_destino=entorno_raw,
    )
    return svc, repo, lector, motor_aut


# ===========================================================================
# BLOQUES HISTORICOS 1 A 18 (36 casos adaptados sin debilitar controles)
# ===========================================================================


# 1. Los cinco campos permitidos
@pytest.mark.parametrize(
    "campo,orig,nuevo,espera_contab",
    [
        ("FOLIO_FACTURA", "FAC-0001", "FAC-0099", False),
        ("OBSERVACIONES", "Recepcion parcial", "Recepcion completa verificada", False),
        ("FECHA_DOCUMENTO", "2026-11-28", "2026-11-29", False),
        ("FECHA_VENCIMIENTO", "2026-12-28", "2026-12-30", False),
        ("CUENTA_CONTABLE", "5101-001", "5101-002", True),
    ],
)
def test_01_cinco_campos_permitidos(campo, orig, nuevo, espera_contab):
    svc, repo, _, motor_aut = _make_service()
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo=campo,
        valor_original_esperado=orig,
        nuevo_valor=nuevo,
        motivo="Correccion documentada con soporte fiscal",
        idempotency_key=f"IDEM-FIELD-{campo}-0001",
    )
    res = svc.crear_solicitud(req, {"UsuarioID": 10})
    assert res.solicitud.campo_codigo == campo
    assert res.solicitud.estado == EstadoSolicitudEdicion.PENDIENTE_AUTORIZACION
    assert res.solicitud.requiere_validacion_contabilidad is espera_contab
    assert res.autorizacion_payload is not None
    assert res.autorizacion_payload.entidad_nombre == "Compras_Recepciones"
    assert res.autorizacion_snapshot is not None
    assert res.solicitud.autorizacion_canonica_id == str(res.autorizacion_snapshot.autorizacion_id)
    assert res.tarea_payload is not None
    assert res.tarea_payload.origen_modulo == "FIN_DOCUMENT_EDITION"
    assert len(motor_aut.creadas) == 1
    assert len(repo.tareas_emitidas) == 1


# 2. Rechazo de campos no autorizados
@pytest.mark.parametrize("campo_prohibido", ["COSTO", "CANTIDAD", "PROVEEDOR", "IMPUESTO", "PAGO", "SUBTOTAL", "TOTAL"])
def test_02_rechazo_campos_no_autorizados(campo_prohibido):
    svc, _, _, _ = _make_service()
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo=campo_prohibido,
        valor_original_esperado="100",
        nuevo_valor="200",
        motivo="Intento no autorizado",
        idempotency_key=f"IDEM-BADFIELD-{campo_prohibido}",
    )
    with pytest.raises(ErrorPoliticaEdicion) as exc:
        svc.crear_solicitud(req, {"UsuarioID": 10})
    assert exc.value.codigo == "CAMPO_NO_AUTORIZADO"


# 3. Rechazo de documentos diferentes de entradas por compras SoftRestaurant
@pytest.mark.parametrize(
    "tipo_prohibido",
    ["ORDEN_COMPRA", "PEDIDO", "REQUISICION", "TRASPASO", "INVENTARIO_FISICO", "SALIDA_ALMACEN", "NOTA_CREDITO", "PAGO"],
)
def test_03_rechazo_tipos_documento_distintos(tipo_prohibido):
    svc, _, _, _ = _make_service()
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(tipo=tipo_prohibido),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Documento fuera de alcance",
        idempotency_key=f"IDEM-BADTYPE-{tipo_prohibido}",
    )
    with pytest.raises(ErrorPoliticaEdicion) as exc:
        svc.crear_solicitud(req, {"UsuarioID": 10})
    assert exc.value.codigo == "TIPO_DOCUMENTO_NO_AUTORIZADO"


# 4. Rechazo de documentos MPro (politica V1.0 deshabilitada, sin hardcode permanente)
def test_04_rechazo_documentos_mpro():
    svc, _, _, _ = _make_service()
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(sistema="MPRO"),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Documento MPro prohibido en V1.0",
        idempotency_key="IDEM-MPRO-0001",
    )
    with pytest.raises(ErrorPoliticaEdicion) as exc:
        svc.crear_solicitud(req, {"UsuarioID": 10})
    assert exc.value.codigo == "DOCUMENTO_MPRO_PROHIBIDO"


# 5. Rechazo de usuarios sin permisos
def test_05_rechazo_usuario_sin_permisos():
    svc, _, _, _ = _make_service()
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Usuario sin permiso RBAC",
        idempotency_key="IDEM-NOPERM-0001",
    )
    with pytest.raises(ErrorPoliticaEdicion) as exc:
        svc.crear_solicitud(req, {"UsuarioID": 99})
    assert exc.value.codigo == "PERMISO_DENEGADO"


# 6. Aislamiento por empresa, unidad, sucursal y servidor
@pytest.mark.parametrize(
    "kwargs,expected_code",
    [
        ({"empresa_id": "EMP-AJENA"}, "EMPRESA_FUERA_DE_ALCANCE"),
        ({"unidad_pk": "UNI-AJENA"}, "UNIDAD_NEGOCIO_FUERA_DE_ALCANCE"),
        ({"sucursal_id": "SUC-AJENA"}, "SUCURSAL_FUERA_DE_ALCANCE"),
        ({"servidor_id": "SRV-AJENO"}, "SERVIDOR_FUERA_DE_ALCANCE"),
    ],
)
def test_06_aislamiento_empresa_unidad_sucursal_servidor(kwargs, expected_code):
    svc, _, _, _ = _make_service()
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(**kwargs),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Acceso fuera de alcance",
        idempotency_key=f"IDEM-SCOPE-{expected_code}",
    )
    with pytest.raises(ErrorPoliticaEdicion) as exc:
        svc.crear_solicitud(req, {"UsuarioID": 10})
    assert exc.value.codigo == expected_code


# 7. Prevencion de autoautorizacion
def test_07_prevencion_autoautorizacion():
    svc, _, _, _ = _make_service(
        perms_extra={10: {PERM_DOC_EDICION_SOLICITAR, PERM_DOC_EDICION_AUTORIZAR}},
    )
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Prueba autoautorizacion",
        idempotency_key="IDEM-SELF-0001",
    )
    creada = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    with pytest.raises(ErrorPoliticaEdicion) as exc:
        svc.resolver_autorizacion(creada.solicitud_id, {"UsuarioID": 10}, aprobar=True, version_esperada=1)
    assert exc.value.codigo == "AUTOAUTORIZACION_PROHIBIDA"


# 8. Segregacion solicitante / autorizador / ejecutor
def test_08_segregacion_solicitante_autorizador_ejecutor():
    svc, _, _, _ = _make_service(
        adaptador=_AdaptadorCertificadoFalso(),
        perms_extra={
            10: {PERM_DOC_EDICION_SOLICITAR, PERM_DOC_EDICION_EJECUTAR},
            20: {PERM_DOC_EDICION_AUTORIZAR, PERM_DOC_EDICION_EJECUTAR},
            30: {PERM_DOC_EDICION_EJECUTAR},
        },
    )
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Prueba SoD completa",
        idempotency_key="IDEM-SOD-0001",
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1).solicitud

    with pytest.raises(ErrorPoliticaEdicion) as exc1:
        svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": 10}, version_esperada=2)
    assert exc1.value.codigo == "SEGREGACION_SOLICITANTE_EJECUTOR_VIOLADA"

    with pytest.raises(ErrorPoliticaEdicion) as exc2:
        svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": 20}, version_esperada=2)
    assert exc2.value.codigo == "SEGREGACION_AUTORIZADOR_EJECUTOR_VIOLADA"

    s3 = svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": 30}, version_esperada=2).solicitud
    assert s3.estado == EstadoSolicitudEdicion.PENDIENTE_SINCRONIZACION
    assert s3.ejecutor_usuario_id == 30


# 9. Modificacion tras autorizacion invalida SQL + sello + cierra tarea + crea nueva autorizacion
def test_09_modificacion_invalida_autorizacion():
    svc, repo, _, motor_aut = _make_service(adaptador=_AdaptadorCertificadoFalso())
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Correccion folio",
        idempotency_key="IDEM-TAMPER-0001",
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    aut_original_id = s1.autorizacion_canonica_id
    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1).solicitud
    assert s2.sello_valores_autorizados is not None

    res_mod = svc.modificar_nuevo_valor(
        s2.solicitud_id,
        {"UsuarioID": 10},
        nuevo_valor="FAC-9999",
        motivo_cambio="Cambio de folio tras autorizacion",
        version_esperada=2,
    )
    s3 = res_mod.solicitud
    assert s3.estado == EstadoSolicitudEdicion.PENDIENTE_AUTORIZACION
    assert s3.sello_valores_autorizados is None
    assert aut_original_id in s3.autorizaciones_invalidadas_ids
    assert int(aut_original_id) in motor_aut.invalidadas
    assert s3.autorizacion_canonica_id != aut_original_id
    assert res_mod.tarea_cierre_payload is not None
    assert res_mod.tarea_cierre_payload.accion_tarea == "REVOCAR"
    assert len(repo.tareas_cerradas) == 1

    with pytest.raises(ErrorPoliticaEdicion) as exc:
        svc.ejecutar_correccion(s3.solicitud_id, {"UsuarioID": 30}, version_esperada=3)
    assert exc.value.codigo == "SOLICITUD_NO_LISTA_PARA_EJECUCION"


# 10. Idempotencia exacta y conflicto de payload
def test_10_idempotencia_exacta_y_conflicto():
    svc, _, _, _ = _make_service()
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Idempotencia verificada",
        idempotency_key="IDEM-EXACT-0001",
    )
    r1 = svc.crear_solicitud(req, {"UsuarioID": 10})
    r2 = svc.crear_solicitud(req, {"UsuarioID": 10})
    assert r2.idempotente_reutilizada is True
    assert r2.solicitud.solicitud_id == r1.solicitud.solicitud_id

    req_conflicto = req.model_copy(update={"nuevo_valor": "FAC-7777"})
    with pytest.raises(ErrorIdempotenciaError) as exc:
        svc.crear_solicitud(req_conflicto, {"UsuarioID": 10})
    assert exc.value.codigo == "IDEMPOTENCY_PAYLOAD_CONFLICT"


# 11. Solicitudes concurrentes y version optimista
def test_11_solicitudes_concurrentes_y_version_optimista():
    svc, _, _, _ = _make_service()
    req1 = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Primera solicitud",
        idempotency_key="IDEM-CONC-0001",
    )
    s1 = svc.crear_solicitud(req1, {"UsuarioID": 10}).solicitud

    req2 = req1.model_copy(update={"idempotency_key": "IDEM-CONC-0002", "nuevo_valor": "FAC-0003"})
    with pytest.raises(ConflictoConcurrenciaError) as exc:
        svc.crear_solicitud(req2, {"UsuarioID": 10})
    assert exc.value.codigo == "CONFLICTO_CONCURRENCIA_DOCUMENTO"

    with pytest.raises(ConflictoConcurrenciaError) as exc_ver:
        svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=99)
    assert exc_ver.value.codigo == "VERSION_CONCURRENCIA_DESACTUALIZADA"


# 12. Deteccion de valores originales obsoletos
def test_12_deteccion_valor_original_obsoleto():
    svc, _, _, _ = _make_service(valores={("SR-COMP-1001", "FOLIO_FACTURA"): "FAC-REAL-ACTUAL"})
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-VIEJO",
        nuevo_valor="FAC-NUEVO",
        motivo="Valor original ya cambio en BD",
        idempotency_key="IDEM-STALE-0001",
    )
    with pytest.raises(ValorOriginalObsoletoError) as exc:
        svc.crear_solicitud(req, {"UsuarioID": 10})
    assert exc.value.codigo == "VALOR_ORIGINAL_OBSOLETO"


# 13 & 14. Transiciones validas, ciclo completo hasta CONCILIADA, historial y multicanal
def test_13_14_transiciones_historial_conciliacion_y_multicanal():
    dests = _DestinatariosServidorMemoria({
        "SOLICITUD_REGISTRADA": [
            DestinatarioNotificacion(10, "SOLICITANTE", ChannelType.EMAIL),
            DestinatarioNotificacion(20, "TESORERIA", ChannelType.WHATSAPP),
        ]
    })
    svc, _, lector, _ = _make_service(
        adaptador=_AdaptadorCertificadoFalso(),
        destinatarios_resolver=dests,
    )
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="CUENTA_CONTABLE",
        valor_original_esperado="5101-001",
        nuevo_valor="5101-009",
        motivo="Reclasificacion contable autorizada",
        idempotency_key="IDEM-FULL-0001",
        requiere_validacion_contabilidad=False,  # Cliente intenta omitir; servidor impone True
    )
    res1 = svc.crear_solicitud(req, {"UsuarioID": 10})
    s1 = res1.solicitud
    assert s1.estado == EstadoSolicitudEdicion.PENDIENTE_AUTORIZACION
    assert s1.requiere_validacion_contabilidad is True
    assert len(res1.notificaciones) == 2

    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1, canal="WHATSAPP").solicitud
    assert s2.estado == EstadoSolicitudEdicion.AUTORIZADA

    with pytest.raises(ErrorPoliticaEdicion) as exc_dup:
        svc.resolver_autorizacion(s2.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=2, canal="WEB")
    assert exc_dup.value.codigo == "AUTORIZACION_DUPLICADA_BLOQUEADA"

    s3 = svc.resolver_autorizacion(
        s2.solicitud_id, {"UsuarioID": 25}, aprobar=True, version_esperada=2, es_validacion_contabilidad=True, canal="EMAIL"
    ).solicitud
    assert s3.estado == EstadoSolicitudEdicion.PENDIENTE_EJECUCION

    s4 = svc.ejecutar_correccion(s3.solicitud_id, {"UsuarioID": 30}, version_esperada=3, canal="WEB").solicitud
    assert s4.estado == EstadoSolicitudEdicion.PENDIENTE_SINCRONIZACION
    assert s4.version == 5  # +1 reclamo EN_EJECUCION, +1 cierre PENDIENTE_SINCRONIZACION

    with pytest.raises(ErrorPoliticaEdicion) as exc_conc:
        svc.registrar_conciliacion(s4.solicitud_id, {"UsuarioID": 30}, version_esperada=5)
    assert exc_conc.value.codigo == "CONCILIACION_NO_VERIFICADA"

    lector.valores[("SR-COMP-1001", "CUENTA_CONTABLE")] = "5101-009"
    s5 = svc.registrar_conciliacion(s4.solicitud_id, {"UsuarioID": 30}, version_esperada=5).solicitud
    assert s5.estado == EstadoSolicitudEdicion.CONCILIADA
    assert [ev.accion for ev in s5.historial] == [
        "CREAR_SOLICITUD",
        "AUTORIZAR",
        "VALIDAR_CONTABILIDAD",
        "ADQUIRIR_RECLAMO_EJECUCION",
        "EJECUTAR_Y_VERIFICAR_ORIGEN",
        "ENVIAR_A_CONCILIACION",
        "CONCILIAR_EDARSAHUB",
    ]


# 15. Rollback ante errores de persistencia (e invalidacion compensatoria de autorizacion SQL)
def test_15_rollback_ante_errores():
    repo = _RepositorioTransaccionalMemoria(fallar_en_guardar=True)
    svc, _, _, motor_aut = _make_service(repo=repo)
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Falla SQL debe hacer rollback",
        idempotency_key="IDEM-ROLLBACK-0001",
    )
    with pytest.raises(RuntimeError, match="SQL_WRITE_FAILED_ROLLBACK"):
        svc.crear_solicitud(req, {"UsuarioID": 10})
    assert repo.obtener_por_idempotency_key("IDEM-ROLLBACK-0001") is None
    assert repo.tareas_emitidas == []
    assert len(motor_aut.invalidadas) == 1


# 16. No ejecucion si falta adaptador certificado BD SDK (fail-closed)
def test_16_no_ejecucion_sin_adaptador_certificado():
    svc, _, _, _ = _make_service(adaptador=AdaptadorSoftRestaurantNoCertificado())
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Sin adaptador BD SDK",
        idempotency_key="IDEM-NOADAPTER-0001",
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1).solicitud
    with pytest.raises(AdaptadorOrigenNoCertificadoError, match="BD_SDK_ADAPTER_NOT_CERTIFIED"):
        svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": 30}, version_esperada=2)


# 17. Prohibicion absoluta de escrituras en Produccion
def test_17_prohibicion_produccion():
    dec = evaluar_frontera_ejecucion_origen(
        adaptador_certificado_disponible=True,
        autorizacion_vigente=True,
        permiso_ejecutor=True,
        entorno_destino="ENTORNO_PRODUCCION",
    )
    assert dec.permitido is False
    assert dec.codigo == "PRODUCCION_PROHIBIDA"

    prod_env = IdentidadEntornoDestino(
        perfil_conexion="prod_sql",
        servidor_sql="SRV-PROD-01",
        base_datos="EDARSAHUB",
        entorno_canonico="PRODUCCION",
        es_produccion=True,
        separacion_produccion_verificada=False,
        evidencia_identidad={"servidor_sql": "SRV-PROD-01"},
    )
    svc, _, _, _ = _make_service(adaptador=_AdaptadorCertificadoFalso(), entorno_identidad=prod_env)
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Bloqueo produccion",
        idempotency_key="IDEM-PROD-0001",
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1).solicitud
    with pytest.raises(ErrorPoliticaEdicion) as exc:
        svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": 30}, version_esperada=2)
    assert exc.value.codigo == "PRODUCCION_PROHIBIDA"


# 18. Fail-closed sin persistencia + proyeccion Usuario_Autorizaciones + URL segura notificaciones
def test_18_contratos_canonicos_fail_closed_y_sin_regresiones():
    svc_sin_repo = FinDocumentEditionService(repositorio=None, lector_documento=None)
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Sin persistencia SQL",
        idempotency_key="IDEM-NOREPO-0001",
    )
    with pytest.raises(PersistenciaEdicionNoDisponibleError):
        svc_sin_repo.crear_solicitud(req, {"UsuarioID": 10})

    proy = proyectar_autorizacion_edicion(
        {
            "AutorizacionID": 501,
            "EntidadNombre": "Compras_Recepciones",
            "EntidadID": "SR-COMP-1001:FDE-1",
            "Activo": 1,
            "EstatusAutorizacion": "AUTORIZADA",
        },
        entidad_id_esperada="SR-COMP-1001:FDE-1",
    )
    assert proy.aprobada is True and proy.autorizacion_id == "501"

    svc, _, _, _ = _make_service()
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    notif = construir_intencion_notificacion(
        s1,
        evento="SOLICITUD_REGISTRADA",
        canal=ChannelType.WHATSAPP,
        destinatario_usuario_id=20,
        rol_destinatario="TESORERIA",
        origen_https_permitido="https://edarsahub.edarsa.com.mx",
        url_expediente=f"https://edarsahub.edarsa.com.mx/compras/edicion-documentos/{s1.solicitud_id}",
        modo_envio=SendMode.REAL,
    )
    assert notif.canal == "whatsapp"
    assert notif.url_segura_edarsahub.startswith("https://edarsahub.edarsa.com.mx/compras/edicion-documentos/")

    with pytest.raises(ErrorPoliticaEdicion) as exc_url:
        construir_intencion_notificacion(
            s1,
            evento="SOLICITUD_REGISTRADA",
            canal=ChannelType.WHATSAPP,
            destinatario_usuario_id=20,
            rol_destinatario="TESORERIA",
            origen_https_permitido="https://edarsahub.edarsa.com.mx",
            url_expediente="https://evil.example/compras/edicion-documentos/1?token=leak",
        )
    assert exc_url.value.codigo == "URL_EXPEDIENTE_NO_AUTORIZADA"


# ===========================================================================
# PRUEBAS NEGATIVAS ADICIONALES G3AB-R2 (17 requisitos mandatorios Seccion 13.9)
# ===========================================================================


# N1. Autorizacion SQL ausente (sello SHA-256 presente NO basta)
def test_n01_autorizacion_sql_ausente_sello_no_basta():
    svc, _, _, motor_aut = _make_service(adaptador=_AdaptadorCertificadoFalso())
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Prueba sello sin SQL",
        idempotency_key="IDEM-N01-0001",
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1).solicitud
    assert s2.sello_valores_autorizados is not None

    # Simula desaparicion del registro SQL de autorizacion conservando el sello
    motor_aut.sustituir_snapshot_para_prueba(s2, None)
    with pytest.raises(ErrorPoliticaEdicion) as exc:
        svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": 30}, version_esperada=2)
    assert exc.value.codigo == "AUTORIZACION_SQL_AUSENTE"


# N2. Autorizacion revocada en SQL Server bloquea ejecucion
def test_n02_autorizacion_sql_revocada_bloquea_ejecucion():
    svc, _, _, motor_aut = _make_service(adaptador=_AdaptadorCertificadoFalso())
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Prueba revocacion SQL",
        idempotency_key="IDEM-N02-0001",
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1).solicitud
    motor_aut.invalidar_autorizacion(
        autorizacion_id=int(s2.autorizacion_canonica_id),
        motivo="Revocada por auditoria",
        actor_usuario_id=20,
    )
    with pytest.raises(ErrorPoliticaEdicion) as exc:
        svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": 30}, version_esperada=2)
    assert exc.value.codigo == "AUTORIZACION_REVOCADA_O_INACTIVA"


# N3. Autorizacion ajena al documento / entidad bloqueada
def test_n03_autorizacion_ajena_al_documento():
    svc, _, _, motor_aut = _make_service(adaptador=_AdaptadorCertificadoFalso())
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Prueba autorizacion ajena",
        idempotency_key="IDEM-N03-0001",
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1).solicitud

    snap_ajeno = SnapshotAutorizacionSQL(
        autorizacion_id=int(s2.autorizacion_canonica_id),
        tipo_autorizacion_codigo=s2.tipo_autorizacion_codigo,
        entidad_nombre=s2.entidad_nombre_canonica,
        entidad_id="OTRO-HASH-DOCUMENTO:OTRA-SOLICITUD",
        empresa_id="EMP-01",
        unidad_negocio_pk="UNI-ESTELAR",
        campo="FOLIO_FACTURA",
        valor_original_autorizado="FAC-0001",
        nuevo_valor_autorizado="FAC-0002",
        version_solicitud_autorizada=s2.version_autorizada,
        estatus_canonico="AUTORIZADA",
        activo=True,
        revocada=False,
        usuario_solicitante_id=10,
        autorizadores_ids=(20,),
    )
    motor_aut.sustituir_snapshot_para_prueba(s2, snap_ajeno)
    with pytest.raises(ErrorPoliticaEdicion) as exc:
        svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": 30}, version_esperada=2)
    assert exc.value.codigo == "AUTORIZACION_AJENA_AL_DOCUMENTO"


# N4. Modificacion posterior por usuario NO propietario (ownership) y bloqueo de reutilizar autorizacion previa
def test_n04_cambio_posterior_ownership_y_bloqueo_autorizacion_previa():
    svc, repo, _, motor_aut = _make_service(adaptador=_AdaptadorCertificadoFalso())
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Original",
        idempotency_key="IDEM-N04-0001",
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1).solicitud
    old_aut_id = s2.autorizacion_canonica_id

    # Usuario 11 (con permiso de solicitar pero NO propietario) no puede modificar la solicitud de usuario 10
    with pytest.raises(ErrorPoliticaEdicion) as exc_own:
        svc.modificar_nuevo_valor(
            s2.solicitud_id,
            {"UsuarioID": 11},
            nuevo_valor="FAC-8888",
            motivo_cambio="Intento ajeno",
            version_esperada=2,
        )
    assert exc_own.value.codigo == "MODIFICACION_OWNERSHIP_DENEGADO"

    # Propietario (10) modifica -> invalida old_aut_id y genera nueva autorizacion
    s3 = svc.modificar_nuevo_valor(
        s2.solicitud_id,
        {"UsuarioID": 10},
        nuevo_valor="FAC-8888",
        motivo_cambio="Correccion propietario",
        version_esperada=2,
    ).solicitud
    assert old_aut_id in s3.autorizaciones_invalidadas_ids

    # Aun si alguien forzara el estado a PENDIENTE_EJECUCION apuntando a old_aut_id, es rechazado
    stored = repo._por_id[s3.solicitud_id]
    stored.estado = EstadoSolicitudEdicion.PENDIENTE_EJECUCION
    stored.autorizacion_canonica_id = old_aut_id
    stored.version_autorizada = 1
    stored.sello_valores_autorizados = "fake"
    with pytest.raises(ErrorPoliticaEdicion) as exc_old:
        svc.ejecutar_correccion(s3.solicitud_id, {"UsuarioID": 30}, version_esperada=3)
    assert exc_old.value.codigo in {"AUTORIZACION_ID_NO_COINCIDE", "AUTORIZACION_PREVIAMENTE_INVALIDADA"}


# N5. Doble ejecucion concurrente real -> reclamo atomico garantiza exactamente 1 ejecucion
def test_n05_doble_ejecucion_concurrente_atomica():
    adaptador = _AdaptadorCertificadoFalso(delay_sec=0.05)
    svc, _, _, _ = _make_service(adaptador=adaptador)
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Concurrencia ejecucion",
        idempotency_key="IDEM-N05-0001",
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1).solicitud

    barrier = threading.Barrier(2)
    resultados: list[str] = []
    errores: list[Exception] = []

    def _run(uid: int):
        barrier.wait()
        try:
            r = svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": uid}, version_esperada=2)
            resultados.append(r.solicitud.estado.value)
        except Exception as exc:
            errores.append(exc)

    t1 = threading.Thread(target=_run, args=(30,))
    t2 = threading.Thread(target=_run, args=(31,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert len(resultados) == 1
    assert resultados[0] == EstadoSolicitudEdicion.PENDIENTE_SINCRONIZACION.value
    assert len(errores) == 1
    assert isinstance(errores[0], (ConflictoConcurrenciaError, ErrorReconciliacionEjecucionRequerida))
    # El efecto externo ocurrio EXACTAMENTE UNA VEZ
    assert adaptador.ejecuciones_count == 1


# N6. Caida posterior al efecto externo + prohibicion de reintento ciego + reconciliacion segura
def test_n06_caida_post_efecto_externo_y_reconciliacion_segura():
    repo = _RepositorioTransaccionalMemoria(fallar_en_finalizar_ejecucion=True)
    adaptador = _AdaptadorCertificadoFalso()
    svc, _, _, _ = _make_service(repo=repo, adaptador=adaptador)
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Simular caida tras escritura externa",
        idempotency_key="IDEM-N06-0001",
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1).solicitud

    with pytest.raises(ErrorReconciliacionEjecucionRequerida) as exc_post:
        svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": 30}, version_esperada=2)
    assert exc_post.value.codigo == "POST_ESCRITURA_FALLO_REGISTRO_EDARSAHUB"
    assert adaptador.ejecuciones_count == 1

    estado_caido = repo.obtener_por_id(s2.solicitud_id)
    assert estado_caido.estado == EstadoSolicitudEdicion.PENDIENTE_RECONCILIACION_ORIGEN

    # Reintento ciego esta estrictamente prohibido
    with pytest.raises(ErrorReconciliacionEjecucionRequerida) as exc_retry:
        svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": 30}, version_esperada=estado_caido.version)
    assert exc_retry.value.codigo == "REINTENTO_CIEGO_PROHIBIDO_REQUIERE_RECONCILIACION"
    assert adaptador.ejecuciones_count == 1

    # Al recuperarse BD EDARSAHUB, reconciliar_ejecucion_interrumpida confirma efecto sin re-ejecutar origen
    repo.fallar_en_finalizar_ejecucion = False
    rec = svc.reconciliar_ejecucion_interrumpida(s2.solicitud_id, {"UsuarioID": 30}).solicitud
    assert rec.estado == EstadoSolicitudEdicion.PENDIENTE_SINCRONIZACION
    assert rec.evidencia_ejecucion_origen["recuperado_por_reconciliacion"] is True
    assert adaptador.ejecuciones_count == 1  # NUNCA se ejecuto una segunda vez


# N6b. Estado externo DESCONOCIDO bloquea reintento ciego fail-closed
def test_n06b_estado_externo_desconocido_prohibe_reintento_ciego():
    adaptador = _AdaptadorCertificadoFalso(lookup_forzado=ResultadoConsultaOrigen.DESCONOCIDO)
    svc, repo, _, _ = _make_service(adaptador=adaptador)
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Lookup desconocido",
        idempotency_key="IDEM-N06B-0001",
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1).solicitud
    with pytest.raises(ErrorReconciliacionEjecucionRequerida) as exc:
        svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": 30}, version_esperada=2)
    assert exc.value.codigo == "ESTADO_EXTERNO_DESCONOCIDO"
    assert adaptador.ejecuciones_count == 0
    assert repo.obtener_por_id(s2.solicitud_id).estado == EstadoSolicitudEdicion.PENDIENTE_RECONCILIACION_ORIGEN


# N7. Identidad documental cruzada (mismo documento_id en otra empresa/servidor/almacen) + relaciones reales
def test_n07_identidad_documental_cruzada_y_relaciones_entidad():
    id_a = _identidad(empresa_id="EMP-01", unidad_pk="UNI-ESTELAR", sucursal_id="SUC-01", servidor_id="SRV-SR-01", almacen_id="ALM-A", doc_id="DOC-100")
    id_b = _identidad(empresa_id="EMP-02", unidad_pk="UNI-NORTE", sucursal_id="SUC-02", servidor_id="SRV-SR-02", almacen_id="ALM-B", doc_id="DOC-100")
    assert id_a.clave_compuesta != id_b.clave_compuesta
    assert id_a.huella_documento != id_b.huella_documento

    verif_rel = _VerificadorRelacionesMemoria(
        relaciones_invalidas={("EMP-01", "UNI-ESTELAR", "SUC-01", "SRV-FALSO")}
    )
    svc, _, _, _ = _make_service(
        valores={
            (id_a.clave_compuesta, "FOLIO_FACTURA"): "FAC-A1",
            (id_b.clave_compuesta, "FOLIO_FACTURA"): "FAC-B1",
        },
        verif_rel=verif_rel,
        alcances_extra={
            10: {
                "acceso_global": False,
                "empresas": ["EMP-01", "EMP-02"],
                "unidades": ["UNI-ESTELAR", "UNI-NORTE"],
                "sucursales": ["SUC-01", "SUC-02"],
                "servidores": ["SRV-SR-01", "SRV-SR-02", "SRV-FALSO"],
            }
        },
    )
    # Ambos documentos con mismo doc_id="DOC-100" en contextos distintos NO colisionan
    r_a = svc.crear_solicitud(
        SolicitudCorreccionCreate(
            identidad_documento=id_a,
            campo="FOLIO_FACTURA",
            valor_original_esperado="FAC-A1",
            nuevo_valor="FAC-A2",
            motivo="Correccion empresa 1",
            idempotency_key="IDEM-N07-A",
        ),
        {"UsuarioID": 10},
    )
    r_b = svc.crear_solicitud(
        SolicitudCorreccionCreate(
            identidad_documento=id_b,
            campo="FOLIO_FACTURA",
            valor_original_esperado="FAC-B1",
            nuevo_valor="FAC-B2",
            motivo="Correccion empresa 2",
            idempotency_key="IDEM-N07-B",
        ),
        {"UsuarioID": 10},
    )
    assert r_a.solicitud.solicitud_id != r_b.solicitud.solicitud_id
    assert r_a.solicitud.entidad_id_canonica != r_b.solicitud.entidad_id_canonica

    # Relacion falsa unidad-servidor bloqueada fail-closed
    id_invalida = _identidad(servidor_id="SRV-FALSO", doc_id="DOC-100")
    with pytest.raises(ErrorPoliticaEdicion) as exc_rel:
        svc.crear_solicitud(
            SolicitudCorreccionCreate(
                identidad_documento=id_invalida,
                campo="FOLIO_FACTURA",
                valor_original_esperado="FAC-A1",
                nuevo_valor="FAC-A9",
                motivo="Relacion invalida",
                idempotency_key="IDEM-N07-BADREL",
            ),
            {"UsuarioID": 10},
        )
    assert exc_rel.value.codigo == "RELACION_UNIDAD_SERVIDOR_INVALIDA"


# N8. Idempotencia entre usuarios (cross-user forbidden) y cambio en payload completo
def test_n08_idempotencia_entre_usuarios_prohibida():
    svc, _, _, _ = _make_service()
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Solicitud usuario 10",
        evidencia_refs=("EV-1",),
        idempotency_key="IDEM-N08-SHARED-KEY",
    )
    svc.crear_solicitud(req, {"UsuarioID": 10})

    # Usuario 11 intenta reutilizar la misma clave -> NUNCA recibe el expediente de usuario 10
    with pytest.raises(ErrorIdempotenciaError) as exc_cross:
        svc.crear_solicitud(req, {"UsuarioID": 11})
    assert exc_cross.value.codigo == "IDEMPOTENCY_CROSS_USER_FORBIDDEN"

    # Mismo usuario cambia evidencia_refs -> conflicto de payload
    req_diff_ev = req.model_copy(update={"evidencia_refs": ("EV-1", "EV-2")})
    with pytest.raises(ErrorIdempotenciaError) as exc_ev:
        svc.crear_solicitud(req_diff_ev, {"UsuarioID": 10})
    assert exc_ev.value.codigo == "IDEMPOTENCY_PAYLOAD_CONFLICT"


# N9. Validacion contable obligatoria en servidor + bloqueos contables/fiscales
@pytest.mark.parametrize(
    "campo,ctx_kwargs,expected_code",
    [
        ("FOLIO_FACTURA", {"periodo_contable_abierto": False}, "PERIODO_CONTABLE_CERRADO"),
        ("FECHA_VENCIMIENTO", {"documento_pagado": True}, "DOCUMENTO_PAGADO_RESTRINGIDO"),
        ("FECHA_DOCUMENTO", {"documento_conciliado": True}, "DOCUMENTO_CONCILIADO_RESTRINGIDO"),
        ("FOLIO_FACTURA", {"restricciones_financieras": ("BLOQUEO_AUDITORIA",)}, "RESTRICCION_FINANCIERA_ACTIVA"),
        ("CUENTA_CONTABLE", {"cuenta_contable_existe": False}, "CUENTA_CONTABLE_INEXISTENTE"),
        ("CUENTA_CONTABLE", {"cuenta_contable_autorizada": False}, "CUENTA_CONTABLE_NO_AUTORIZADA"),
        ("CUENTA_CONTABLE", {"catalogo_empresa_coincide": False}, "CUENTA_CONTABLE_CATALOGO_EMPRESA_NO_COINCIDE"),
    ],
)
def test_n09_validacion_contable_bloqueos_servidor(campo, ctx_kwargs, expected_code):
    base = dict(
        periodo_contable_abierto=True,
        impacto_fiscal=False,
        documento_conciliado=False,
        documento_pagado=False,
        tiene_poliza_contable=False,
        cuenta_contable_existe=True,
        cuenta_contable_autorizada=True,
        catalogo_empresa_coincide=True,
        restricciones_financieras=(),
    )
    base.update(ctx_kwargs)
    svc, _, _, _ = _make_service(verif_cont=_VerificadorContableMemoria(ContextoContableDocumento(**base)))
    valores_map = {
        "FOLIO_FACTURA": ("FAC-0001", "FAC-0009"),
        "FECHA_DOCUMENTO": ("2026-11-28", "2026-11-29"),
        "FECHA_VENCIMIENTO": ("2026-12-28", "2026-12-29"),
        "CUENTA_CONTABLE": ("5101-001", "5101-009"),
    }
    orig, nuevo = valores_map[campo]
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo=campo,
        valor_original_esperado=orig,
        nuevo_valor=nuevo,
        motivo="Prueba politica contable",
        idempotency_key=f"IDEM-N09-{expected_code}",
        requiere_validacion_contabilidad=False,
    )
    with pytest.raises(ErrorPoliticaEdicion) as exc:
        svc.crear_solicitud(req, {"UsuarioID": 10})
    assert exc.value.codigo == expected_code


def test_n09b_impacto_fiscal_obliga_validacion_contable_ignorando_cliente():
    ctx_fiscal = ContextoContableDocumento(periodo_contable_abierto=True, impacto_fiscal=True)
    svc, _, _, _ = _make_service(verif_cont=_VerificadorContableMemoria(ctx_fiscal))
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Documento con CFDI fiscal",
        idempotency_key="IDEM-N09B-FISCAL",
        requiere_validacion_contabilidad=False,  # Cliente intenta desactivar
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    assert s1.requiere_validacion_contabilidad is True
    assert "IMPACTO_FISCAL_DETECTADO" in s1.motivos_validacion_contable


# N10. Manipulacion de permisos (lectura *_VER prohibida, TES_PAGOS_* sin equivalencia, current_user scope ignorado)
def test_n10_manipulacion_permisos_y_alcance_cliente_bloqueados():
    with pytest.raises(ErrorPoliticaEdicion) as exc_ver:
        PoliticaPermisosEdicion(permiso_validar_contabilidad="CONTABILIDAD_VER")
    assert exc_ver.value.codigo == "PERMISO_SOLO_LECTURA_PROHIBIDO"

    with pytest.raises(ErrorPoliticaEdicion) as exc_pagos:
        PoliticaPermisosEdicion(permiso_autorizar="TES_PAGOS_AUTORIZAR")
    assert exc_pagos.value.codigo == "PERMISO_EQUIVALENCIA_NO_VERIFICADA"

    # Inyectar empresas_permitidas/unidades_permitidas en current_user NO concede acceso
    svc, _, _, _ = _make_service(
        alcances_extra={
            10: {
                "acceso_global": False,
                "empresas": ["EMP-OTRA"],
                "unidades": ["UNI-OTRA"],
                "sucursales": ["SUC-OTRA"],
                "servidores": ["SRV-OTRO"],
            }
        }
    )
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Intento inyeccion de alcance",
        idempotency_key="IDEM-N10-SPOOF",
    )
    spoofed_user = {
        "UsuarioID": 10,
        "empresas_permitidas": ["EMP-01"],
        "unidades_permitidas": ["UNI-ESTELAR"],
        "sucursales_permitidas": ["SUC-01"],
        "roles": ["SUPERADMIN"],
        "permisos": ["*"],
    }
    with pytest.raises(ErrorPoliticaEdicion) as exc_scope:
        svc.crear_solicitud(req, spoofed_user)
    assert exc_scope.value.codigo == "EMPRESA_FUERA_DE_ALCANCE"


# N11. Entorno destino desconocido o cadena "DESARROLLO" sin evidencia falla cerrado
def test_n11_entorno_destino_desconocido_falla_cerrado():
    # Cadena "DESARROLLO" sin IdentidadEntornoDestino verificada -> rechazado
    dec_str = evaluar_frontera_ejecucion_origen(
        adaptador_certificado_disponible=True,
        autorizacion_vigente=True,
        permiso_ejecutor=True,
        entorno_destino="DESARROLLO",
    )
    assert dec_str.permitido is False
    assert dec_str.codigo == "ENTORNO_DESTINO_NO_VERIFICADO"

    # Separacion de produccion NO demostrada -> rechazado
    env_unverified = IdentidadEntornoDestino(
        perfil_conexion="default",
        servidor_sql="ns559627",
        base_datos="EDARSAHUB",
        entorno_canonico="DESARROLLO",
        es_produccion=False,
        separacion_produccion_verificada=False,
        evidencia_identidad={"servidor_sql": "ns559627"},
    )
    dec_sep = evaluar_frontera_ejecucion_origen(
        adaptador_certificado_disponible=True,
        autorizacion_vigente=True,
        permiso_ejecutor=True,
        identidad_entorno=env_unverified,
    )
    assert dec_sep.permitido is False
    assert dec_sep.codigo == "SEPARACION_PRODUCCION_NO_DEMOSTRADA"

    # Servicio sin resolver_entorno falla cerrado en ejecucion aunque entorno_raw="DESARROLLO"
    svc, _, _, _ = _make_service(
        adaptador=_AdaptadorCertificadoFalso(),
        sin_resolver_entorno=True,
        entorno_raw="DESARROLLO",
    )
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Entorno sin verificacion",
        idempotency_key="IDEM-N11-0001",
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1).solicitud
    with pytest.raises(ErrorPoliticaEdicion) as exc:
        svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": 30}, version_esperada=2)
    assert exc.value.codigo == "ENTORNO_DESTINO_NO_VERIFICADO"


# N12. MPro adaptador fail-closed y arquitectura compatible sin habilitar escrituras V1.0
def test_n12_mpro_compatible_arquitectura_pero_bloqueado_v1():
    reg_v1 = construir_registro_capacidades_v1()
    assert reg_v1.sistema_registrado("MPRO") is True
    pol_mpro = reg_v1.obtener("MPRO", "ENTRADA_COMPRA")
    assert pol_mpro is not None
    assert pol_mpro.escritura_habilitada is False

    ad_mpro = AdaptadorMProNoCertificado()
    assert ad_mpro.certificado is False
    with pytest.raises(AdaptadorOrigenNoCertificadoError):
        ad_mpro.ejecutar_y_verificar_correccion(None)  # type: ignore[arg-type]


# N13. Extensibilidad universal sin duplicacion (nuevo ERP/documento/campo sobre el mismo motor)
def test_n13_extensibilidad_motor_universal_sin_duplicacion():
    reg = construir_registro_capacidades_v1()
    reg.registrar(
        PoliticaCapacidadEdicion(
            sistema_origen="ERP_FUTURO",
            tipo_documento="ORDEN_COMPRA",
            entidad_nombre_canonica="Compras_Ordenes",
            campos_permitidos=frozenset({"REFERENCIA_EXTERNA"}),
            validadores_campo={"REFERENCIA_EXTERNA": validar_texto_generico(64)},
            escritura_habilitada=True,
            requiere_almacen=False,
            requiere_proveedor=True,
            campos_requieren_validacion_contable_siempre=frozenset(),
        )
    )
    id_futuro = IdentidadDocumentoCanonico(
        empresa_id="EMP-01",
        unidad_negocio_pk="UNI-ESTELAR",
        sucursal_id="SUC-01",
        servidor_origen_id="SRV-SR-01",
        sistema_origen="ERP_FUTURO",
        tipo_documento="ORDEN_COMPRA",
        documento_id="OC-9001",
        folio_actual="OC-2026-9001",
        proveedor_id="PROV-10",
    )
    adaptador_futuro = _AdaptadorCertificadoFalso(sistema="ERP_FUTURO")
    svc, _, lector, _ = _make_service(
        valores={(id_futuro.clave_compuesta, "REFERENCIA_EXTERNA"): "REF-OLD"},
        registro_capacidades=reg,
        adaptador=adaptador_futuro,
    )
    req = SolicitudCorreccionCreate(
        identidad_documento=id_futuro,
        campo="REFERENCIA_EXTERNA",
        valor_original_esperado="REF-OLD",
        nuevo_valor="REF-NEW-2026",
        motivo="Extension sin duplicar motor",
        idempotency_key="IDEM-N13-EXT-0001",
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    assert s1.entidad_nombre_canonica == "Compras_Ordenes"
    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1).solicitud
    s3 = svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": 30}, version_esperada=2).solicitud
    assert s3.estado == EstadoSolicitudEdicion.PENDIENTE_SINCRONIZACION
    lector.valores[(id_futuro.clave_compuesta, "REFERENCIA_EXTERNA")] = "REF-NEW-2026"
    s4 = svc.registrar_conciliacion(s3.solicitud_id, {"UsuarioID": 30}, version_esperada=4).solicitud
    assert s4.estado == EstadoSolicitudEdicion.CONCILIADA


# N14. Persistencia SQL real falla cerrado si el paquete DDL separado no esta desplegado
def test_n14_repositorio_sql_falla_cerrado_sin_esquema_ddl():
    fake_cursor = MagicMock()
    fake_cursor.description = [("t_sol",), ("t_ev",), ("t_int",)]
    fake_cursor.fetchall.return_value = [(None, None, None)]
    fake_conn = MagicMock()
    fake_conn.cursor.return_value = fake_cursor
    fake_conn.__enter__.return_value = fake_conn
    fake_conn.__exit__.return_value = False

    repo_sql = RepositorioSolicitudesEdicionSQL()
    with patch("modules.fin_document_edition.repository_sql.sql_connection", return_value=fake_conn):
        with pytest.raises(EsquemaPersistenciaNoDesplegadoError, match="FIN_DOCUMENT_EDITION_SQL_SCHEMA_NOT_DEPLOYED"):
            repo_sql.obtener_por_id("FDE-123")


# N15. Reconciliacion de ejecucion interrumpida: CONFIRMADO_NO_EJECUTADO y DESCONOCIDO
def test_n15_reconciliacion_confirmado_no_ejecutado_y_desconocido():
    # Caso A: origen falla durante ejecucion y luego confirma que NO hubo efecto -> ERROR_EJECUCION
    adaptador = _AdaptadorCertificadoFalso(lookup_forzado=ResultadoConsultaOrigen.CONFIRMADO_NO_EJECUTADO)
    svc, repo, _, _ = _make_service(adaptador=adaptador)
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Reconciliacion sin efecto",
        idempotency_key="IDEM-N15-NOEFFECT",
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1).solicitud
    with patch.object(adaptador, "ejecutar_y_verificar_correccion", side_effect=TimeoutError("NET_DROP")):
        with pytest.raises(ErrorReconciliacionEjecucionRequerida):
            svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": 30}, version_esperada=2)
    assert repo.obtener_por_id(s2.solicitud_id).estado == EstadoSolicitudEdicion.PENDIENTE_RECONCILIACION_ORIGEN

    # Si el lookup es DESCONOCIDO, permanece bloqueado en PENDIENTE_RECONCILIACION_ORIGEN
    adaptador._lookup_forzado = ResultadoConsultaOrigen.DESCONOCIDO
    with pytest.raises(ErrorReconciliacionEjecucionRequerida) as exc_unk:
        svc.reconciliar_ejecucion_interrumpida(s2.solicitud_id, {"UsuarioID": 30})
    assert exc_unk.value.codigo == "RECONCILIACION_INCONCLUSA_BLOQUEADA"

    # Cuando el origen confirma autoritativamente NO_EJECUTADO -> pasa a ERROR_EJECUCION
    adaptador._lookup_forzado = ResultadoConsultaOrigen.CONFIRMADO_NO_EJECUTADO
    rec = svc.reconciliar_ejecucion_interrumpida(s2.solicitud_id, {"UsuarioID": 30}).solicitud
    assert rec.estado == EstadoSolicitudEdicion.ERROR_EJECUCION


# N16. RBAC SQL canonico via core.rbac_sql.runtime sin scope_resolver (ignora current_user)
def test_n16_rbac_sql_canonico_usa_runtime_y_rechaza_servidor_no_autorizado():
    from modules.fin_document_edition import verificar_permiso_y_alcance_edicion

    with (
        patch("modules.fin_document_edition.access.get_user_access_context_sql", return_value={"empresas": [], "unidades_negocio": [], "sucursales": [], "servidores": []}),
        patch("modules.fin_document_edition.access.can_access_empresa_sql", return_value=True),
        patch("modules.fin_document_edition.access.can_access_unidad_sql", return_value=True),
        patch("modules.fin_document_edition.access.can_access_servidor_sql", return_value=False),
        patch("modules.fin_document_edition.access.can_access_sucursal_sql", return_value=True),
    ):
        with pytest.raises(ErrorPoliticaEdicion) as exc:
            verificar_permiso_y_alcance_edicion(
                {"UsuarioID": 10, "empresas_permitidas": ["EMP-01"], "servidores_permitidos": ["SRV-SR-01"]},
                accion="SOLICITAR",
                empresa_id="EMP-01",
                unidad_negocio_pk="UNI-ESTELAR",
                sucursal_id="SUC-01",
                servidor_origen_id="SRV-SR-01",
                permission_resolver=lambda uid, code: {"permitido": True, "restriccion_sucursal": True},
                scope_resolver=None,
            )
        assert exc.value.codigo == "SERVIDOR_FUERA_DE_ALCANCE"


# N17. Autorizacion SQL con empresa, valores, politica o version divergentes falla cerrado
@pytest.mark.parametrize(
    "overrides,expected_code",
    [
        ({"empresa_id": "EMP-OTRA"}, "AUTORIZACION_CONTEXTO_EMPRESARIAL_NO_COINCIDE"),
        ({"nuevo_valor_autorizado": "FAC-OTRO"}, "AUTORIZACION_VALORES_NO_COINCIDEN"),
        ({"version_solicitud_autorizada": 999}, "AUTORIZACION_VERSION_NO_VIGENTE"),
        ({"politica_activa": False}, "AUTORIZACION_POLITICA_NO_COINCIDE"),
    ],
)
def test_n17_autorizacion_sql_divergente_falla_cerrado(overrides, expected_code):
    svc, _, _, motor_aut = _make_service(adaptador=_AdaptadorCertificadoFalso())
    req = SolicitudCorreccionCreate(
        identidad_documento=_identidad(),
        campo="FOLIO_FACTURA",
        valor_original_esperado="FAC-0001",
        nuevo_valor="FAC-0002",
        motivo="Divergencia SQL",
        idempotency_key=f"IDEM-N17-{expected_code}",
    )
    s1 = svc.crear_solicitud(req, {"UsuarioID": 10}).solicitud
    s2 = svc.resolver_autorizacion(s1.solicitud_id, {"UsuarioID": 20}, aprobar=True, version_esperada=1).solicitud
    base = motor_aut.obtener_autorizacion_vigente(s2)
    assert base is not None
    kwargs = dict(base.__dict__)
    kwargs.update(overrides)
    motor_aut.sustituir_snapshot_para_prueba(s2, SnapshotAutorizacionSQL(**kwargs))
    with pytest.raises(ErrorPoliticaEdicion) as exc:
        svc.ejecutar_correccion(s2.solicitud_id, {"UsuarioID": 30}, version_esperada=2)
    assert exc.value.codigo == expected_code
