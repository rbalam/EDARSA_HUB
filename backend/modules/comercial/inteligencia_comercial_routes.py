"""
EDARSA HUB - Portal Inteligencia Comercial Fase 1
=================================================
Endpoints SQL-first para dashboard ejecutivo.

Reglas:
- Lee EDARSAHUB SQL Server EXCLUSIVAMENTE.
- Usa KPIsCanonicosService como servicio canónico único
- Usa SP canónico: Sp_Validar_Inteligencia_Comercial_Status
- No consulta SoftRestaurant/MPRO en vivo desde dashboard.
- No usa MongoDB como fuente de datos comerciales.
- No crea ni modifica datos.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional
import logging
import os

import pytds
from fastapi import APIRouter, Depends, HTTPException, Query

from core.security import get_current_user
from core.config.edarsahub_config import get_edarsahub_sql_config
from core.kpis_canonicos import KPIsCanonicosService

# P2-01 Config Central
def _get_edarsahub_config_dict() -> dict:
    cfg = get_edarsahub_sql_config()
    return {'host': cfg.host, 'port': cfg.port, 'database': cfg.database, 'username': cfg.user, 'password': cfg.password}



logger = logging.getLogger(__name__)
router = APIRouter(prefix="/comercial/inteligencia", tags=["comercial-inteligencia"])


# ============================================================
# UTILIDADES
# ============================================================

def _json_safe(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def _rows_to_dicts(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{k: _json_safe(v) for k, v in row.items()} for row in rows]


def _get_edarsahub_sql_connection():
    """
    Conexión central a EDARSAHUB SQL usando config centralizado.
    P2-01: Migrado a core.config.edarsahub_config
    """
    cfg = get_edarsahub_sql_config()
    return pytds.connect(
        server=cfg.host,
        port=cfg.port,
        database=cfg.database,
        user=cfg.user,
        password=cfg.password,
        timeout=30,
        login_timeout=30,
        as_dict=True,
    )


def _query(sql: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Ejecuta query de solo lectura contra EDARSAHUB SQL."""
    try:
        with _get_edarsahub_sql_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params or {})
                rows = cur.fetchall() or []
                return _rows_to_dicts(rows)
    except Exception as exc:
        logger.exception("Error consultando EDARSAHUB SQL Inteligencia Comercial")
        raise HTTPException(status_code=500, detail=f"Error SQL Inteligencia Comercial: {str(exc)[:300]}")


def _exec_sp(sp_name: str) -> List[Dict[str, Any]]:
    """Ejecuta un Stored Procedure de EDARSAHUB SQL."""
    try:
        with _get_edarsahub_sql_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(f"EXEC dbo.{sp_name}")
                rows = cur.fetchall() or []
                return _rows_to_dicts(rows)
    except Exception as exc:
        logger.exception(f"Error ejecutando SP {sp_name}")
        raise HTTPException(status_code=500, detail=f"Error SP {sp_name}: {str(exc)[:300]}")




# V1_0_INTELIGENCIA_CANONICA
def _fecha_iso(value: date) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _hasta_exclusivo(fecha_fin: date) -> str:
    return (fecha_fin + timedelta(days=1)).isoformat()


def _rango_default(fecha_inicio: Optional[date], fecha_fin: Optional[date], dias: int = 30) -> tuple[str, str]:
    fi = fecha_inicio or (date.today() - timedelta(days=dias))
    ff = fecha_fin or date.today()
    return _fecha_iso(fi), _hasta_exclusivo(ff)


def _filtrar_resumen_por_unidad(
    resumen: Dict[str, Any],
    unidad_negocio_nombre: Optional[str],
    desde: str,
    hasta: str
) -> Dict[str, Any]:
    if not unidad_negocio_nombre:
        return resumen

    target = str(unidad_negocio_nombre).strip().upper()
    filtradas = [
        u for u in resumen.get("por_unidad", [])
        if str(u.get("unidad_nombre") or "").strip().upper() == target
        or str(u.get("unidad_codigo") or "").strip().upper() == target
    ]
    return KPIsCanonicosService.resumen_desde_agregados(filtradas, desde, hasta)

# ============================================================
# RBAC / PERMISOS
# ============================================================

