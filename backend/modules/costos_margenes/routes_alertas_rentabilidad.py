"""
Endpoints de Alertas de Rentabilidad (8 alertas) e Impacto Económico (Macrolote K).
Montado bajo /api/costos-margenes mediante __init__.py sin modificar server.py ni routes.py.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool

from core.security import get_current_user
from core.corporate_filters.request_resolver import resolve_authorized_unidad_scope
from modules.costos_margenes.alertas_rentabilidad_service import (
    calcular_impacto_economico_macrolote_k,
    obtener_ventas_netas_periodo_comparable,
)
from modules.costos_margenes.configuracion_repository import resolver_configuracion_efectiva
from modules.costos_margenes.reglas_margen_service import obtener_umbrales
from modules.costos_margenes.repository import get_productos_con_costos, get_sync_status
from modules.costos_margenes.routes import (
    COSTOS_MARGENES_VER,
    _get_sql_usuario_id,
    _resolver_margen_efectivo_productos,
    _verify_costos_margenes_access,
)

router = APIRouter(tags=["Costos y Márgenes - Alertas e Impacto K"])


@router.get("/alertas-rentabilidad/impacto-economico")
async def obtener_alertas_e_impacto_economico(
    unidad: str = Query(..., min_length=1, description="Unidad de negocio canónica (código o PK)"),
    fecha_inicio: Optional[date] = Query(None, description="Inicio de periodo comparable (YYYY-MM-DD)"),
    fecha_fin: Optional[date] = Query(None, description="Fin de periodo comparable (YYYY-MM-DD)"),
    horizonte_estimacion_dias: int = Query(30, ge=1, le=365),
    umbral_variacion_costo_pct: Optional[float] = Query(None, gt=0, le=500),
    solo_con_receta: bool = Query(True),
    limit: int = Query(100, ge=1, le=500),
    current_user: dict = Depends(get_current_user),
):
    """
    Evalúa las 8 alertas de rentabilidad y calcula impacto económico real (Macrolote K)
    respetando RBAC canónico por unidad/empresa y sin inventar umbrales ni ventas hipotéticas.
    """
    _verify_costos_margenes_access(current_user, COSTOS_MARGENES_VER)
    scope = await resolve_authorized_unidad_scope(current_user, COSTOS_MARGENES_VER, unidad)
    if scope.access_denied or not scope.unidad_pk or not scope.server_id:
        raise HTTPException(
            status_code=403,
            detail={
                "error": "ALCANCE_DENEGADO",
                "mensaje": "No tiene acceso a la unidad solicitada",
                "permiso_requerido": COSTOS_MARGENES_VER,
            },
        )

    hoy = date.today()
    f_fin = fecha_fin or hoy
    f_ini = fecha_inicio or (f_fin - timedelta(days=29))
    if f_ini > f_fin:
        raise HTTPException(status_code=422, detail="fecha_inicio no puede ser mayor que fecha_fin")
    dias_periodo = (f_fin - f_ini).days + 1
    if dias_periodo > 366:
        raise HTTPException(status_code=422, detail="El periodo comparable máximo es de 366 días")

    productos, _ = await run_in_threadpool(
        get_productos_con_costos,
        unidad_negocio_pk=scope.unidad_pk,
        servidor_id=scope.server_id,
        page=1,
        page_size=2000,
        solo_con_receta=solo_con_receta,
    )
    productos_con_margen = _resolver_margen_efectivo_productos(
        productos,
        unidad_pk=scope.unidad_pk,
        servidor_id=scope.server_id,
        current_user=current_user,
    )
    config_ef = await run_in_threadpool(
        resolver_configuracion_efectiva,
        str(scope.unidad_pk),
        usuario_id=_get_sql_usuario_id(current_user),
    )
    if config_ef:
        for p in productos_con_margen:
            p["multiplo_redondeo"] = config_ef.get("multiplo_redondeo")
            p["metodo_redondeo"] = config_ef.get("metodo_redondeo")

    unidad_codigo = getattr(scope, "unidad_codigo", None) or unidad
    ventas_map = await run_in_threadpool(
        obtener_ventas_netas_periodo_comparable,
        unidad_codigo=str(unidad_codigo),
        fecha_inicio=f_ini,
        fecha_fin=f_fin,
    )
    umbrales = await run_in_threadpool(obtener_umbrales)
    sync_st = await run_in_threadpool(get_sync_status, scope.server_id, scope.unidad_pk)
    desactualizado = not bool((sync_st or {}).get("sync_completo", True))

    resultado = calcular_impacto_economico_macrolote_k(
        productos_con_margen,
        ventas_map,
        dias_periodo=dias_periodo,
        horizonte_estimacion_dias=horizonte_estimacion_dias,
        umbrales_severidad=umbrales,
        umbral_variacion_costo_pct=Decimal(str(umbral_variacion_costo_pct)) if umbral_variacion_costo_pct is not None else None,
        datos_desactualizados=desactualizado,
    )
    resultado["unidad"] = str(unidad_codigo)
    resultado["unidad_negocio_pk"] = str(scope.unidad_pk)
    resultado["fecha_inicio"] = f_ini.isoformat()
    resultado["fecha_fin"] = f_fin.isoformat()
    resultado["productos_priorizados"] = resultado["productos_priorizados"][:limit]
    return resultado
