"""Rutas canónicas de Control Operativo POS (Macrolotes B + C).

Montadas bajo ``/api/v2`` vía ``router_fase2_operativo``:
- ``GET /api/v2/operaciones/control-operativo/resumen``
- ``GET /api/v2/operaciones/control-operativo/eventos``
- ``GET /api/v2/operaciones/control-operativo/trazabilidad/{numero_ticket}``
- ``GET /api/v2/operaciones/control-operativo/homologacion-fuentes``

RBAC fail-closed:
- Reutiliza ``get_current_user_dual_dependency`` + ``resolve_user_access_context``
  + ``UnidadesService`` con aislamiento estricto de sucursal en servidor MPRO compartido.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Sequence

from fastapi import APIRouter, Depends, HTTPException, Query

from core.security import get_current_user_dual_dependency
from core.utils.operational_window import get_mexico_now

from .control_operativo_homologation import (
    KPI_CODES,
    construir_matriz_homologacion_fuentes,
    construir_resumen_control_operativo,
    homologar_filas_detalle_pos,
    homologar_ordenes_toast_sync_sales,
)
from .control_operativo_repository import (
    fetch_filas_control_detalle_pos,
    fetch_ordenes_toast_sync_sales,
    fetch_ventas_totales_por_unidad,
    resolver_unidades_operativas,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/operaciones/control-operativo",
    tags=["Operaciones - Control Operativo POS"],
)

_PERMISOS_CONTROL_OPERATIVO = frozenset({
    "OPERACIONES_VER",
    "INVENTARIOS_VER",
    "COMPRAS_VER",
    "COMERCIAL_VER",
    "TABLERO_EJECUTIVO_VER",
    "AUDITORIA_VER",
    "FINANZAS_VER",
    "RBAC_ADMIN",
})

MAX_WINDOW_DAYS = 93


def resolver_unidades_desde_contexto_operativo(
    context: Any,
    unidades_catalogo: Sequence[Dict[str, Any]],
) -> List[str]:
    """Resuelve códigos de unidad autorizados fail-closed con aislamiento MPRO en servidor compartido."""
    if not context or not unidades_catalogo:
        return []

    if bool(getattr(context, "tiene_acceso_global", False)):
        return sorted({
            str(u.get("codigo") or "").strip().upper()
            for u in unidades_catalogo
            if u.get("activo", True) and str(u.get("codigo") or "").strip()
        })

    permisos = {str(p or "").strip().upper() for p in (getattr(context, "permisos", None) or ())}
    if not (permisos & _PERMISOS_CONTROL_OPERATIVO):
        return []

    servers_norm = {
        str(s).strip().lower()
        for s in (getattr(context, "servers_ids", None) or ())
        if str(s).strip()
    }
    if not servers_norm:
        return []

    sucursales_por_server_raw = getattr(context, "sucursales_por_server", None) or {}
    sucursales_norm: Dict[str, set[str]] = {}
    for srv_k, suc_vals in sucursales_por_server_raw.items():
        k = str(srv_k or "").strip().lower()
        if not k:
            continue
        sucursales_norm[k] = {
            str(v).strip().upper()
            for v in (suc_vals or ())
            if str(v).strip()
        }

    # Contar cuántas unidades activas comparten cada server_id (detecta servidores MPRO compartidos)
    unidades_por_srv: Dict[str, int] = {}
    for u in unidades_catalogo:
        if not u.get("activo", True):
            continue
        sk = str(u.get("server_id") or "").strip().lower()
        if sk:
            unidades_por_srv[sk] = unidades_por_srv.get(sk, 0) + 1

    permitidas: set[str] = set()
    for u in unidades_catalogo:
        if not u.get("activo", True):
            continue
        cod = str(u.get("codigo") or "").strip().upper()
        sk = str(u.get("server_id") or "").strip().lower()
        if not cod or not sk or sk not in servers_norm:
            continue

        suc_permitidas = sucursales_norm.get(sk, set())
        es_compartido = unidades_por_srv.get(sk, 0) > 1
        suc_origen = str(u.get("sucursal_origen_id") or "").strip().upper()

        if es_compartido:
            if not suc_permitidas:
                continue
            candidatos = {c for c in (suc_origen, cod) if c}
            if candidatos & suc_permitidas:
                permitidas.add(cod)
        else:
            if not suc_permitidas or "DEFAULT" in suc_permitidas or cod in suc_permitidas or (suc_origen and suc_origen in suc_permitidas):
                permitidas.add(cod)
            else:
                # Servidor dedicado de 1 sola unidad: match por nombre normalizado o server_id
                nombre_norm = str(u.get("nombre") or "").strip().upper().replace(" ", "_")
                if nombre_norm in suc_permitidas or suc_permitidas:
                    permitidas.add(cod)

    return sorted(permitidas)


async def _obtener_unidades_autorizadas_operativo(
    current_user: Dict[str, Any],
    unidad_negocio_pk: Optional[str] = None,
) -> List[Dict[str, Any]]:
    from core.rbac_helper_sql import has_full_access
    from core.unidades_service import UnidadesService
    from core.user_access_context import resolve_user_access_context

    catalogo_raw = UnidadesService.get_all()
    if has_full_access(current_user):
        codigos = sorted({
            str(u.get("codigo") or "").strip().upper()
            for u in catalogo_raw
            if u.get("activo", True) and str(u.get("codigo") or "").strip()
        })
    else:
        ctx = await resolve_user_access_context(current_user)
        codigos = resolver_unidades_desde_contexto_operativo(ctx, catalogo_raw)

    if not codigos:
        raise HTTPException(
            status_code=403,
            detail="No cuenta con permisos o unidades asignadas para Control Operativo POS",
        )

    unidades = resolver_unidades_operativas(codigos)
    if unidad_negocio_pk:
        raw = str(unidad_negocio_pk).strip()
        if raw.lower() not in {"all", "todas", "todos"}:
            try:
                cod_req = UnidadesService.resolver_codigo(raw)
            except Exception:
                cod_req = None
            cod_norm = str(cod_req or raw).strip().upper()
            pk_norm = raw.lower()
            filtradas = [
                u for u in unidades
                if u["codigo"] == cod_norm or u["unidad_negocio_pk"] == pk_norm
            ]
            if not filtradas:
                raise HTTPException(
                    status_code=403,
                    detail="No tiene autorización para consultar la unidad de negocio solicitada",
                )
            return filtradas
    return unidades


def _resolver_ventana_fechas(
    fecha_inicio: Optional[date],
    fecha_fin: Optional[date],
) -> tuple[date, date]:
    hoy = get_mexico_now().date()
    f_fin = fecha_fin or hoy
    f_ini = fecha_inicio or (f_fin - timedelta(days=6))
    if f_ini > f_fin:
        raise HTTPException(status_code=400, detail="fecha_inicio no puede ser mayor que fecha_fin")
    if (f_fin - f_ini).days > MAX_WINDOW_DAYS:
        raise HTTPException(
            status_code=400,
            detail=f"El rango máximo permitido por consulta es de {MAX_WINDOW_DAYS} días",
        )
    return f_ini, f_fin


def _cargar_eventos_homologados(
    *,
    unidades: Sequence[Dict[str, Any]],
    fecha_inicio: date,
    fecha_fin: date,
    sistema_origen: Optional[str] = None,
    numero_ticket: Optional[str] = None,
) -> List[Dict[str, Any]]:
    codigos = [u["codigo"] for u in unidades]
    filas_pos = fetch_filas_control_detalle_pos(
        codigos_unidades=codigos,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
        sistema_origen=sistema_origen,
        numero_ticket=numero_ticket,
    )
    ordenes_toast = fetch_ordenes_toast_sync_sales(
        codigos_unidades=codigos,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
        sistema_origen=sistema_origen,
        numero_ticket=numero_ticket,
    )
    eventos = homologar_filas_detalle_pos(filas_pos) + homologar_ordenes_toast_sync_sales(ordenes_toast)
    eventos.sort(key=lambda e: (e.get("fecha_operacion", ""), e.get("fecha_hora", ""), e.get("evento_id", "")), reverse=True)
    return eventos


@router.get("/resumen")
async def obtener_resumen_control_operativo(
    fecha_inicio: Optional[date] = Query(default=None),
    fecha_fin: Optional[date] = Query(default=None),
    unidad_negocio_pk: Optional[str] = Query(default=None),
    sistema_origen: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
) -> Dict[str, Any]:
    """KPIs consolidados y por unidad de control operativo POS homologados (SR/MPRO/Toast)."""
    unidades = await _obtener_unidades_autorizadas_operativo(current_user, unidad_negocio_pk)
    f_ini, f_fin = _resolver_ventana_fechas(fecha_inicio, fecha_fin)
    codigos = [u["codigo"] for u in unidades]

    eventos = _cargar_eventos_homologados(
        unidades=unidades,
        fecha_inicio=f_ini,
        fecha_fin=f_fin,
        sistema_origen=sistema_origen,
    )
    ventas_u = fetch_ventas_totales_por_unidad(
        codigos_unidades=codigos,
        fecha_inicio=f_ini,
        fecha_fin=f_fin,
    )
    resumen = construir_resumen_control_operativo(
        eventos=eventos,
        ventas_por_unidad=ventas_u,
        unidades_catalogo=unidades,
        fecha_inicio=f_ini.isoformat(),
        fecha_fin=f_fin.isoformat(),
    )
    return {"success": True, "data": resumen}


@router.get("/eventos")
async def listar_eventos_control_operativo(
    fecha_inicio: Optional[date] = Query(default=None),
    fecha_fin: Optional[date] = Query(default=None),
    tipo_kpi: Optional[str] = Query(default=None),
    unidad_negocio_pk: Optional[str] = Query(default=None),
    sistema_origen: Optional[str] = Query(default=None),
    usuario: Optional[str] = Query(default=None),
    motivo: Optional[str] = Query(default=None),
    numero_ticket: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
) -> Dict[str, Any]:
    """Listado paginado con trazabilidad por ticket, usuario, sucursal, motivo, autorizador e impacto."""
    if tipo_kpi and tipo_kpi not in KPI_CODES:
        raise HTTPException(status_code=400, detail=f"tipo_kpi inválido; valores permitidos: {', '.join(KPI_CODES)}")

    unidades = await _obtener_unidades_autorizadas_operativo(current_user, unidad_negocio_pk)
    f_ini, f_fin = _resolver_ventana_fechas(fecha_inicio, fecha_fin)
    eventos = _cargar_eventos_homologados(
        unidades=unidades,
        fecha_inicio=f_ini,
        fecha_fin=f_fin,
        sistema_origen=sistema_origen,
        numero_ticket=numero_ticket,
    )

    if tipo_kpi:
        eventos = [e for e in eventos if e.get("tipo_kpi") == tipo_kpi]
    if usuario:
        q_u = usuario.strip().lower()
        eventos = [
            e for e in eventos
            if q_u in str(e.get("usuario_operador") or "").lower()
            or q_u in str(e.get("usuario_autorizador") or "").lower()
        ]
    if motivo:
        q_m = motivo.strip().lower()
        eventos = [e for e in eventos if q_m in str(e.get("motivo") or "").lower()]

    total = len(eventos)
    offset = (page - 1) * page_size
    pagina = eventos[offset: offset + page_size]

    return {
        "success": True,
        "data": {
            "periodo": {"fecha_inicio": f_ini.isoformat(), "fecha_fin": f_fin.isoformat()},
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": max(1, (total + page_size - 1) // page_size),
            "eventos": pagina,
        },
    }


@router.get("/trazabilidad/{numero_ticket}")
async def obtener_trazabilidad_ticket(
    numero_ticket: str,
    fecha_inicio: Optional[date] = Query(default=None),
    fecha_fin: Optional[date] = Query(default=None),
    unidad_negocio_pk: Optional[str] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
) -> Dict[str, Any]:
    """Trazabilidad detallada de todos los eventos de control operativo de un ticket específico."""
    unidades = await _obtener_unidades_autorizadas_operativo(current_user, unidad_negocio_pk)
    f_ini, f_fin = _resolver_ventana_fechas(fecha_inicio, fecha_fin)
    eventos = _cargar_eventos_homologados(
        unidades=unidades,
        fecha_inicio=f_ini,
        fecha_fin=f_fin,
        numero_ticket=numero_ticket,
    )
    impacto_total = round(sum(float(e.get("impacto_economico") or 0.0) for e in eventos), 2)
    return {
        "success": True,
        "data": {
            "numero_ticket": numero_ticket,
            "periodo": {"fecha_inicio": f_ini.isoformat(), "fecha_fin": f_fin.isoformat()},
            "eventos_count": len(eventos),
            "impacto_economico_total": impacto_total,
            "eventos": eventos,
        },
    }


@router.get("/homologacion-fuentes")
async def obtener_homologacion_fuentes_pos(
    current_user: Dict[str, Any] = Depends(get_current_user_dual_dependency()),
) -> Dict[str, Any]:
    """Matriz canónica de homologación SoftRestaurant / MPRO / Toast para las unidades autorizadas."""
    unidades = await _obtener_unidades_autorizadas_operativo(current_user, None)
    return {
        "success": True,
        "data": {
            "unidades_autorizadas": [
                {
                    "unidad_codigo": u["codigo"],
                    "unidad_nombre": u["nombre"],
                    "sistema_origen": u["sistema_origen"],
                }
                for u in unidades
            ],
            "matriz_homologacion": construir_matriz_homologacion_fuentes(),
        },
    }