def _require_permission(current_user: Dict[str, Any], permission: str = "INTELIGENCIA_COMERCIAL_VER") -> None:
    """
    P0-5 fail-closed: exige permiso funcional activo en RBAC SQL canónico.
    Elimina bypass legacy de ADMIN y fail-open cuando current_user.permissions está vacío.
    """
    if not current_user:
        raise HTTPException(status_code=401, detail="Usuario no autenticado")

    from core.rbac_sql.service import RBACSQLService

    raw_uid = (
        current_user.get("_sql_usuario_id")
        or current_user.get("usuario_id")
        or current_user.get("UsuarioID")
    )
    try:
        usuario_id = int(raw_uid) if raw_uid is not None else None
    except (TypeError, ValueError):
        usuario_id = None

    if not usuario_id:
        raise HTTPException(status_code=401, detail="Identidad SQL no verificada")

    try:
        if RBACSQLService._has_superadmin_role(usuario_id):
            return
        if (
            RBACSQLService.get_permission_scope_by_code(usuario_id, permission)
            or RBACSQLService.get_permission_scope_by_code(usuario_id, "INTELIGENCIA_COMERCIAL_ADMIN")
        ):
            return
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("[INTELIGENCIA_COMERCIAL] Error SQL validando permiso %s: %s", permission, type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail="No fue posible verificar permisos de Inteligencia Comercial en SQL Server",
        )

    raise HTTPException(status_code=403, detail=f"Permiso requerido: {permission}")


# ============================================================
# FILTROS
# ============================================================

def _where_kpis(
    unidad_negocio_nombre: Optional[str],
    fecha_inicio: Optional[date],
    fecha_fin: Optional[date],
    anio: Optional[int],
    mes: Optional[int],
) -> tuple[str, Dict[str, Any]]:
    """Construye WHERE con parámetros seguros (no SQL injection)."""
    where = ["1=1"]
    params: Dict[str, Any] = {}

    if unidad_negocio_nombre:
        where.append("unidad_negocio_nombre = %(unidad)s")
        params["unidad"] = unidad_negocio_nombre
    if fecha_inicio:
        where.append("fecha_operacion >= %(fecha_inicio)s")
        params["fecha_inicio"] = fecha_inicio
    if fecha_fin:
        where.append("fecha_operacion <= %(fecha_fin)s")
        params["fecha_fin"] = fecha_fin
    if anio:
        where.append("anio = %(anio)s")
        params["anio"] = anio
    if mes:
        where.append("mes = %(mes)s")
        params["mes"] = mes

    return " AND ".join(where), params


# ============================================================
# ENDPOINTS
# ============================================================

