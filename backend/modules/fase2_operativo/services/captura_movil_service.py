"""Servicio de dominio para Inventarios Físicos M5-C: Captura Móvil y Sesiones Recuperables.

Invariantes garantizados:
1. Fuente única de verdad SQL-First: nunca escribe en Compras_Inventarios_Fisicos_*_Stage,
   Compras_Inventarios_Fisicos_SyncRuns ni Compras_Inventarios_Fisicos_Sync.
2. Cantidad cero (0.0) se preserva como SKU contado válido (regla #6).
3. Presentación e insumo se normalizan explícitamente mediante factor_conversion -> cantidad_base
   en backend autoritativo (reglas #10, #14, #21).
4. Idempotencia estricta por idempotency_key / client_event_id y control de concurrencia
   optimista (expected_version -> 409 Conflict estructurado para resolución offline).
5. Segregación de funciones (SoD) en cierre autorizado: el autorizador no puede ser el mismo
   usuario que capturó los conteos provisionales.
6. Aislamiento multiempresa/unidad fail-closed (incluyendo servidores compartidos MPRO).
7. Rollback compensatorio ante errores de persistencia durante cierre o conciliación M4.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence

from ..repositories.captura_movil_repository import (
    CANONICAL_PROVISIONAL_TABLE,
    ENVELOPE_SCHEMA_VERSION,
    FORBIDDEN_HUMAN_WRITE_TABLES,
    LINKED_SEC_RBAC_HANDOFFS,
    CapturaCASConflictError,
    CapturaMovilRepository,
)
from ..schemas.captura_movil import (
    CancelarSesionCapturaRequest,
    CapturaItemRequest,
    CerrarSesionCapturaRequest,
    ConciliarM4Request,
    CrearSesionCapturaRequest,
    EstadoSesionCaptura,
    OrigenCaptura,
    ReconteoItemRequest,
)


ACTIVE_SESSION_STATES = frozenset({
    EstadoSesionCaptura.ABIERTA.value,
    EstadoSesionCaptura.EN_CAPTURA.value,
    EstadoSesionCaptura.EN_RECONTEO.value,
    EstadoSesionCaptura.PENDIENTE_CIERRE.value,
})

TERMINAL_SESSION_STATES = frozenset({
    EstadoSesionCaptura.CERRADA.value,
    EstadoSesionCaptura.CONCILIADA.value,
    EstadoSesionCaptura.CANCELADA.value,
})


class CapturaMovilError(Exception):
    """Error base del servicio M5-C."""

    def __init__(self, message: str, *, status_code: int = 400, code: str = "CAPTURA_INVALIDA", detail: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.detail = detail or {"code": code, "message": message}


class SesionNoEncontradaError(CapturaMovilError):
    def __init__(self, sesion_id: str) -> None:
        super().__init__(
            f"Sesión de captura no encontrada: {sesion_id}",
            status_code=404,
            code="SESION_NO_ENCONTRADA",
        )


class ConflictoConcurrenciaError(CapturaMovilError):
    def __init__(
        self,
        *,
        sesion_id: str,
        expected_version: int,
        server_version: int,
        codigo_producto: Optional[str] = None,
        server_item: Optional[Dict[str, Any]] = None,
    ) -> None:
        detail = {
            "code": "VERSION_CONFLICT",
            "message": f"Conflicto de versión en sesión {sesion_id}: esperada {expected_version}, vigente {server_version}.",
            "sesion_id": sesion_id,
            "expected_version": expected_version,
            "server_version": server_version,
            "codigo_producto": codigo_producto,
            "server_item": server_item,
            "resolution_options": ["ACCEPT_SERVER", "SUBMIT_RECOUNT"],
        }
        super().__init__(
            detail["message"],
            status_code=409,
            code="VERSION_CONFLICT",
            detail=detail,
        )


class IdempotenciaConflictoError(CapturaMovilError):
    def __init__(self, event_id: str) -> None:
        super().__init__(
            f"El identificador idempotente '{event_id}' ya fue aplicado con un payload distinto.",
            status_code=409,
            code="IDEMPOTENCY_PAYLOAD_MISMATCH",
        )


class SegregacionFuncionesError(CapturaMovilError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=403, code="SOD_VIOLATION")


class TransicionSesionInvalidaError(CapturaMovilError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=409, code="TRANSICION_SESION_INVALIDA")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _payload_fingerprint(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _normalize_quantity_base(cantidad: float, factor_conversion: float) -> float:
    return round(float(cantidad) * float(factor_conversion), 6)


def _compute_progress(session_doc: Mapping[str, Any]) -> Dict[str, Any]:
    partidas = list((session_doc.get("partidas") or {}).values())
    total_capturados = len(partidas)
    total_con_cero = sum(1 for p in partidas if float(p.get("cantidad_base", 0.0)) == 0.0)
    reconteos_pendientes = sum(1 for p in partidas if bool(p.get("requiere_reconteo")))
    total_recontados = sum(1 for p in partidas if int(p.get("ronda_reconteo", 1)) > 1)
    catalogo_esperado = int(session_doc.get("catalogo_total_skus") or 0)
    denominador = max(catalogo_esperado, total_capturados, 1) if (catalogo_esperado > 0 or total_capturados > 0) else 0
    porcentaje = round((total_capturados / denominador) * 100.0, 2) if denominador > 0 else 0.0
    valor_total = round(
        sum(float(p.get("cantidad_base", 0.0)) * float(p.get("costo_unitario", 0.0)) for p in partidas),
        4,
    )
    return {
        "total_skus_capturados": total_capturados,
        "total_skus_catalogo": catalogo_esperado,
        "porcentaje_avance": min(porcentaje, 100.0),
        "skus_cantidad_cero": total_con_cero,
        "reconteos_pendientes": reconteos_pendientes,
        "skus_recontados": total_recontados,
        "valor_provisional_mxn": valor_total,
    }


def _enrich_session_view(session_doc: Mapping[str, Any]) -> Dict[str, Any]:
    view = dict(session_doc)
    view["avance"] = _compute_progress(view)
    view["partidas_lista"] = sorted(
        list((view.get("partidas") or {}).values()),
        key=lambda item: (str(item.get("codigo_producto") or ""),),
    )
    view["storage_contract"] = {
        "provisional_table": CANONICAL_PROVISIONAL_TABLE,
        "sync_staging_reused_for_human_capture": False,
        "forbidden_sync_tables": sorted(FORBIDDEN_HUMAN_WRITE_TABLES),
        "linked_sec_rbac_handoffs": list(LINKED_SEC_RBAC_HANDOFFS),
    }
    return view


class CapturaMovilService:
    """Orquestador de sesiones recuperables, captura provisional, reconteos, cierre y conciliación M4."""

    def __init__(self, repository: Optional[CapturaMovilRepository] = None) -> None:
        self.repo = repository or CapturaMovilRepository()
        self._session_locks: Dict[str, asyncio.Lock] = {}

    def _lock_for(self, key: str) -> asyncio.Lock:
        lock = self._session_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[key] = lock
        return lock

    async def _guardar_sesion_cas(
        self,
        session_doc: Dict[str, Any],
        *,
        expected_version: Optional[int],
        auth_context: Mapping[str, Any],
        codigo_producto: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Persiste sesión pasando expected_version para CAS atómico en SQL sin romper repos legacy."""
        ctx = dict(auth_context)
        if expected_version is not None:
            ctx["expected_version"] = int(expected_version)
        try:
            return await self.repo.guardar_sesion(session_doc, auth_context=ctx)
        except CapturaCASConflictError as cas_exc:
            server_partidas = (cas_exc.server_doc or {}).get("partidas") or {}
            raise ConflictoConcurrenciaError(
                sesion_id=cas_exc.sesion_id,
                expected_version=cas_exc.expected_version,
                server_version=cas_exc.server_version,
                codigo_producto=codigo_producto,
                server_item=server_partidas.get(codigo_producto) if codigo_producto else None,
            ) from cas_exc

    async def crear_o_recuperar_sesion(
        self,
        request: CrearSesionCapturaRequest,
        *,
        unidad_meta: Mapping[str, Any],
        actor_id: str,
        actor_sql_id: int,
        actor_email: str,
        catalogo_total_skus: int = 0,
    ) -> Dict[str, Any]:
        unidad_pk = str(unidad_meta.get("unidad_negocio_pk") or unidad_meta.get("id") or "").strip()
        empresa_id = str(unidad_meta.get("empresa_id") or unidad_meta.get("EmpresaID") or "").strip()
        server_id = str(unidad_meta.get("server_id") or "").strip()
        sucursal_codigo = str(
            unidad_meta.get("sucursal_origen_id")
            or unidad_meta.get("codigo")
            or unidad_meta.get("unidad_negocio_codigo")
            or ""
        ).strip()
        unidad_nombre = str(unidad_meta.get("nombre") or unidad_meta.get("unidad_negocio_nombre") or unidad_pk).strip()
        if not unidad_pk or not server_id:
            raise CapturaMovilError("Contexto canónico de unidad de negocio incompleto.", status_code=400)
        is_shared_server = bool(unidad_meta.get("es_servidor_compartido"))
        if is_shared_server and not str(unidad_meta.get("sucursal_origen_id") or "").strip():
            raise CapturaMovilError(
                "Servidor compartido MPRO requiere sucursal_origen_id canónica para abrir captura móvil.",
                status_code=400,
                code="SHARED_SERVER_SUCURSAL_REQUIRED",
            )

        scope_lock = self._lock_for(f"open:{unidad_pk}:{request.almacen_id}")
        async with scope_lock:
            existentes = await self.repo.listar_sesiones(
                unidad_negocio_pks=[unidad_pk],
                almacen_id=request.almacen_id,
            )

            # 1) Replay idempotente exacto por idempotency_key
            for ses in existentes:
                if ses.get("creation_idempotency_key") == request.idempotency_key:
                    return {
                        "idempotent_replay": True,
                        "recovered": True,
                        "sesion": _enrich_session_view(ses),
                    }

            # 2) Recuperación automática de sesión activa para la misma unidad + almacén
            if request.recuperar_activa:
                for ses in existentes:
                    if ses.get("estado") in ACTIVE_SESSION_STATES:
                        return {
                            "idempotent_replay": False,
                            "recovered": True,
                            "sesion": _enrich_session_view(ses),
                        }

            now = _utc_now()
            sesion_id = f"CAP-{uuid.uuid4().hex[:12].upper()}"
            session_doc: Dict[str, Any] = {
                "schema": ENVELOPE_SCHEMA_VERSION,
                "sesion_id": sesion_id,
                "origen": OrigenCaptura.CAPTURA_MOVIL_PROVISIONAL.value,
                "estado": EstadoSesionCaptura.ABIERTA.value,
                "version": 1,
                "empresa_id": empresa_id,
                "unidad_negocio_pk": unidad_pk,
                "unidad_codigo": str(unidad_meta.get("codigo") or unidad_meta.get("unidad_negocio_codigo") or "").strip(),
                "unidad_nombre": unidad_nombre,
                "server_id": server_id,
                "sucursal_id": sucursal_codigo,
                "sucursal_codigo": sucursal_codigo,
                "almacen_id": request.almacen_id,
                "almacen_nombre": (request.almacen_nombre or request.almacen_id).strip(),
                "fecha_auditoria": request.fecha_auditoria or now[:10],
                "folio_referencia": request.folio_referencia,
                "notas": request.notas,
                "dispositivo_id": request.dispositivo_id,
                "creation_idempotency_key": request.idempotency_key,
                "catalogo_total_skus": max(0, int(catalogo_total_skus)),
                "usuario_creador_id": actor_id,
                "usuario_creador_sql_id": int(actor_sql_id),
                "usuario_creador_email": actor_email,
                "capturadores_ids": [],
                "partidas": {},
                "eventos_aplicados": {},
                "historial_reconteos": [],
                "cierre": None,
                "conciliacion_m4": None,
                "cancelacion": None,
                "creado_en_utc": now,
                "actualizado_en_utc": now,
            }
            saved = await self.repo.guardar_sesion(
                session_doc,
                auth_context={"actor_id": actor_id, "actor_sql_id": actor_sql_id, "unidad_negocio_pk": unidad_pk},
            )
            return {
                "idempotent_replay": False,
                "recovered": False,
                "sesion": _enrich_session_view(saved),
            }

    async def obtener_sesion(self, sesion_id: str) -> Dict[str, Any]:
        ses = await self.repo.obtener_sesion(sesion_id)
        if not ses:
            raise SesionNoEncontradaError(sesion_id)
        return _enrich_session_view(ses)

    async def listar_sesiones(
        self,
        *,
        unidad_negocio_pks: Optional[Sequence[str]] = None,
        almacen_id: Optional[str] = None,
        solo_recuperables: bool = False,
    ) -> List[Dict[str, Any]]:
        estados = sorted(ACTIVE_SESSION_STATES) if solo_recuperables else None
        rows = await self.repo.listar_sesiones(
            unidad_negocio_pks=unidad_negocio_pks,
            almacen_id=almacen_id,
            estados=estados,
        )
        return [_enrich_session_view(r) for r in rows]

    async def registrar_captura_items(
        self,
        sesion_id: str,
        items: Sequence[CapturaItemRequest],
        *,
        expected_version: Optional[int],
        actor_id: str,
        actor_sql_id: int,
        actor_email: str,
    ) -> Dict[str, Any]:
        if not items:
            raise CapturaMovilError("Debe enviar al menos un producto para captura provisional.", status_code=400)

        async with self._lock_for(f"ses:{sesion_id}"):
            ses = await self.repo.obtener_sesion(sesion_id)
            if not ses:
                raise SesionNoEncontradaError(sesion_id)

            if ses.get("estado") in TERMINAL_SESSION_STATES:
                raise TransicionSesionInvalidaError(
                    f"La sesión {sesion_id} está en estado terminal '{ses.get('estado')}' y no acepta capturas."
                )

            eventos_aplicados: Dict[str, Any] = dict(ses.get("eventos_aplicados") or {})

            # Determinar idempotencia por client_event_id antes de evaluar expected_version
            pending_items: List[CapturaItemRequest] = []
            replayed_events: List[str] = []
            for item in items:
                fp = _payload_fingerprint(
                    {
                        "op": "CAPTURA",
                        "codigo_producto": item.codigo_producto,
                        "cantidad": float(item.cantidad),
                        "unidad_captura": item.unidad_captura,
                        "unidad_base": item.unidad_base,
                        "factor_conversion": float(item.factor_conversion),
                    }
                )
                prev = eventos_aplicados.get(item.client_event_id)
                if prev is not None:
                    if prev.get("fingerprint") != fp:
                        raise IdempotenciaConflictoError(item.client_event_id)
                    replayed_events.append(item.client_event_id)
                else:
                    pending_items.append(item)

            if not pending_items:
                return {
                    "idempotent_replay": True,
                    "applied_count": 0,
                    "replayed_count": len(replayed_events),
                    "sesion": _enrich_session_view(ses),
                }

            current_version = int(ses.get("version") or 1)
            eff_expected = expected_version
            if eff_expected is None and len(pending_items) == 1:
                eff_expected = pending_items[0].expected_version

            if eff_expected is not None and eff_expected != current_version:
                first_sku = pending_items[0].codigo_producto
                raise ConflictoConcurrenciaError(
                    sesion_id=sesion_id,
                    expected_version=eff_expected,
                    server_version=current_version,
                    codigo_producto=first_sku,
                    server_item=(ses.get("partidas") or {}).get(first_sku),
                )

            now = _utc_now()
            partidas: Dict[str, Any] = dict(ses.get("partidas") or {})
            capturadores = set(str(x) for x in (ses.get("capturadores_ids") or []) if str(x))
            capturadores.add(str(actor_id))

            for item in pending_items:
                if item.expected_version is not None and item.expected_version != current_version:
                    raise ConflictoConcurrenciaError(
                        sesion_id=sesion_id,
                        expected_version=item.expected_version,
                        server_version=current_version,
                        codigo_producto=item.codigo_producto,
                        server_item=partidas.get(item.codigo_producto),
                    )
                cantidad_base = _normalize_quantity_base(item.cantidad, item.factor_conversion)
                prev_item = partidas.get(item.codigo_producto)
                ronda = int(prev_item.get("ronda_reconteo", 1)) if prev_item else 1
                partidas[item.codigo_producto] = {
                    "codigo_producto": item.codigo_producto,
                    "codigo_barras": item.codigo_barras or item.codigo_producto,
                    "nombre_producto": item.nombre_producto or (prev_item or {}).get("nombre_producto") or item.codigo_producto,
                    "cantidad_capturada": float(item.cantidad),
                    "unidad_captura": item.unidad_captura,
                    "unidad_base": item.unidad_base,
                    "factor_conversion": float(item.factor_conversion),
                    "es_presentacion": bool(item.es_presentacion or float(item.factor_conversion) != 1.0),
                    "cantidad_base": cantidad_base,
                    "costo_unitario": float(item.costo_unitario),
                    "valor_total_mxn": round(cantidad_base * float(item.costo_unitario), 4),
                    "ubicacion": item.ubicacion,
                    "notas": item.notas,
                    "requiere_reconteo": bool(item.requiere_reconteo),
                    "ronda_reconteo": ronda,
                    "ultimo_client_event_id": item.client_event_id,
                    "capturado_por_id": actor_id,
                    "capturado_por_sql_id": int(actor_sql_id),
                    "capturado_por_email": actor_email,
                    "capturado_en_utc": item.capturado_en_utc or now,
                    "actualizado_en_utc": now,
                }
                eventos_aplicados[item.client_event_id] = {
                    "op": "CAPTURA",
                    "codigo_producto": item.codigo_producto,
                    "fingerprint": _payload_fingerprint(
                        {
                            "op": "CAPTURA",
                            "codigo_producto": item.codigo_producto,
                            "cantidad": float(item.cantidad),
                            "unidad_captura": item.unidad_captura,
                            "unidad_base": item.unidad_base,
                            "factor_conversion": float(item.factor_conversion),
                        }
                    ),
                    "applied_at_utc": now,
                    "version": current_version + 1,
                }

            any_recount_pending = any(bool(p.get("requiere_reconteo")) for p in partidas.values())
            next_state = (
                EstadoSesionCaptura.EN_RECONTEO.value
                if any_recount_pending
                else EstadoSesionCaptura.EN_CAPTURA.value
            )

            ses["partidas"] = partidas
            ses["eventos_aplicados"] = eventos_aplicados
            ses["capturadores_ids"] = sorted(capturadores)
            ses["estado"] = next_state
            ses["version"] = current_version + 1
            ses["actualizado_en_utc"] = now

            first_sku_for_cas = pending_items[0].codigo_producto if pending_items else None
            try:
                saved = await self._guardar_sesion_cas(
                    ses,
                    expected_version=current_version,
                    codigo_producto=first_sku_for_cas,
                    auth_context={
                        "actor_id": actor_id,
                        "actor_sql_id": actor_sql_id,
                        "unidad_negocio_pk": ses["unidad_negocio_pk"],
                    },
                )
            except ConflictoConcurrenciaError:
                raise
            except Exception as exc:
                # Estado previo intacto en repositorio; propagar fallo limpio sin corrupción
                raise CapturaMovilError(
                    f"Error persistiendo captura provisional (rollback seguro aplicado): {str(exc)[:180]}",
                    status_code=500,
                    code="PERSISTENCE_ROLLBACK",
                ) from exc

            return {
                "idempotent_replay": False,
                "applied_count": len(pending_items),
                "replayed_count": len(replayed_events),
                "sesion": _enrich_session_view(saved),
            }

    async def registrar_reconteo(
        self,
        sesion_id: str,
        request: ReconteoItemRequest,
        *,
        actor_id: str,
        actor_sql_id: int,
        actor_email: str,
    ) -> Dict[str, Any]:
        async with self._lock_for(f"ses:{sesion_id}"):
            ses = await self.repo.obtener_sesion(sesion_id)
            if not ses:
                raise SesionNoEncontradaError(sesion_id)

            if ses.get("estado") in TERMINAL_SESSION_STATES:
                raise TransicionSesionInvalidaError(
                    f"La sesión {sesion_id} está en estado '{ses.get('estado')}' y no admite reconteos."
                )

            eventos_aplicados = dict(ses.get("eventos_aplicados") or {})
            fp = _payload_fingerprint(
                {
                    "op": "RECONTEO",
                    "codigo_producto": request.codigo_producto,
                    "cantidad_reconteo": float(request.cantidad_reconteo),
                    "unidad_captura": request.unidad_captura,
                    "unidad_base": request.unidad_base,
                    "factor_conversion": float(request.factor_conversion),
                    "motivo": request.motivo,
                }
            )
            prev_ev = eventos_aplicados.get(request.client_event_id)
            if prev_ev is not None:
                if prev_ev.get("fingerprint") != fp:
                    raise IdempotenciaConflictoError(request.client_event_id)
                return {
                    "idempotent_replay": True,
                    "sesion": _enrich_session_view(ses),
                }

            current_version = int(ses.get("version") or 1)
            partidas = copy.deepcopy(ses.get("partidas") or {})
            prev_item = partidas.get(request.codigo_producto)
            if request.expected_version != current_version:
                raise ConflictoConcurrenciaError(
                    sesion_id=sesion_id,
                    expected_version=request.expected_version,
                    server_version=current_version,
                    codigo_producto=request.codigo_producto,
                    server_item=prev_item,
                )

            if not prev_item:
                raise CapturaMovilError(
                    f"No existe captura previa para el SKU '{request.codigo_producto}' en la sesión {sesion_id}.",
                    status_code=404,
                    code="SKU_NO_CAPTURADO",
                )

            now = _utc_now()
            prev_base = float(prev_item.get("cantidad_base", 0.0))
            new_base = _normalize_quantity_base(request.cantidad_reconteo, request.factor_conversion)
            next_ronda = int(prev_item.get("ronda_reconteo", 1)) + 1

            recount_entry = {
                "ronda": next_ronda,
                "codigo_producto": request.codigo_producto,
                "cantidad_anterior": float(prev_item.get("cantidad_capturada", 0.0)),
                "unidad_anterior": prev_item.get("unidad_captura"),
                "cantidad_base_anterior": prev_base,
                "cantidad_nueva": float(request.cantidad_reconteo),
                "unidad_nueva": request.unidad_captura,
                "unidad_base": request.unidad_base,
                "factor_conversion": float(request.factor_conversion),
                "cantidad_base_nueva": new_base,
                "delta_base": round(new_base - prev_base, 6),
                "motivo": request.motivo,
                "usuario_id": actor_id,
                "usuario_sql_id": int(actor_sql_id),
                "usuario_email": actor_email,
                "client_event_id": request.client_event_id,
                "registrado_en_utc": now,
            }

            prev_item["cantidad_capturada"] = float(request.cantidad_reconteo)
            prev_item["unidad_captura"] = request.unidad_captura
            prev_item["unidad_base"] = request.unidad_base
            prev_item["factor_conversion"] = float(request.factor_conversion)
            prev_item["es_presentacion"] = bool(float(request.factor_conversion) != 1.0)
            prev_item["cantidad_base"] = new_base
            prev_item["valor_total_mxn"] = round(new_base * float(prev_item.get("costo_unitario", 0.0)), 4)
            prev_item["ronda_reconteo"] = next_ronda
            prev_item["requiere_reconteo"] = not bool(request.resolver_alerta_reconteo)
            prev_item["ultimo_reconteo_por_id"] = actor_id
            prev_item["ultimo_reconteo_en_utc"] = now
            prev_item["actualizado_en_utc"] = now
            partidas[request.codigo_producto] = prev_item

            historial = list(ses.get("historial_reconteos") or [])
            historial.append(recount_entry)

            capturadores = set(str(x) for x in (ses.get("capturadores_ids") or []) if str(x))
            capturadores.add(str(actor_id))

            eventos_aplicados[request.client_event_id] = {
                "op": "RECONTEO",
                "codigo_producto": request.codigo_producto,
                "fingerprint": fp,
                "applied_at_utc": now,
                "version": current_version + 1,
            }

            any_recount_pending = any(bool(p.get("requiere_reconteo")) for p in partidas.values())
            ses["partidas"] = partidas
            ses["historial_reconteos"] = historial
            ses["eventos_aplicados"] = eventos_aplicados
            ses["capturadores_ids"] = sorted(capturadores)
            ses["estado"] = (
                EstadoSesionCaptura.EN_RECONTEO.value
                if any_recount_pending
                else EstadoSesionCaptura.PENDIENTE_CIERRE.value
            )
            ses["version"] = current_version + 1
            ses["actualizado_en_utc"] = now

            saved = await self._guardar_sesion_cas(
                ses,
                expected_version=current_version,
                codigo_producto=request.codigo_producto,
                auth_context={
                    "actor_id": actor_id,
                    "actor_sql_id": actor_sql_id,
                    "unidad_negocio_pk": ses["unidad_negocio_pk"],
                },
            )
            return {
                "idempotent_replay": False,
                "reconteo": recount_entry,
                "sesion": _enrich_session_view(saved),
            }

    async def cerrar_sesion_autorizada(
        self,
        sesion_id: str,
        request: CerrarSesionCapturaRequest,
        *,
        actor_id: str,
        actor_sql_id: int,
        actor_email: str,
    ) -> Dict[str, Any]:
        async with self._lock_for(f"ses:{sesion_id}"):
            ses = await self.repo.obtener_sesion(sesion_id)
            if not ses:
                raise SesionNoEncontradaError(sesion_id)

            cierre_existente = ses.get("cierre")
            if ses.get("estado") in {EstadoSesionCaptura.CERRADA.value, EstadoSesionCaptura.CONCILIADA.value}:
                if isinstance(cierre_existente, dict) and cierre_existente.get("idempotency_key") == request.idempotency_key:
                    return {
                        "idempotent_replay": True,
                        "sesion": _enrich_session_view(ses),
                    }
                raise TransicionSesionInvalidaError(
                    f"La sesión {sesion_id} ya se encuentra en estado '{ses.get('estado')}'."
                )

            if ses.get("estado") == EstadoSesionCaptura.CANCELADA.value:
                raise TransicionSesionInvalidaError("No se puede cerrar una sesión cancelada.")

            current_version = int(ses.get("version") or 1)
            if request.expected_version != current_version:
                raise ConflictoConcurrenciaError(
                    sesion_id=sesion_id,
                    expected_version=request.expected_version,
                    server_version=current_version,
                )

            partidas = ses.get("partidas") or {}
            if not partidas:
                raise CapturaMovilError(
                    "No es posible autorizar el cierre de una sesión sin partidas capturadas.",
                    status_code=400,
                    code="SESION_VACIA",
                )

            pendientes_reconteo = [
                p["codigo_producto"] for p in partidas.values() if bool(p.get("requiere_reconteo"))
            ]
            if pendientes_reconteo:
                raise CapturaMovilError(
                    f"Existen {len(pendientes_reconteo)} productos con reconteo pendiente antes del cierre.",
                    status_code=409,
                    code="RECONTEOS_PENDIENTES",
                    detail={
                        "code": "RECONTEOS_PENDIENTES",
                        "message": "Resuelva todos los reconteos pendientes antes de autorizar el cierre.",
                        "codigos_pendientes": sorted(pendientes_reconteo),
                    },
                )

            # Segregación de Funciones (SoD): el autorizador de cierre no puede haber sido capturador (id, email ni sql_id)
            capturadores = {str(c) for c in (ses.get("capturadores_ids") or []) if str(c)}
            capturadores_emails = {
                str(p.get("capturado_por_email") or "").strip().lower()
                for p in partidas.values()
                if p.get("capturado_por_email")
            }
            capturadores_sql_ids = {
                int(p.get("capturado_por_sql_id"))
                for p in partidas.values()
                if p.get("capturado_por_sql_id") is not None
            }
            for rec_ev in ses.get("historial_reconteos") or []:
                if isinstance(rec_ev, Mapping) and rec_ev.get("usuario_sql_id") is not None:
                    capturadores_sql_ids.add(int(rec_ev["usuario_sql_id"]))
            if (
                str(actor_id) in capturadores
                or actor_email.strip().lower() in capturadores_emails
                or int(actor_sql_id) in capturadores_sql_ids
            ):
                raise SegregacionFuncionesError(
                    "Segregación de funciones (SoD): el usuario que capturó o recontó la sesión no puede autorizar su propio cierre."
                )

            now = _utc_now()
            snapshot_before = copy.deepcopy(ses)
            ses["estado"] = EstadoSesionCaptura.CERRADA.value
            ses["version"] = current_version + 1
            ses["actualizado_en_utc"] = now
            ses["cierre"] = {
                "idempotency_key": request.idempotency_key,
                "autorizado_por_id": actor_id,
                "autorizado_por_sql_id": int(actor_sql_id),
                "autorizado_por_email": actor_email,
                "comentario_cierre": request.comentario_cierre,
                "cerrado_en_utc": now,
                "sobrescribe_sync_canonico": False,
                "origen": OrigenCaptura.CAPTURA_MOVIL_PROVISIONAL.value,
            }

            try:
                saved = await self._guardar_sesion_cas(
                    ses,
                    expected_version=current_version,
                    auth_context={
                        "actor_id": actor_id,
                        "actor_sql_id": actor_sql_id,
                        "unidad_negocio_pk": ses["unidad_negocio_pk"],
                    },
                )
            except ConflictoConcurrenciaError:
                # NUNCA ejecutar rollback compensatorio sobre una versión más reciente en servidor
                raise
            except Exception as exc:
                # Rollback compensatorio explícito si fallara persistencia posterior
                try:
                    await self.repo.guardar_sesion(snapshot_before)
                except Exception:
                    pass
                raise CapturaMovilError(
                    f"Fallo en cierre autorizado; se preservó estado previo: {str(exc)[:180]}",
                    status_code=500,
                    code="CIERRE_ROLLBACK",
                ) from exc

            return {
                "idempotent_replay": False,
                "sesion": _enrich_session_view(saved),
            }

    async def conciliar_con_m4(
        self,
        sesion_id: str,
        request: ConciliarM4Request,
        *,
        actor_id: str,
        actor_sql_id: int,
        actor_email: str,
    ) -> Dict[str, Any]:
        """Concilia una sesión cerrada contra líneas teóricas M4 sin alterar Compras_Inventarios_Fisicos_Sync."""
        async with self._lock_for(f"ses:{sesion_id}"):
            ses = await self.repo.obtener_sesion(sesion_id)
            if not ses:
                raise SesionNoEncontradaError(sesion_id)

            if ses.get("estado") != EstadoSesionCaptura.CERRADA.value:
                raise TransicionSesionInvalidaError(
                    f"Solo una sesión en estado CERRADA puede conciliarse con M4 (actual: {ses.get('estado')})."
                )

            current_version = int(ses.get("version") or 1)
            if request.expected_version != current_version:
                raise ConflictoConcurrenciaError(
                    sesion_id=sesion_id,
                    expected_version=request.expected_version,
                    server_version=current_version,
                )

            partidas: Dict[str, Any] = ses.get("partidas") or {}
            teoricas_map = {ln.codigo_producto: ln for ln in request.lineas_teoricas}
            all_codes = sorted(set(partidas.keys()) | set(teoricas_map.keys()))

            diferencias: List[Dict[str, Any]] = []
            valor_total_diferencias = 0.0
            for code in all_codes:
                cap = partidas.get(code)
                teo = teoricas_map.get(code)
                if teo is not None:
                    teorico = round(
                        float(teo.inv_inicial) + float(teo.entradas) - float(teo.salidas) - float(teo.consumo),
                        6,
                    )
                    costo = float(teo.costo_unitario)
                    unidad_base = teo.unidad_base
                    nombre = teo.nombre_producto or (cap or {}).get("nombre_producto") or code
                else:
                    teorico = 0.0
                    costo = float((cap or {}).get("costo_unitario", 0.0))
                    unidad_base = str((cap or {}).get("unidad_base") or "PZA")
                    nombre = str((cap or {}).get("nombre_producto") or code)

                # Invariante #6: cantidad 0 contada es existencia física 0.0 válida; nunca omitir SKU
                fisico_base = float(cap.get("cantidad_base", 0.0)) if cap is not None else 0.0
                if cap is not None and str(cap.get("unidad_base") or "").strip().upper() != unidad_base.strip().upper():
                    raise CapturaMovilError(
                        f"Unidad base incompatible para SKU {code}: captura '{cap.get('unidad_base')}' vs M4 '{unidad_base}'.",
                        status_code=422,
                        code="UNIDAD_BASE_INCOMPATIBLE",
                    )

                diff_qty = round(fisico_base - teorico, 6)
                diff_val = round(diff_qty * costo, 4)
                valor_total_diferencias = round(valor_total_diferencias + diff_val, 4)
                diferencias.append(
                    {
                        "codigo_producto": code,
                        "nombre_producto": nombre,
                        "unidad_base": unidad_base,
                        "inventario_teorico_base": teorico,
                        "inventario_fisico_provisional_base": fisico_base,
                        "diferencia_cantidad": diff_qty,
                        "costo_unitario": costo,
                        "diferencia_valor_mxn": diff_val,
                        "contado_explicitamente": cap is not None,
                        "ronda_reconteo": int((cap or {}).get("ronda_reconteo", 0)),
                    }
                )

            now = _utc_now()
            snapshot_before = copy.deepcopy(ses)
            conciliacion = {
                "workflow_id": request.workflow_id,
                "conciliado_por_id": actor_id,
                "conciliado_por_sql_id": int(actor_sql_id),
                "conciliado_por_email": actor_email,
                "conciliado_en_utc": now,
                "total_skus_evaluados": len(diferencias),
                "total_skus_con_diferencia": sum(1 for d in diferencias if abs(d["diferencia_cantidad"]) > 1e-6),
                "valor_total_diferencias_mxn": valor_total_diferencias,
                "preserva_sync_canonico": True,
                "diferencias": diferencias,
            }
            ses["conciliacion_m4"] = conciliacion
            ses["estado"] = EstadoSesionCaptura.CONCILIADA.value
            ses["version"] = current_version + 1
            ses["actualizado_en_utc"] = now

            try:
                saved = await self._guardar_sesion_cas(
                    ses,
                    expected_version=current_version,
                    auth_context={
                        "actor_id": actor_id,
                        "actor_sql_id": actor_sql_id,
                        "unidad_negocio_pk": ses["unidad_negocio_pk"],
                    },
                )
            except ConflictoConcurrenciaError:
                raise
            except Exception as exc:
                try:
                    await self.repo.guardar_sesion(snapshot_before)
                except Exception:
                    pass
                raise CapturaMovilError(
                    f"Fallo conciliando con M4; rollback compensatorio ejecutado: {str(exc)[:180]}",
                    status_code=500,
                    code="CONCILIACION_ROLLBACK",
                ) from exc

            return {
                "conciliacion": conciliacion,
                "sesion": _enrich_session_view(saved),
            }

    async def cancelar_sesion(
        self,
        sesion_id: str,
        request: CancelarSesionCapturaRequest,
        *,
        actor_id: str,
        actor_sql_id: int,
        actor_email: str,
    ) -> Dict[str, Any]:
        async with self._lock_for(f"ses:{sesion_id}"):
            ses = await self.repo.obtener_sesion(sesion_id)
            if not ses:
                raise SesionNoEncontradaError(sesion_id)

            if ses.get("estado") in {EstadoSesionCaptura.CERRADA.value, EstadoSesionCaptura.CONCILIADA.value}:
                raise TransicionSesionInvalidaError(
                    f"No se puede cancelar una sesión en estado '{ses.get('estado')}'."
                )
            if ses.get("estado") == EstadoSesionCaptura.CANCELADA.value:
                return {"idempotent_replay": True, "sesion": _enrich_session_view(ses)}

            current_version = int(ses.get("version") or 1)
            if request.expected_version != current_version:
                raise ConflictoConcurrenciaError(
                    sesion_id=sesion_id,
                    expected_version=request.expected_version,
                    server_version=current_version,
                )

            now = _utc_now()
            ses["estado"] = EstadoSesionCaptura.CANCELADA.value
            ses["version"] = current_version + 1
            ses["actualizado_en_utc"] = now
            ses["cancelacion"] = {
                "motivo": request.motivo,
                "cancelado_por_id": actor_id,
                "cancelado_por_sql_id": int(actor_sql_id),
                "cancelado_por_email": actor_email,
                "cancelado_en_utc": now,
            }
            saved = await self._guardar_sesion_cas(
                ses,
                expected_version=current_version,
                auth_context={
                    "actor_id": actor_id,
                    "actor_sql_id": actor_sql_id,
                    "unidad_negocio_pk": ses["unidad_negocio_pk"],
                },
            )
            return {"idempotent_replay": False, "sesion": _enrich_session_view(saved)}