@router.get("/kpis")
async def get_inteligencia_kpis(
    unidad_negocio_nombre: Optional[str] = Query(default=None),
    fecha_inicio: Optional[date] = Query(default=None),
    fecha_fin: Optional[date] = Query(default=None),
    anio: Optional[int] = Query(default=None),
    mes: Optional[int] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """
    KPIs consolidados desde servicio canónico único.
    Fuente: KPIsCanonicosService -> dbo.Comercial_KPIs_Diarios_v2
    """
    _require_permission(current_user)

    if anio and mes:
        mes_i = int(mes)
        anio_i = int(anio)
        desde = date(anio_i, mes_i, 1)
        hasta = date(anio_i + 1, 1, 1) if mes_i == 12 else date(anio_i, mes_i + 1, 1)
        desde_s, hasta_s = desde.isoformat(), hasta.isoformat()
    else:
        desde_s, hasta_s = _rango_default(fecha_inicio, fecha_fin)

    resumen = KPIsCanonicosService.resumen_periodo(desde_s, hasta_s)
    resumen = _filtrar_resumen_por_unidad(resumen, unidad_negocio_nombre, desde_s, hasta_s)

    data = {
        **(resumen.get("metricas") or {}),
        "fecha_inicio_real": desde_s,
        "fecha_fin_real": resumen.get("periodo", {}).get("hasta_exclusivo"),
        "ultima_sincronizacion": None,
    }

    return {
        "source": "KPIsCanonicosService",
        "source_table": resumen.get("source_table"),
        "data": data,
    }

@router.get("/ventas-comparativo")
async def get_ventas_comparativo(
    unidad_negocio_nombre: Optional[str] = Query(default=None),
    nivel: str = Query(default="dia", pattern="^(dia|mes|anio)$"),
    fecha_inicio: Optional[date] = Query(default=None),
    fecha_fin: Optional[date] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """
    Comparativo de ventas por período desde servicio canónico.
    """
    _require_permission(current_user)

    desde_s, hasta_s = _rango_default(fecha_inicio, fecha_fin)
    data = KPIsCanonicosService.series_periodo(
        desde_s,
        hasta_s,
        nivel=nivel,
        unidad_nombre=unidad_negocio_nombre,
    )

    return {
        "source": "KPIsCanonicosService",
        "nivel": nivel,
        "data": data,
    }

@router.get("/pax")
async def get_pax_inteligencia(
    sucursal_nombre: Optional[str] = Query(default=None),
    fecha_inicio: Optional[date] = Query(default=None),
    fecha_fin: Optional[date] = Query(default=None),
    detalle_mesero: bool = Query(default=False),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    raise HTTPException(
        status_code=410,
        detail={
            "success": False,
            "status": "deprecated",
            "code": "COMERCIAL_INTELIGENCIA_PAX_ENDPOINT_DEPRECATED",
            "message": (
                "Endpoint deshabilitado: dependía de "
                "Sync_PAX_Detalle, una fuente comercial "
                "paralela no autorizada."
            ),
        },
    )

    """
    Detalle de PAX (comensales).
    Fuente: dbo.Sync_PAX_Detalle (tabla sincronizada)
    """
    _require_permission(current_user)
    fecha_inicio = fecha_inicio or (date.today() - timedelta(days=30))
    fecha_fin = fecha_fin or date.today()

    params: Dict[str, Any] = {"fecha_inicio": fecha_inicio, "fecha_fin": fecha_fin}
    where = ["FechaOperacion >= %(fecha_inicio)s", "FechaOperacion <= %(fecha_fin)s"]
    if sucursal_nombre:
        where.append("SucursalNombre = %(sucursal)s")
        params["sucursal"] = sucursal_nombre

    group_cols = "SucursalNombre, Turno, DiaSemana"
    select_mesero = ""
    if detalle_mesero:
        group_cols += ", MeseroID, MeseroNombre"
        select_mesero = ", MeseroID, MeseroNombre"

    sql = f"""
    SELECT
        SucursalNombre,
        Turno,
        DiaSemana
        {select_mesero},
        SUM(ISNULL(NumeroComensales, 0)) AS numero_comensales,
        SUM(ISNULL(VentaCuenta, 0)) AS venta_cuenta,
        CASE WHEN SUM(ISNULL(NumeroComensales, 0)) > 0
             THEN SUM(ISNULL(VentaCuenta, 0)) / SUM(ISNULL(NumeroComensales, 0)) ELSE 0 END AS consumo_promedio_pax,
        AVG(CAST(ISNULL(TiempoMesa, 0) AS FLOAT)) AS tiempo_mesa_promedio,
        MAX(FechaSync) AS ultima_sync
    FROM dbo.Sync_PAX_Detalle
    WHERE {' AND '.join(where)}
    GROUP BY {group_cols}
    ORDER BY SucursalNombre, Turno, DiaSemana;
    """
    return {"source": "Sync_PAX_Detalle", "data": _query(sql, params)}


@router.get("/unidades")
async def get_unidades_inteligencia(current_user: Dict[str, Any] = Depends(get_current_user)):
    """
    Lista de unidades de negocio activas.
    Fuente: dbo.Unidades_Negocio
    """
    _require_permission(current_user)
    sql = """
    SELECT
        codigo,
        nombre,
        system_type,
        server_id,
        activo,
        orden
    FROM dbo.Unidades_Negocio
    WHERE ISNULL(activo, 1) = 1
    ORDER BY ISNULL(orden, 999), nombre;
    """
    return {"source": "Unidades_Negocio", "data": _query(sql)}


@router.get("/sync-status")
async def get_sync_status_inteligencia(current_user: Dict[str, Any] = Depends(get_current_user)):
    """
    Estado de sincronización de fuentes de datos.
    Fuente: dbo.Sp_Validar_Inteligencia_Comercial_Status (SP canónico)
    """
    _require_permission(current_user)

    # Usar el SP canónico
    rows = _exec_sp("Sp_Validar_Inteligencia_Comercial_Status")

    return {
        "source": "Sp_Validar_Inteligencia_Comercial_Status",
        "data": rows
    }


@router.get("/tendencia")
async def get_tendencia_diaria(
    unidad_negocio_nombre: Optional[str] = Query(default=None),
    dias: int = Query(default=30, ge=1, le=365),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """
    Tendencia diaria de ventas desde servicio canónico.
    """
    _require_permission(current_user)

    desde = (date.today() - timedelta(days=dias)).isoformat()
    hasta = (date.today() + timedelta(days=1)).isoformat()
    data = KPIsCanonicosService.series_periodo(
        desde,
        hasta,
        nivel="dia",
        unidad_nombre=unidad_negocio_nombre,
    )

    return {
        "source": "KPIsCanonicosService",
        "data": data,
    }

@router.get("/kpis-por-unidad")
async def get_kpis_por_unidad(
    fecha_inicio: Optional[date] = Query(default=None),
    fecha_fin: Optional[date] = Query(default=None),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """
    KPIs desglosados por unidad desde servicio canónico.
    """
    _require_permission(current_user)

    desde_s, hasta_s = _rango_default(fecha_inicio, fecha_fin)
    resumen = KPIsCanonicosService.resumen_periodo(desde_s, hasta_s)

    data = []
    for u in resumen.get("por_unidad", []):
        metricas = u.get("metricas") or {}
        data.append({
            "unidad_negocio_nombre": u.get("unidad_nombre"),
            "unidad_negocio_id": u.get("unidad_pk"),
            "unidad_codigo": u.get("unidad_codigo"),
            "server_id": u.get("server_id"),
            "dias": u.get("dias"),
            **metricas,
        })

    data = sorted(data, key=lambda x: float(x.get("ventas") or 0), reverse=True)

    return {
        "source": "KPIsCanonicosService",
        "data": data,
    }
