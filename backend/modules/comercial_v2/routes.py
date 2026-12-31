"""
ROUTES V2 - COMERCIAL V2
=========================

Endpoints v2 aislados para Comercial.
Leen EXCLUSIVAMENTE desde EDARSAHUB v2.

NO consultan:
- SQL vivo a SoftRestaurant/MPRO
- MongoDB cache
- Datos demo

FEATURE FLAG:
- COMERCIAL_V2_ENABLED=false (default OFF)
- Endpoints existen pero no reemplazan v1

RBAC:
- Respeta unidades permitidas por usuario
- No hardcodea unidades
"""

from datetime import date, datetime, timedelta, timezone
from typing import Dict, Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query, Request
import asyncio
import logging

# SUBFASE 5 FIX: Usar get_current_user_dual para soportar cookie httpOnly
from core.security import get_current_user_dual_dependency
from core.context_resolver import get_user_unidades_negocio

from .feature_flag import is_comercial_v2_enabled, get_v2_status
from .periodos import proyectar_mes_por_dia_semana
from .repository_readonly import (
    check_v2_health,
    get_kpis_diarios,
    get_kpis_diarios_agregados,
    get_kpis_por_unidad,
    get_kpis_mensuales,
    get_ventas_dia_abiertas,
    get_ultimas_fechas_operacion_abiertas,
    get_comparativos_diarios,
    get_sync_status,
    get_last_sync_by_unidad,
    get_unidades_disponibles,
    _execute_readonly_query
)
from .schemas_api import (
    HealthResponse,
    DashboardResponse,
    KPIsDiariosResponse,
    KPIsMensualesResponse,
    VentasDiaResponse,
    UnidadesResponse,
    SyncStatusResponse,
    MetadataV2
)

logger = logging.getLogger(__name__)

# Router v2 aislado

# ============================================================
# P1 - Helpers unidad negocio PK real + compatibilidad legacy
# ============================================================

def _cv2_resolver_unidad_pk(valor):
    """Resolver PK real desde cualquier valor"""
    try:
        return UnidadesService.resolver_pk(valor)
    except Exception:
        return None

def _cv2_resolver_unidad_codigo(valor):
    """Resolver código desde cualquier valor"""
    try:
        return UnidadesService.resolver_codigo(valor)
    except Exception:
        return None

def _cv2_unidades_codigos_activas():
    """Lista de códigos activos"""
    try:
        return UnidadesService.get_codigos()
    except Exception:
        return []




# ============================================================
# P2-02 - Runtime filters centralizados
# ============================================================

def _resolver_unidad_pk_runtime(valor):
    """Resolver PK usando servicios centralizados"""
    try:
        from core.corporate_filters.service import CorporateFilterService
        return CorporateFilterService.resolver_unidad(valor).get("pk")
    except Exception:
        try:
            from core.unidades_service import UnidadesService
            return UnidadesService.resolver_pk(valor)
        except Exception:
            return None

def _resolver_unidad_codigo_runtime(valor):
    """Resolver código usando servicios centralizados"""
    try:
        from core.corporate_filters.service import CorporateFilterService
        return CorporateFilterService.resolver_unidad(valor).get("codigo")
    except Exception:
        try:
            from core.unidades_service import UnidadesService
            return UnidadesService.resolver_codigo(valor)
        except Exception:
            return None



router = APIRouter(prefix="/comercial", tags=["Comercial V2"])


# =============================================================================
# UNIDADES DE NEGOCIO: Servicio centralizado SQL-First
# =============================================================================
# REFACTORIZADO 2026-06-05: Ya no se usan hardcodes de códigos de unidades.
# Todo se obtiene dinámicamente desde UnidadesService que lee de SQL.

from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
from core.sql_first.db import get_sql_connection

def get_mapeo_kpi_a_canonico() -> dict:
    """
    Obtiene mapeo dinámico de variantes a códigos canónicos.
    Reemplaza el hardcode MAPEO_KPI_A_CODIGO_CANONICO.
    """
    mapeo = {}
    for u in UnidadesService.get_all():
        codigo = u.get('codigo', '')
        nombre = u.get('nombre', '')
        if codigo:
            # Mapeo identidad
            mapeo[codigo] = codigo
            mapeo[codigo.upper()] = codigo
            # Mapeo por nombre
            if nombre:
                mapeo[nombre] = codigo
                mapeo[nombre.upper()] = codigo

    # Agregar variantes legacy conocidas (compatibilidad)
    mapeo.update(UnidadesService._VARIANTES_MAP)
    return mapeo

def get_mapeo_canonico_a_kpi() -> dict:
    """
    Obtiene mapeo inverso: código canónico -> código canónico (identidad).
    """
    return {c: c for c in UnidadesService.get_codigos()}

# Aliases para compatibilidad con código existente
MAPEO_KPI_A_CODIGO_CANONICO = get_mapeo_kpi_a_canonico()
MAPEO_CODIGO_CANONICO_A_KPI = get_mapeo_canonico_a_kpi()


# =============================================================================
# HELPERS: CÁLCULO DE VARIACIONES (FASE 2)
# =============================================================================

def _calcular_dias_periodo(fecha_inicio: date, fecha_fin: date, fecha_max_datos: date) -> int:
    """
    Calcula días efectivos del período basado en último día con datos.

    REGLA: Si el mes está parcial, usar hasta el último día con ventas.
    """
    fecha_efectiva = min(fecha_fin, fecha_max_datos)
    dias = (fecha_efectiva - fecha_inicio).days + 1
    return max(0, dias)



def _sql_literal_local(value) -> str:
    return "'" + str(value).strip().replace("'", "''") + "'"


def _unidad_runtime_where_sql(unidad_id: str) -> str:
    """
    Filtro canonico para vw_Comercial_KPIs_Diarios_v2_Runtime.

    Soporta:
    - unidad_negocio_pk GUID
    - unidad_negocio_id codigo operativo
    """
    raw = str(unidad_id or "").strip()
    valores = {raw} if raw else set()

    try:
        mapa = globals().get("MAPEO_KPI_A_CODIGO_CANONICO", {}) or {}
        mapped = mapa.get(raw)
        if mapped:
            valores.add(str(mapped).strip())
    except Exception:
        pass

    valores = {v for v in valores if v}
    if not valores:
        return "1 = 0"

    quoted = ",".join(_sql_literal_local(v) for v in sorted(valores))
    return (
        f"(CONVERT(varchar(36), unidad_negocio_pk) IN ({quoted}) "
        f"OR unidad_negocio_id IN ({quoted}))"
    )


def _unidades_runtime_where_sql(unidades) -> str:
    valores = set()
    for unidad in unidades or []:
        raw = str(unidad or "").strip()
        if not raw:
            continue
        valores.add(raw)
        try:
            mapa = globals().get("MAPEO_KPI_A_CODIGO_CANONICO", {}) or {}
            mapped = mapa.get(raw)
            if mapped:
                valores.add(str(mapped).strip())
        except Exception:
            pass

    valores = {v for v in valores if v}
    if not valores:
        return "1 = 0"

    quoted = ",".join(_sql_literal_local(v) for v in sorted(valores))
    return (
        f"(CONVERT(varchar(36), unidad_negocio_pk) IN ({quoted}) "
        f"OR unidad_negocio_id IN ({quoted}))"
    )


def _get_variaciones_comparativas(
    unidad_negocio_pk: str,
    fecha_inicio: date,
    fecha_fin: date,
    fecha_max_datos: date
) -> dict:
    """
    FASE 2: Calcula variaciones vs mes anterior y año anterior.

    FUENTE: EDARSAHUB.vw_Comercial_KPIs_Diarios_v2_Runtime

    REGLAS:
    - Usa rangos semiabiertos: fecha >= inicio AND fecha < fin_exclusiva
    - Si mes actual parcial: compara mismos días del mes anterior
    - Si no hay datos comparativos: devuelve null (NO 0 falso)
    - Si variación real es 0.0%: devuelve 0.0

    Args:
        unidad_negocio_pk: ID en tabla KPI (ej: '130-MER', 'LA-ESTELAR')
        fecha_inicio: Inicio del período actual
        fecha_fin: Fin del período actual
        fecha_max_datos: Último día con datos en el período actual

    Returns:
        dict con variaciones o null si no hay base comparativa
    """
    try:
        # Calcular días efectivos del período actual
        dias_efectivos = _calcular_dias_periodo(fecha_inicio, fecha_fin, fecha_max_datos)

        if dias_efectivos <= 0:
            return {
                'ventas_ant': None,
                'ventas_año': None,
                'pax_ant': None,
                'pax_año': None,
                'cheques_ant': None,
                'cheques_año': None,
                'var_vs_mes_ant': None,
                'var_vs_año_ant': None,
                'var_pax_mes': None,
                'var_pax_año': None,
                'var_cheques_mes': None,
                'var_cheques_año': None,
                '_meta_variaciones': {'error': 'Sin días efectivos'}
            }

        # =====================================================================
        # CALCULAR RANGOS DE COMPARACIÓN
        # =====================================================================

        # Período actual efectivo (hasta último día con datos)
        fecha_fin_efectiva = min(fecha_fin, fecha_max_datos)

        # Mes anterior: mismo rango de días
        from dateutil.relativedelta import relativedelta
        fecha_inicio_mes_ant = fecha_inicio - relativedelta(months=1)
        fecha_fin_mes_ant = fecha_fin_efectiva - relativedelta(months=1)

        # Año anterior: mismo rango de días
        fecha_inicio_año_ant = fecha_inicio - relativedelta(years=1)
        fecha_fin_año_ant = fecha_fin_efectiva - relativedelta(years=1)

        # =====================================================================
        # CONSULTAR DATOS DE PERÍODO ACTUAL (ya tenemos, pero necesitamos PAX)
        # =====================================================================

        query_actual = f"""
        SELECT
            SUM(ISNULL(ventas_total, 0)) as ventas,
            SUM(pax_total) as pax,
            SUM(tickets_total) as cheques
        FROM vw_Comercial_KPIs_Diarios_v2_Runtime
        WHERE {_unidad_runtime_where_sql(unidad_negocio_pk)}
          AND fecha_operacion >= '{fecha_inicio.isoformat()}'
          AND fecha_operacion < '{(fecha_fin_efectiva + timedelta(days=1)).isoformat()}'
        """

        result_actual = _execute_readonly_query(query_actual)
        ventas_actual = float(result_actual[0].get('ventas') or 0) if result_actual else 0
        pax_actual = int(result_actual[0].get('pax') or 0) if result_actual else 0
        cheques_actual = int(result_actual[0].get('cheques') or 0) if result_actual else 0

        # =====================================================================
        # CONSULTAR DATOS DE MES ANTERIOR
        # =====================================================================

        query_mes_ant = f"""
        SELECT
            SUM(ISNULL(ventas_total, 0)) as ventas,
            SUM(pax_total) as pax,
            SUM(tickets_total) as cheques,
            COUNT(*) as dias
        FROM vw_Comercial_KPIs_Diarios_v2_Runtime
        WHERE {_unidad_runtime_where_sql(unidad_negocio_pk)}
          AND fecha_operacion >= '{fecha_inicio_mes_ant.isoformat()}'
          AND fecha_operacion < '{(fecha_fin_mes_ant + timedelta(days=1)).isoformat()}'
        """

        result_mes_ant = _execute_readonly_query(query_mes_ant)

        # Verificar si hay datos del mes anterior
        tiene_datos_mes_ant = result_mes_ant and result_mes_ant[0].get('dias', 0) > 0
        ventas_ant = float(result_mes_ant[0].get('ventas') or 0) if tiene_datos_mes_ant else None
        pax_ant = int(result_mes_ant[0].get('pax') or 0) if tiene_datos_mes_ant else None
        cheques_ant = int(result_mes_ant[0].get('cheques') or 0) if tiene_datos_mes_ant else None

        # =====================================================================
        # CONSULTAR DATOS DE AÑO ANTERIOR
        # =====================================================================

        query_año_ant = f"""
        SELECT
            SUM(ISNULL(ventas_total, 0)) as ventas,
            SUM(pax_total) as pax,
            SUM(tickets_total) as cheques,
            COUNT(*) as dias
        FROM vw_Comercial_KPIs_Diarios_v2_Runtime
        WHERE {_unidad_runtime_where_sql(unidad_negocio_pk)}
          AND fecha_operacion >= '{fecha_inicio_año_ant.isoformat()}'
          AND fecha_operacion < '{(fecha_fin_año_ant + timedelta(days=1)).isoformat()}'
        """

        result_año_ant = _execute_readonly_query(query_año_ant)

        # Verificar si hay datos del año anterior
        tiene_datos_año_ant = result_año_ant and result_año_ant[0].get('dias', 0) > 0
        ventas_año = float(result_año_ant[0].get('ventas') or 0) if tiene_datos_año_ant else None
        pax_año = int(result_año_ant[0].get('pax') or 0) if tiene_datos_año_ant else None
        cheques_año = int(result_año_ant[0].get('cheques') or 0) if tiene_datos_año_ant else None

        # =====================================================================
        # CALCULAR VARIACIONES
        # REGLA: Si no hay base, devolver null. Si variación real es 0, devolver 0.0
        # =====================================================================

        # Variación vs mes anterior
        if ventas_ant is not None and ventas_ant > 0:
            var_vs_mes_ant = round(((ventas_actual - ventas_ant) / ventas_ant) * 100, 1)
        elif ventas_ant is not None and ventas_ant == 0:
            var_vs_mes_ant = 0.0 if ventas_actual == 0 else None  # División por cero
        else:
            var_vs_mes_ant = None  # Sin base comparativa

        # Variación vs año anterior
        if ventas_año is not None and ventas_año > 0:
            var_vs_año_ant = round(((ventas_actual - ventas_año) / ventas_año) * 100, 1)
        elif ventas_año is not None and ventas_año == 0:
            var_vs_año_ant = 0.0 if ventas_actual == 0 else None
        else:
            var_vs_año_ant = None  # Sin base comparativa

        # Variaciones de PAX
        if pax_ant is not None and pax_ant > 0:
            var_pax_mes = round(((pax_actual - pax_ant) / pax_ant) * 100, 1)
        elif pax_ant is not None and pax_ant == 0:
            var_pax_mes = 0.0 if pax_actual == 0 else None
        else:
            var_pax_mes = None

        if pax_año is not None and pax_año > 0:
            var_pax_año = round(((pax_actual - pax_año) / pax_año) * 100, 1)
        elif pax_año is not None and pax_año == 0:
            var_pax_año = 0.0 if pax_actual == 0 else None
        else:
            var_pax_año = None

        # Variaciones de cheques
        if cheques_ant is not None and cheques_ant > 0:
            var_cheques_mes = round(((cheques_actual - cheques_ant) / cheques_ant) * 100, 1)
        elif cheques_ant is not None and cheques_ant == 0:
            var_cheques_mes = 0.0 if cheques_actual == 0 else None
        else:
            var_cheques_mes = None

        if cheques_año is not None and cheques_año > 0:
            var_cheques_año = round(((cheques_actual - cheques_año) / cheques_año) * 100, 1)
        elif cheques_año is not None and cheques_año == 0:
            var_cheques_año = 0.0 if cheques_actual == 0 else None
        else:
            var_cheques_año = None

        return {
            'ventas_ant': ventas_ant,
            'ventas_año': ventas_año,
            'pax_ant': pax_ant,
            'pax_año': pax_año,
            'cheques_ant': cheques_ant,
            'cheques_año': cheques_año,
            'var_vs_mes_ant': var_vs_mes_ant,
            'var_vs_año_ant': var_vs_año_ant,
            'var_pax_mes': var_pax_mes,
            'var_pax_año': var_pax_año,
            'var_cheques_mes': var_cheques_mes,
            'var_cheques_año': var_cheques_año,
            '_meta_variaciones': {
                'fecha_inicio_actual': fecha_inicio.isoformat(),
                'fecha_fin_efectiva': fecha_fin_efectiva.isoformat(),
                'dias_efectivos': dias_efectivos,
                'rango_mes_ant': f"{fecha_inicio_mes_ant.isoformat()} a {fecha_fin_mes_ant.isoformat()}",
                'rango_año_ant': f"{fecha_inicio_año_ant.isoformat()} a {fecha_fin_año_ant.isoformat()}",
                'tiene_datos_mes_ant': tiene_datos_mes_ant,
                'tiene_datos_año_ant': tiene_datos_año_ant
            }
        }

    except Exception as e:
        logger.error(f"Error calculando variaciones para {unidad_negocio_pk}: {e}")
        return {
            'ventas_ant': None,
            'ventas_año': None,
            'pax_ant': None,
            'pax_año': None,
            'cheques_ant': None,
            'cheques_año': None,
            'var_vs_mes_ant': None,
            'var_vs_año_ant': None,
            'var_pax_mes': None,
            'var_pax_año': None,
            'var_cheques_mes': None,
            'var_cheques_año': None,
            '_meta_variaciones': {'error': str(e)}
        }


def _calcular_totales_variaciones(
    totales_actual: dict,
    fecha_inicio: date,
    fecha_fin: date,
    fecha_max_datos: date,
    unidades_permitidas: List[str]
) -> dict:
    """
    FASE 2: Calcula variaciones agregadas para totales del dashboard.

    Args:
        totales_actual: Totales del período actual
        fecha_inicio: Inicio del período
        fecha_fin: Fin del período
        fecha_max_datos: Último día con datos
        unidades_permitidas: Lista de unidades a incluir

    Returns:
        dict con totales enriquecidos con variaciones
    """
    try:
        from dateutil.relativedelta import relativedelta

        # Período efectivo
        fecha_fin_efectiva = min(fecha_fin, fecha_max_datos) if fecha_max_datos else fecha_fin

        # Rangos de comparación
        fecha_inicio_mes_ant = fecha_inicio - relativedelta(months=1)
        fecha_fin_mes_ant = fecha_fin_efectiva - relativedelta(months=1)
        fecha_inicio_año_ant = fecha_inicio - relativedelta(years=1)
        fecha_fin_año_ant = fecha_fin_efectiva - relativedelta(years=1)

        # IDs en formato de tabla KPI
        unidad_filter_sql = _unidades_runtime_where_sql(unidades_permitidas)

        # Query mes anterior
        query_mes_ant = f"""
        SELECT
            SUM(ISNULL(ventas_total, 0)) as ventas,
            SUM(pax_total) as pax,
            SUM(tickets_total) as cheques,
            COUNT(DISTINCT fecha_operacion) as dias
        FROM vw_Comercial_KPIs_Diarios_v2_Runtime
        WHERE {unidad_filter_sql}
          AND fecha_operacion >= '{fecha_inicio_mes_ant.isoformat()}'
          AND fecha_operacion < '{(fecha_fin_mes_ant + timedelta(days=1)).isoformat()}'
        """

        result_mes_ant = _execute_readonly_query(query_mes_ant)
        tiene_datos_mes_ant = result_mes_ant and result_mes_ant[0].get('dias', 0) > 0

        ventas_ant = float(result_mes_ant[0].get('ventas') or 0) if tiene_datos_mes_ant else None
        pax_ant = int(result_mes_ant[0].get('pax') or 0) if tiene_datos_mes_ant else None
        cheques_ant = int(result_mes_ant[0].get('cheques') or 0) if tiene_datos_mes_ant else None

        # Query año anterior
        query_año_ant = f"""
        SELECT
            SUM(ISNULL(ventas_total, 0)) as ventas,
            SUM(pax_total) as pax,
            SUM(tickets_total) as cheques,
            COUNT(DISTINCT fecha_operacion) as dias
        FROM vw_Comercial_KPIs_Diarios_v2_Runtime
        WHERE {unidad_filter_sql}
          AND fecha_operacion >= '{fecha_inicio_año_ant.isoformat()}'
          AND fecha_operacion < '{(fecha_fin_año_ant + timedelta(days=1)).isoformat()}'
        """

        result_año_ant = _execute_readonly_query(query_año_ant)
        tiene_datos_año_ant = result_año_ant and result_año_ant[0].get('dias', 0) > 0

        ventas_año = float(result_año_ant[0].get('ventas') or 0) if tiene_datos_año_ant else None
        pax_año = int(result_año_ant[0].get('pax') or 0) if tiene_datos_año_ant else None
        cheques_año = int(result_año_ant[0].get('cheques') or 0) if tiene_datos_año_ant else None

        # Calcular variaciones
        ventas_actual = float(totales_actual.get('ventas_total') or 0)
        pax_actual = int(totales_actual.get('pax_total') or 0)
        cheques_actual = int(totales_actual.get('tickets_total') or 0)

        # Variaciones de ventas
        if ventas_ant is not None and ventas_ant > 0:
            var_vs_mes_ant = round(((ventas_actual - ventas_ant) / ventas_ant) * 100, 1)
        else:
            var_vs_mes_ant = None if ventas_ant is None else 0.0

        if ventas_año is not None and ventas_año > 0:
            var_vs_año_ant = round(((ventas_actual - ventas_año) / ventas_año) * 100, 1)
        else:
            var_vs_año_ant = None if ventas_año is None else 0.0

        # Variaciones de PAX
        if pax_ant is not None and pax_ant > 0:
            var_pax_mes = round(((pax_actual - pax_ant) / pax_ant) * 100, 1)
        else:
            var_pax_mes = None if pax_ant is None else 0.0

        if pax_año is not None and pax_año > 0:
            var_pax_año = round(((pax_actual - pax_año) / pax_año) * 100, 1)
        else:
            var_pax_año = None if pax_año is None else 0.0

        # Variaciones de cheques
        if cheques_ant is not None and cheques_ant > 0:
            var_cheques_mes = round(((cheques_actual - cheques_ant) / cheques_ant) * 100, 1)
        else:
            var_cheques_mes = None if cheques_ant is None else 0.0

        if cheques_año is not None and cheques_año > 0:
            var_cheques_año = round(((cheques_actual - cheques_año) / cheques_año) * 100, 1)
        else:
            var_cheques_año = None if cheques_año is None else 0.0

        return {
            **totales_actual,
            'ventas_ant': ventas_ant,
            'ventas_año': ventas_año,
            'pax_ant': pax_ant,
            'pax_año': pax_año,
            'cheques_ant': cheques_ant,
            'cheques_año': cheques_año,
            'var_vs_mes_ant': var_vs_mes_ant,
            'var_vs_año_ant': var_vs_año_ant,
            'var_pax_mes': var_pax_mes,
            'var_pax_año': var_pax_año,
            'var_cheques_mes': var_cheques_mes,
            'var_cheques_año': var_cheques_año
        }

    except Exception as e:
        logger.error(f"Error calculando totales variaciones: {e}")
        return totales_actual


# =============================================================================
# HELPERS
# =============================================================================

def _resolver_unidades_desde_contexto_rbac(
    context,
    unidades_catalogo: List[dict],
) -> List[str]:
    """Mapea exclusivamente las unidades asignadas en UserAccessContext (SQL RBAC).

    Reglas fail-closed sin ampliar privilegios:
    - Si tiene_acceso_global es True, retorna los códigos activos del catálogo canónico.
    - Si el contexto trae permisos cargados y no incluye comercial_VER ni
      tablero_ejecutivo_VER, falla cerrado retornando [].
    - Para usuarios con alcance restringido, sólo incluye unidades cuyo server_id
      esté en context.servers_ids y, en servidores compartidos con sucursal_origen_id
      (ej. MPRO 0021=130QRO vs 0023=ORIGEN), exige coincidencia explícita en
      context.sucursales_por_server cuando existen restricciones de sucursal.
    """
    if context is None:
        return []

    if getattr(context, "tiene_acceso_global", False):
        return sorted({
            str(u.get("codigo") or "").strip().upper()
            for u in (unidades_catalogo or [])
            if u.get("codigo") and bool(u.get("activo", True))
        })

    permisos_norm = {
        str(p or "").strip().lower()
        for p in (getattr(context, "permisos", None) or [])
        if str(p or "").strip()
    }
    if permisos_norm and not (
        permisos_norm & {"comercial_ver", "tablero_ejecutivo_ver"}
    ):
        return []

    allowed_servers = {
        str(sid or "").strip().lower()
        for sid in (getattr(context, "servers_ids", None) or [])
        if str(sid or "").strip()
    }
    if not allowed_servers:
        return []

    sucursales_por_server_raw = getattr(context, "sucursales_por_server", None) or {}
    sucursales_por_server = {
        str(sid or "").strip().lower(): {
            str(s or "").strip().upper()
            for s in (sucs or [])
            if str(s or "").strip()
        }
        for sid, sucs in sucursales_por_server_raw.items()
    }

    unidades_por_server: Dict[str, int] = {}
    for unidad in (unidades_catalogo or []):
        if not bool(unidad.get("activo", True)):
            continue
        sid = str(unidad.get("server_id") or "").strip().lower()
        if sid:
            unidades_por_server[sid] = unidades_por_server.get(sid, 0) + 1

    unidades_resueltas = []
    for unidad in (unidades_catalogo or []):
        if not bool(unidad.get("activo", True)):
            continue
        codigo = str(unidad.get("codigo") or "").strip().upper()
        server_id = str(unidad.get("server_id") or "").strip().lower()
        if not codigo or not server_id or server_id not in allowed_servers:
            continue

        sucursales_permitidas = sucursales_por_server.get(server_id, set())
        sucursal_origen = str(unidad.get("sucursal_origen_id") or "").strip().upper()
        es_servidor_compartido = unidades_por_server.get(server_id, 0) > 1

        if sucursal_origen:
            if es_servidor_compartido:
                if (
                    sucursal_origen in sucursales_permitidas
                    or codigo in sucursales_permitidas
                ):
                    unidades_resueltas.append(codigo)
            elif (
                not sucursales_permitidas
                or sucursal_origen in sucursales_permitidas
                or codigo in sucursales_permitidas
            ):
                unidades_resueltas.append(codigo)
        else:
            unidades_resueltas.append(codigo)

    return sorted(set(unidades_resueltas))


def _normalizar_unidad_solicitada_v2(
    unidad_negocio_pk: Optional[str],
    unidades_permitidas: List[str],
) -> Optional[str]:
    """Normaliza unidad_negocio_pk (GUID canónico o código) antes de validar RBAC."""
    if not unidad_negocio_pk:
        return None
    raw = str(unidad_negocio_pk).strip()
    if not raw:
        return None
    if raw in unidades_permitidas:
        return raw
    upper_raw = raw.upper()
    if upper_raw in unidades_permitidas:
        return upper_raw
    try:
        from core.unidades_service import UnidadesService
        resolved = UnidadesService.resolver_codigo(raw)
        if resolved:
            return str(resolved).strip().upper()
    except Exception:
        pass
    return raw


async def get_unidades_permitidas_v2(current_user: dict) -> List[str]:
    """
    Obtiene las unidades de negocio permitidas por RBAC.
    MB-P0-03: Validación estricta de tipo de `current_user` (evita enmascarar
    fallos de `Depends` sin invocar como `'function' object has no attribute 'get'` -> 403).
    """
    from collections.abc import Mapping

    if not isinstance(current_user, Mapping):
        logger.error(
            "current_user inválido en get_unidades_permitidas_v2: tipo=%s "
            "(posible Depends(get_current_user_dual_dependency) sin invocar)",
            type(current_user).__name__,
        )
        raise HTTPException(
            status_code=500,
            detail="Error interno en dependencia de autenticación",
        )

    from core.rbac_helper_sql import has_full_access
    from core.unidades_service import UnidadesService
    from core.user_access_context import resolve_user_access_context

    try:
        if has_full_access(current_user):
            return UnidadesService.get_codigos()

        unidades_mongo = await get_user_unidades_negocio(current_user)

        unidades_v2 = []
        codigos_validos = UnidadesService.get_codigos_set()

        for u in unidades_mongo:
            codigo = u.get('codigo', '').upper().strip()
            nombre = u.get('nombre', '').upper().strip()

            if codigo in codigos_validos:
                unidades_v2.append(codigo)
            else:
                codigo_resuelto = UnidadesService.resolver_codigo(nombre) or UnidadesService.resolver_codigo(codigo)
                if codigo_resuelto:
                    unidades_v2.append(codigo_resuelto)

        if unidades_v2:
            return sorted(set(unidades_v2))

        context = await resolve_user_access_context(current_user)
        return _resolver_unidades_desde_contexto_rbac(
            context,
            UnidadesService.get_all(),
        )

    except HTTPException:
        raise
    except TypeError as e:
        logger.error(f"Error de tipo en get_unidades_permitidas_v2: {e}")
        raise HTTPException(
            status_code=500,
            detail="Error interno en dependencia de autenticación",
        )
    except Exception as e:
        logger.warning(f"Error obteniendo unidades permitidas: {e}")
        return []


def _require_unidades_permitidas(
    unidades_permitidas: List[str],
) -> List[str]:
    """Fail closed before a repository can interpret an empty scope globally."""
    if not unidades_permitidas:
        raise HTTPException(
            status_code=403,
            detail="No tiene unidades de negocio asignadas",
        )
    return unidades_permitidas


def _es_unidad_no_pos_sql_aislable(unidad_id: str) -> bool:
    """Identifica unidades del catálogo canónico que no operan con POS SQL.

    Reutiliza exclusivamente resolvers canónicos:
    - CorporateFilterService.resolver_unidad + UnidadesService
    - core.system_type_utils (is_softrestaurant_system, is_mpro_system,
      is_api_system, normalize_system_type)
    - core.connections.pos_runtime_resolver._is_sql_data_source

    Ejemplo canónico: DOGHAUS_MERIDA (`system_type='ENTERPRISE'`, `API_LOCAL`)
    sin turnos operativos ni histórico en Comercial_KPIs_Diarios_v2.
    Fail-closed estricto para unidades POS SQL (SoftRestaurant/MPRO),
    identificadores desconocidos o tipos de sistema no reconocidos.
    """
    if not unidad_id or not str(unidad_id).strip():
        return False
    try:
        from core.connections.pos_runtime_resolver import _is_sql_data_source
        from core.system_type_utils import (
            is_api_system,
            is_mpro_system,
            is_softrestaurant_system,
            normalize_system_type,
        )

        resuelta = CorporateFilterService.resolver_unidad(unidad_id) or {}
        codigo_resuelto = resuelta.get("codigo")
        pk_resuelto = resuelta.get("pk")
        info = (
            (UnidadesService.get_by_codigo(codigo_resuelto) if codigo_resuelto else None)
            or (UnidadesService.get_by_pk(pk_resuelto) if pk_resuelto else None)
            or UnidadesService.get_by_codigo(unidad_id)
            or UnidadesService.get_by_pk(unidad_id)
        )
        if not isinstance(info, dict):
            return False

        raw_sys = str(info.get("system_type") or info.get("sistema") or "").strip()
        if is_softrestaurant_system(raw_sys) or is_mpro_system(raw_sys):
            return False
        if info.get("tipo_conexion") and not _is_sql_data_source(info):
            return True
        if is_api_system(raw_sys):
            return True
        return (
            raw_sys.upper() == "ENTERPRISE"
            and normalize_system_type(raw_sys) == "UNKNOWN"
        )
    except Exception:
        return False


def _resolver_fechas_operativas_comercial(unidades_permitidas: List[str]):
    """Ventana configurada por unidad o ultima fecha observada en SQL.

    Rechaza el fallback de horario sin configuracion y la fecha civil.
    Devuelve fechas efectivas y unidades sin evidencia.
    """
    from core.utils.operational_window import get_operational_window

    _require_unidades_permitidas(unidades_permitidas)
    fechas = {}
    pendientes = []
    for unidad_id in unidades_permitidas:
        try:
            ventana = get_operational_window(unidad_id)
            metodo = str(ventana.metodo_fecha_operacion or "")
            if not metodo or metodo.startswith("FALLBACK_") or (
                "SIN_CONFIGURACION_TURNOS" in (ventana.alertas or [])
            ):
                raise ValueError("Ventana operativa sin configuracion verificable")
            fecha_op = ventana.fecha_operacion
            if isinstance(fecha_op, datetime):
                fecha_op = fecha_op.date()
            if not isinstance(fecha_op, date):
                raise ValueError("FechaOperacion invalida")
            fechas[unidad_id] = fecha_op
        except Exception as exc:
            logger.warning(
                "[V2-FECHA-OPERATIVA] Motor no disponible unidad=%s error=%s",
                unidad_id, exc,
            )
            pendientes.append(unidad_id)

    sin_fecha = []
    if pendientes:
        try:
            ultimas_fechas_sql = get_ultimas_fechas_operacion_abiertas(
                unidades_permitidas
            )
        except Exception as exc:
            logger.warning("[V2-FECHA-OPERATIVA] Respaldo SQL no disponible: %s", exc)
            ultimas_fechas_sql = {}

        for unidad_id in pendientes:
            codigo_original = str(unidad_id or "").strip().upper()
            codigo_canonico = str(
                _resolver_unidad_codigo_runtime(unidad_id)
                or _cv2_resolver_unidad_codigo(unidad_id)
                or codigo_original
            ).strip().upper()
            fecha_op = (
                ultimas_fechas_sql.get(codigo_canonico)
                or ultimas_fechas_sql.get(codigo_original)
            )
            if isinstance(fecha_op, datetime):
                fecha_op = fecha_op.date()
            if not isinstance(fecha_op, date):
                sin_fecha.append(codigo_canonico or codigo_original)
                continue
            fechas[unidad_id] = fecha_op
            logger.warning(
                "[V2-FECHA-OPERATIVA] Ultima fecha observada SQL unidad=%s fecha=%s",
                unidad_id, fecha_op,
            )

    return fechas, sin_fecha


def serialize_response(data: any) -> any:
    """Serializa datos para respuesta JSON."""
    if isinstance(data, dict):
        return {k: serialize_response(v) for k, v in data.items()}
    elif isinstance(data, list):
        return [serialize_response(item) for item in data]
    elif isinstance(data, (date, datetime)):
        return data.isoformat()
    elif isinstance(data, bool):
        return data
    elif hasattr(data, '__float__'):
        return float(data)
    else:
        return data


# =============================================================================
# ENDPOINT: HEALTH
# =============================================================================

@router.get("/health", response_model=HealthResponse)
async def comercial_v2_health():
    """
    Estado de salud de Comercial v2.

    Verifica:
    - Conexión a EDARSAHUB
    - Datos disponibles en tablas v2
    - Feature flag status
    """
    try:
        health = check_v2_health()
        health['feature_flag'] = get_v2_status()
        return health
    except Exception as e:
        logger.error(f"Health check error: {e}")
        return {"status": "error", "message": str(e)}


# =============================================================================
# ENDPOINT: DASHBOARD
# =============================================================================

@router.get("/dashboard", response_model=DashboardResponse)
async def comercial_v2_dashboard(
    fecha_inicio: date = Query(..., description="Fecha inicio del período"),
    fecha_fin: date = Query(..., description="Fecha fin del período"),
    unidad_negocio_pk: Optional[str] = Query(None, description="Filtrar por unidad"),
    meses: Optional[str] = Query(None, description="Meses exactos a sumar, separados por coma (ej: 1,3). Si se omite, suma todo el rango."),
    current_user: dict = Depends(get_current_user_dual_dependency())
):
    """
    Dashboard de KPIs comerciales v2.

    Lee desde:
    - vw_Comercial_KPIs_Diarios_v2_Runtime (ventas cerradas)
    - Comercial_Ventas_Dia_Abiertas_v2 (ventas del día en curso)

    Fuente: EDARSAHUB (NO SQL vivo, NO MongoDB)

    REGLA DE NEGOCIO:
    - El acumulado contiene únicamente días operativos cerrados.
    - El día operativo vigente se publica en ventas_dia_actual.
    - El overlay nunca se suma al acumulado mensual.
    """
    try:
        # Obtener unidades permitidas
        unidades_permitidas = await get_unidades_permitidas_v2(current_user)

        if not unidades_permitidas:
            raise HTTPException(
                status_code=403,
                detail="No tiene unidades de negocio asignadas"
            )

        # Filtrar por unidad específica si se solicita (acepta PK GUID o código canónico)
        if unidad_negocio_pk:
            unidad_normalizada = _normalizar_unidad_solicitada_v2(
                unidad_negocio_pk,
                unidades_permitidas,
            )
            if unidad_normalizada not in unidades_permitidas:
                raise HTTPException(
                    status_code=403,
                    detail=f"No tiene acceso a la unidad {unidad_negocio_pk}"
                )
            unidades_permitidas = [unidad_normalizada]

        # FIX 2026-06-08: Parsear meses exactos seleccionados (suma solo esos meses)
        meses_list = None
        if meses is not None:
            try:
                meses_list = sorted({int(m.strip()) for m in meses.split(',')})
                if not meses_list or any(m < 1 or m > 12 for m in meses_list):
                    raise ValueError("mes fuera de rango")
            except ValueError:
                raise HTTPException(status_code=422, detail="Meses invalidos: indique meses del 1 al 12")

        # Resolver todas las unidades y calcular dashboard en hilo de trabajo para no bloquear el event loop.
        def _build_dashboard_sync() -> dict:
            from collections import defaultdict

            fechas_operativas_por_unidad, unidades_sin_fecha_operativa = (
                _resolver_fechas_operativas_comercial(unidades_permitidas)
            )
            unidades_aisladas_no_pos = [
                u for u in unidades_sin_fecha_operativa
                if _es_unidad_no_pos_sql_aislable(u)
            ]
            unidades_criticas_sin_fecha = [
                u for u in unidades_sin_fecha_operativa
                if u not in unidades_aisladas_no_pos
            ]
            if unidades_criticas_sin_fecha or not fechas_operativas_por_unidad:
                raise HTTPException(
                    status_code=503,
                    detail={
                        "error": "FECHA_OPERACION_NO_DISPONIBLE",
                        "message": "No se pudo resolver la fecha operativa de todas las unidades",
                        "unidades_sin_fecha_operativa": (
                            unidades_criticas_sin_fecha or unidades_sin_fecha_operativa
                        ),
                    },
                )

            if unidades_aisladas_no_pos:
                logger.warning(
                    "[V2-DASHBOARD] Aisladas unidades no POS SQL sin fecha operativa=%s",
                    unidades_aisladas_no_pos,
                )

            aisladas_norm = {str(u).strip().upper() for u in unidades_aisladas_no_pos}
            unidades_operativas = [
                u for u in unidades_permitidas
                if str(u).strip().upper() not in aisladas_norm
                and str(_resolver_unidad_codigo_runtime(u) or u).strip().upper() not in aisladas_norm
            ]
            if not unidades_operativas:
                unidades_operativas = list(fechas_operativas_por_unidad.keys())

            fechas_operativas = set(fechas_operativas_por_unidad.values())
            fecha_operativa = max(fechas_operativas)

            # Obtener datos agregados de ventas cerradas
            totales = get_kpis_diarios_agregados(
                fecha_inicio,
                fecha_fin,
                unidades_operativas,
                meses_list,
                excluir_dia_operativo_actual=True,
            )

            # Obtener datos cerrados por unidad. El día vigente queda separado.
            por_unidad_cerradas = get_kpis_por_unidad(
                fecha_inicio,
                fecha_fin,
                unidades_operativas,
                meses_list,
                excluir_dia_operativo_actual=True,
            )

            ventas_abiertas_hoy = []
            unidades_por_fecha_operativa = defaultdict(list)

            for unidad_id, fecha_op in fechas_operativas_por_unidad.items():
                if (
                    fecha_inicio <= fecha_op <= fecha_fin
                    and (meses_list is None or fecha_op.month in meses_list)
                ):
                    unidades_por_fecha_operativa[fecha_op].append(unidad_id)

            incluye_hoy = bool(unidades_por_fecha_operativa)

            for fecha_op, unidades_fecha in sorted(unidades_por_fecha_operativa.items()):
                logger.info(
                    "[V2-DASHBOARD] Consultando ventas abiertas FechaOperacion=%s unidades=%s",
                    fecha_op,
                    unidades_fecha
                )
                ventas_abiertas_hoy.extend(
                    get_ventas_dia_abiertas(fecha_op, unidades_fecha)
                )

            return {
                "fechas_operativas": fechas_operativas,
                "fecha_operativa": fecha_operativa,
                "totales": totales,
                "por_unidad_cerradas": por_unidad_cerradas,
                "ventas_abiertas_hoy": ventas_abiertas_hoy,
                "incluye_hoy": incluye_hoy,
                "unidades_operativas": unidades_operativas,
                "unidades_aisladas_no_pos": unidades_aisladas_no_pos,
            }

        sync_bundle = await asyncio.to_thread(_build_dashboard_sync)
        fechas_operativas = sync_bundle["fechas_operativas"]
        fecha_operativa = sync_bundle["fecha_operativa"]
        totales = sync_bundle["totales"]
        por_unidad_cerradas = sync_bundle["por_unidad_cerradas"]
        ventas_abiertas_hoy = sync_bundle["ventas_abiertas_hoy"]
        incluye_hoy = sync_bundle["incluye_hoy"]
        unidades_operativas = sync_bundle["unidades_operativas"]
        unidades_aisladas_no_pos = sync_bundle["unidades_aisladas_no_pos"]

        # =====================================================================
        # UNIÓN DE UNIDADES: CERRADAS + ABIERTAS
        # Regla: Incluir unidad si tiene cerradas O abiertas O SyncLog exitoso
        # =====================================================================

        # Indexar unidades cerradas por ID
        cerradas_por_unidad = {
            u['unidad_negocio_pk']: u for u in por_unidad_cerradas
        }

        # Indexar unidades abiertas por ID
        abiertas_por_unidad = {
            v['unidad_negocio_pk']: v for v in ventas_abiertas_hoy
        } if ventas_abiertas_hoy else {}

        # Unión de todas las unidades (cerradas + abiertas)
        todas_unidades_ids = set(cerradas_por_unidad.keys()) | set(abiertas_por_unidad.keys())

        # Si no hay ninguna unidad con datos, incluir las operativas permitidas (mostrar como "sin operación")
        if not todas_unidades_ids and unidades_operativas:
            todas_unidades_ids = set(unidades_operativas)

        # Construir lista combinada de unidades
        por_unidad = []
        for uid in sorted(todas_unidades_ids):
            tiene_cerradas = uid in cerradas_por_unidad
            tiene_abiertas = uid in abiertas_por_unidad

            if tiene_cerradas:
                # Usar datos de cerradas como base
                u = cerradas_por_unidad[uid].copy()
            elif tiene_abiertas:
                # Crear registro base desde abiertas
                ab = abiertas_por_unidad[uid]
                u = {
                    'unidad_negocio_pk': uid,
                    'unidad_negocio_nombre': ab.get('unidad_negocio_nombre', uid),
                    'sistema_origen': ab.get('sistema_origen', 'DESCONOCIDO'),
                    'ventas_total': 0,
                    'propinas_total': 0,
                    'tickets_total': 0,
                    'pax_total': 0,
                    'ticket_promedio': 0,
                    'dias': 0,
                    'fecha_min': None,
                    'fecha_max': None
                }
            else:
                # Unidad sin datos (mostrar como "sin operación")
                u = {
                    'unidad_negocio_pk': uid,
                    'unidad_negocio_nombre': uid,
                    'sistema_origen': 'DESCONOCIDO',
                    'ventas_total': 0,
                    'propinas_total': 0,
                    'tickets_total': 0,
                    'pax_total': 0,
                    'ticket_promedio': 0,
                    'dias': 0,
                    'fecha_min': None,
                    'fecha_max': None
                }

            # Enriquecer con datos de abiertas si existen
            if tiene_abiertas:
                ab = abiertas_por_unidad[uid]
                u['_ventas_abiertas_hoy'] = float(ab.get('ventas_abiertas') or 0)
                u['_ventas_cerradas_hoy'] = float(ab.get('ventas_cerradas_dia') or 0)
                u['_total_estimado_hoy'] = float(ab.get('total_estimado_dia') or 0)
                u['_tickets_abiertos_hoy'] = int(ab.get('tickets_abiertos') or 0)
                u['_pax_abiertos_hoy'] = int(ab.get('pax_abiertos') or 0)
                u['_propinas_abiertas_hoy'] = float(ab.get('propinas_abiertas') or 0)
                u['_propinas_cerradas_hoy'] = float(ab.get('propinas_cerradas_dia') or 0)
                u['_propinas_total_hoy'] = float(ab.get('propinas_total') or 0)
                u['_snapshot_timestamp'] = str(ab.get('snapshot_timestamp') or '')
                u['_incluye_ventas_abiertas'] = True

                # El acumulado permanece cerrado. El día actual se conserva
                # únicamente en los campos *_hoy y en ventas_dia_actual.
                u['_acumulado_cerrado'] = True
            else:
                u['_ventas_abiertas_hoy'] = 0
                u['_ventas_cerradas_hoy'] = 0
                u['_total_estimado_hoy'] = 0
                u['_tickets_abiertos_hoy'] = 0
                u['_pax_abiertos_hoy'] = 0
                u['_propinas_abiertas_hoy'] = 0
                u['_propinas_cerradas_hoy'] = 0
                u['_propinas_total_hoy'] = 0
                u['_snapshot_timestamp'] = ''
                u['_incluye_ventas_abiertas'] = False

            # =====================================================================
            # ESTADO V2 DE LA UNIDAD
            # =====================================================================
            ventas_total_unidad = float(u.get('ventas_total') or 0) + float(u.get('_total_estimado_hoy') or 0)

            if tiene_cerradas or (tiene_abiertas and ventas_total_unidad > 0):
                u['_status_v2'] = 'ACTUALIZADO'
                u['_status_v2_desc'] = 'Datos vigentes de EDARSAHUB'
            elif tiene_abiertas and ventas_total_unidad == 0:
                u['_status_v2'] = 'SIN_OPERACION'
                u['_status_v2_desc'] = 'Sin ventas pero sync exitoso'
            else:
                u['_status_v2'] = 'SIN_DATOS'
                u['_status_v2_desc'] = 'Sin registros en período'

            por_unidad.append(u)

        # =====================================================================
        # CONTRATO: ACUMULADO CERRADO + DÍA ACTUAL SEPARADO
        # =====================================================================
        # No sumar el overlay a totales, incluso cuando no existan días cerrados.
        totales['_dia_actual_separado'] = bool(incluye_hoy and ventas_abiertas_hoy)

        # Actualizar conteo de unidades
        totales['total_unidades'] = len(por_unidad)

        # =====================================================================
        # FASE 2: CALCULAR VARIACIONES Y ENRIQUECER CON CÓDIGO CANÓNICO
        # =====================================================================

        # Determinar último día con datos para rangos de comparación
        fecha_max_datos = None
        for u in por_unidad:
            if u.get('fecha_max'):
                try:
                    fm = u['fecha_max']
                    if isinstance(fm, str):
                        fm = datetime.strptime(fm, '%Y-%m-%d').date()
                    elif isinstance(fm, datetime):
                        fm = fm.date()
                    if fecha_max_datos is None or fm > fecha_max_datos:
                        fecha_max_datos = fm
                except Exception:
                    pass

        if fecha_max_datos is None:
            cortes_cerrados = [
                fecha_op - timedelta(days=1)
                for fecha_op in fechas_operativas
                if fecha_inicio <= fecha_op <= fecha_fin
            ]
            fecha_max_datos = (
                min(fecha_fin, max(cortes_cerrados))
                if cortes_cerrados
                else fecha_fin
            )

        def _enrich_dashboard_sync():
            # Calcular variaciones por unidad
            for u in por_unidad:
                uid = u['unidad_negocio_pk']

                # FASE 2: Agregar código canónico oficial
                u['unidad_negocio_codigo'] = (
                    u.get('unidad_negocio_codigo')
                    or MAPEO_KPI_A_CODIGO_CANONICO.get(uid, uid)
                )

                # Calcular variaciones comparativas
                variaciones = _get_variaciones_comparativas(
                    uid,
                    fecha_inicio,
                    fecha_fin,
                    fecha_max_datos
                )

                # Agregar variaciones al diccionario de la unidad
                u['ventas_ant'] = variaciones.get('ventas_ant')
                u['ventas_año'] = variaciones.get('ventas_año')
                u['pax_ant'] = variaciones.get('pax_ant')
                u['pax_año'] = variaciones.get('pax_año')
                u['cheques_ant'] = variaciones.get('cheques_ant')
                u['cheques_año'] = variaciones.get('cheques_año')
                u['var_vs_mes_ant'] = variaciones.get('var_vs_mes_ant')
                u['var_vs_año_ant'] = variaciones.get('var_vs_año_ant')
                u['var_pax_mes'] = variaciones.get('var_pax_mes')
                u['var_pax_año'] = variaciones.get('var_pax_año')
                u['var_cheques_mes'] = variaciones.get('var_cheques_mes')
                u['var_cheques_año'] = variaciones.get('var_cheques_año')
                u['_meta_variaciones'] = variaciones.get('_meta_variaciones', {})

            # Calcular variaciones para totales
            totales_con_var = _calcular_totales_variaciones(
                totales,
                fecha_inicio,
                fecha_fin,
                fecha_max_datos,
                unidades_operativas
            )

            # Completar KPIs derivados canonicos en backend usando el estimador por dia de semana.
            # Prohibido proyectar linealmente (ventas / dias * dias_mes).
            fecha_fin_ef = min(fecha_fin, fecha_max_datos) if fecha_max_datos else fecha_fin
            fechas_pend = []
            cursor_pendiente = fecha_fin_ef + timedelta(days=1)
            while cursor_pendiente <= fecha_fin:
                fechas_pend.append(cursor_pendiente)
                cursor_pendiente += timedelta(days=1)

            def _consultar_diario_proyeccion(unidades_scope, inicio_dt, fin_dt):
                if inicio_dt > fin_dt or not unidades_scope:
                    return []
                where_u = _unidades_runtime_where_sql(unidades_scope)
                q = f"""
                SELECT
                    fecha_operacion,
                    SUM(ISNULL(ventas_total, 0)) AS ventas_total
                FROM vw_Comercial_KPIs_Diarios_v2_Runtime
                WHERE {where_u}
                  AND fecha_operacion >= '{inicio_dt.isoformat()}'
                  AND fecha_operacion < '{(fin_dt + timedelta(days=1)).isoformat()}'
                GROUP BY fecha_operacion
                ORDER BY fecha_operacion ASC
                """
                return [
                    {
                        "fecha_operacion": r.get("fecha_operacion"),
                        "ventas_total": float(r.get("ventas_total") or 0),
                        "completo": True,
                    }
                    for r in _execute_readonly_query(q)
                ]

            ventas_total_calc = float(totales_con_var.get('ventas_total') or 0)
            tickets_total_calc = float(totales_con_var.get('tickets_total') or 0)
            pax_total_calc = float(totales_con_var.get('pax_total') or 0)

            totales_con_var['ticket_promedio'] = (
                round(ventas_total_calc / tickets_total_calc, 2) if tickets_total_calc > 0 else 0
            )
            totales_con_var['cheque_promedio'] = totales_con_var['ticket_promedio']
            totales_con_var['pax_promedio'] = (
                round(ventas_total_calc / pax_total_calc, 2) if pax_total_calc > 0 else 0
            )
            proy_total_obj = proyectar_mes_por_dia_semana(
                ventas_reales_acumuladas=ventas_total_calc,
                fechas_pendientes=fechas_pend,
                historico_mes=(
                    _consultar_diario_proyeccion(unidades_operativas, fecha_inicio, fecha_fin_ef)
                    if fechas_pend else []
                ),
                historico_respaldo=(
                    _consultar_diario_proyeccion(
                        unidades_operativas,
                        fecha_inicio - timedelta(days=120),
                        fecha_inicio - timedelta(days=1),
                    )
                    if fechas_pend else []
                ),
            )
            totales_con_var['proyeccion'] = proy_total_obj.proyeccion_total
            totales_con_var['proyeccion_metodo'] = proy_total_obj.metodo
            totales_con_var['proyeccion_confianza'] = proy_total_obj.nivel_confianza.value

            for unidad_calc in por_unidad:
                ventas_u = float(unidad_calc.get('ventas_total') or 0)
                tickets_u = float(unidad_calc.get('tickets_total') or 0)
                pax_u = float(unidad_calc.get('pax_total') or 0)
                codigo_u = unidad_calc.get('unidad_negocio_codigo') or unidad_calc.get('unidad_negocio_pk')

                unidad_calc['ticket_promedio'] = round(ventas_u / tickets_u, 2) if tickets_u > 0 else 0
                unidad_calc['cheque_promedio'] = unidad_calc['ticket_promedio']
                unidad_calc['pax_promedio'] = round(ventas_u / pax_u, 2) if pax_u > 0 else 0
                proy_u_obj = proyectar_mes_por_dia_semana(
                    ventas_reales_acumuladas=ventas_u,
                    fechas_pendientes=fechas_pend,
                    historico_mes=(
                        _consultar_diario_proyeccion([codigo_u], fecha_inicio, fecha_fin_ef)
                        if (fechas_pend and codigo_u) else []
                    ),
                    historico_respaldo=(
                        _consultar_diario_proyeccion(
                            [codigo_u],
                            fecha_inicio - timedelta(days=120),
                            fecha_inicio - timedelta(days=1),
                        )
                        if (fechas_pend and codigo_u) else []
                    ),
                )
                unidad_calc['proyeccion'] = proy_u_obj.proyeccion_total
                unidad_calc['proyeccion_metodo'] = proy_u_obj.metodo
                unidad_calc['proyeccion_confianza'] = proy_u_obj.nivel_confianza.value

            por_unidad.sort(key=lambda x: float(x.get('ventas_total') or 0), reverse=True)
            return totales_con_var, fecha_fin_ef, fechas_pend

        totales_con_variaciones, fecha_fin_efectiva_calc, fechas_pendientes_calc = (
            await asyncio.to_thread(_enrich_dashboard_sync)
        )

        # Construir respuesta
        response_data = {
            "totales": serialize_response({
                "ventas_total": totales_con_variaciones.get('ventas_total', 0),
                "propinas_total": totales.get('propinas_total', 0),
                "tickets_total": totales_con_variaciones.get('tickets_total', 0),
                "pax_total": totales_con_variaciones.get('pax_total', 0),
                "total_registros": totales_con_variaciones.get('total_registros', 0),
                "total_unidades": totales_con_variaciones.get('total_unidades', 0),
                "total_dias": totales_con_variaciones.get('total_dias', 0),
                "cheque_promedio": totales_con_variaciones.get('cheque_promedio', 0),
                "ticket_promedio": totales_con_variaciones.get('ticket_promedio', 0),
                "pax_promedio": totales_con_variaciones.get('pax_promedio', 0),
                "proyeccion": totales_con_variaciones.get('proyeccion'),
                "proyeccion_metodo": totales_con_variaciones.get('proyeccion_metodo'),
                "proyeccion_confianza": totales_con_variaciones.get('proyeccion_confianza'),
                # FASE 2: Variaciones en totales
                "ventas_ant": totales_con_variaciones.get('ventas_ant'),
                "ventas_año": totales_con_variaciones.get('ventas_año'),
                "pax_ant": totales_con_variaciones.get('pax_ant'),
                "pax_año": totales_con_variaciones.get('pax_año'),
                "cheques_ant": totales_con_variaciones.get('cheques_ant'),
                "cheques_año": totales_con_variaciones.get('cheques_año'),
                "var_vs_mes_ant": totales_con_variaciones.get('var_vs_mes_ant'),
                "var_vs_año_ant": totales_con_variaciones.get('var_vs_año_ant'),
                "var_pax_mes": totales_con_variaciones.get('var_pax_mes'),
                "var_pax_año": totales_con_variaciones.get('var_pax_año'),
                "var_cheques_mes": totales_con_variaciones.get('var_cheques_mes'),
                "var_cheques_año": totales_con_variaciones.get('var_cheques_año'),
                "_incluye_ventas_abiertas": False,
                "_dia_actual_separado": incluye_hoy and len(ventas_abiertas_hoy) > 0
            }),
            "unidades": serialize_response([
                {
                    "unidad_negocio_pk": u['unidad_negocio_pk'],
                    "unidad_negocio_codigo": u.get('unidad_negocio_codigo', u['unidad_negocio_pk']),  # FASE 2
                    "unidad_negocio_nombre": u['unidad_negocio_nombre'],
                    "sistema_origen": u['sistema_origen'],
                    "ventas_total": u['ventas_total'],
                    "propinas_total": u.get('propinas_total'),
                    "tickets_total": u['tickets_total'],
                    "pax_total": u['pax_total'],
                    "cheque_promedio": u.get('cheque_promedio'),
                    "ticket_promedio": u.get('ticket_promedio'),
                    "pax_promedio": u.get('pax_promedio'),
                    "proyeccion": u.get('proyeccion'),
                    "proyeccion_metodo": u.get('proyeccion_metodo'),
                    "proyeccion_confianza": u.get('proyeccion_confianza'),
                    "dias": u['dias'],
                    "fecha_min": u['fecha_min'],
                    "fecha_max": u['fecha_max'],
                    # FASE 2: Variaciones por unidad
                    "ventas_ant": u.get('ventas_ant'),
                    "ventas_año": u.get('ventas_año'),
                    "pax_ant": u.get('pax_ant'),
                    "pax_año": u.get('pax_año'),
                    "cheques_ant": u.get('cheques_ant'),
                    "cheques_año": u.get('cheques_año'),
                    "var_vs_mes_ant": u.get('var_vs_mes_ant'),
                    "var_vs_año_ant": u.get('var_vs_año_ant'),
                    "var_pax_mes": u.get('var_pax_mes'),
                    "var_pax_año": u.get('var_pax_año'),
                    "var_cheques_mes": u.get('var_cheques_mes'),
                    "var_cheques_año": u.get('var_cheques_año'),
                    # Datos de ventas abiertas del día (si aplica)
                    "_ventas_abiertas_hoy": u.get('_ventas_abiertas_hoy', 0),
                    "_ventas_cerradas_hoy": u.get('_ventas_cerradas_hoy', 0),
                    "_total_estimado_hoy": u.get('_total_estimado_hoy', 0),
                    "_tickets_abiertos_hoy": u.get('_tickets_abiertos_hoy', 0),
                    "_pax_abiertos_hoy": u.get('_pax_abiertos_hoy', 0),
                    "_propinas_abiertas_hoy": u.get('_propinas_abiertas_hoy', 0),
                    "_propinas_cerradas_hoy": u.get('_propinas_cerradas_hoy', 0),
                    "_propinas_total_hoy": u.get('_propinas_total_hoy', 0),
                    "_snapshot_timestamp": u.get('_snapshot_timestamp', ''),
                    "_incluye_ventas_abiertas": u.get('_incluye_ventas_abiertas', False),
                    # Estado V2 de la unidad
                    "_status_v2": u.get('_status_v2', 'DESCONOCIDO'),
                    "_status_v2_desc": u.get('_status_v2_desc', ''),
                    "_v2_fuente": "EDARSAHUB",
                    "_v2_tabla": "vw_Comercial_KPIs_Diarios_v2_Runtime" if u.get('dias', 0) > 0 else "Comercial_Ventas_Dia_Abiertas_v2",
                    "_meta_variaciones": u.get('_meta_variaciones', {})  # FASE 2
                }
                for u in por_unidad
            ]),
            # Resumen de ventas abiertas del día
            "ventas_dia_actual": serialize_response({
                "fecha": fecha_operativa.isoformat(),
                "incluido_en_periodo": incluye_hoy,
                "unidades_con_datos": len(ventas_abiertas_hoy),
                "detalle": [
                    {
                        "unidad_negocio_pk": v['unidad_negocio_pk'],
                        "unidad_negocio_nombre": v['unidad_negocio_nombre'],
                        "ventas_abiertas": float(v.get('ventas_abiertas') or 0),
                        "ventas_cerradas_dia": float(v.get('ventas_cerradas_dia') or 0),
                        "total_estimado_dia": float(v.get('total_estimado_dia') or 0),
                        "propinas_abiertas": float(v.get('propinas_abiertas') or 0),
                        "propinas_cerradas_dia": float(v.get('propinas_cerradas_dia') or 0),
                        "propinas_total": float(v.get('propinas_total') or 0),
                        "tickets_abiertos": int(v.get('tickets_abiertos') or 0),
                        "tickets_cerrados_dia": int(v.get('tickets_cerrados_dia') or 0),
                        "pax_abiertos": int(v.get('pax_abiertos') or 0),
                        "pax_cerrados_dia": int(v.get('pax_cerrados_dia') or 0),
                        "snapshot_timestamp": str(v.get('snapshot_timestamp') or ''),
                        "_fuente": "Comercial_Ventas_Dia_Abiertas_v2"
                    }
                    for v in ventas_abiertas_hoy
                ] if ventas_abiertas_hoy else []
            }) if incluye_hoy else None,
            "periodo": {
                "fecha_inicio": fecha_inicio.isoformat(),
                "fecha_fin": fecha_fin.isoformat(),
                "fecha_corte_datos": fecha_fin_efectiva_calc.isoformat(),
                "periodo_cerrado": len(fechas_pendientes_calc) == 0,
                "contrato_acumulado": "CERRADO_SIN_DIA_OPERATIVO_ACTUAL"
            },
            "filtros_aplicados": {
                "unidades": unidades_operativas,
                "unidad_especifica": unidad_negocio_pk,
                **(
                    {"unidades_sin_fecha_operativa_aisladas": unidades_aisladas_no_pos}
                    if unidades_aisladas_no_pos else {}
                ),
            }
        }

        return DashboardResponse(
            success=True,
            data=response_data,
            metadata=MetadataV2()
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Dashboard v2 error leyendo EDARSAHUB SQL: {e}", exc_info=True)
        raise HTTPException(
            status_code=503,
            detail="Comercial V2 no pudo leer EDARSAHUB SQL. No se devuelven datos simulados."
        )


# =============================================================================
# ENDPOINT: KPIS DIARIOS
# =============================================================================

@router.get("/kpis-diarios", response_model=KPIsDiariosResponse)
async def comercial_v2_kpis_diarios(
    fecha_inicio: date = Query(..., description="Fecha inicio"),
    fecha_fin: date = Query(..., description="Fecha fin"),
    unidad_negocio_pk: Optional[str] = Query(None, description="Filtrar por unidad"),
    current_user: dict = Depends(get_current_user_dual_dependency())
):
    """
    KPIs diarios detallados v2.

    Lee desde: vw_Comercial_KPIs_Diarios_v2_Runtime
    """
    try:
        unidades_permitidas = await get_unidades_permitidas_v2(current_user)

        if not unidades_permitidas:
            raise HTTPException(status_code=403, detail="No tiene unidades asignadas")

        if unidad_negocio_pk:
            unidad_normalizada = _normalizar_unidad_solicitada_v2(
                unidad_negocio_pk,
                unidades_permitidas,
            )
            if unidad_normalizada not in unidades_permitidas:
                raise HTTPException(status_code=403, detail="No tiene acceso a esa unidad")
            unidades_permitidas = [unidad_normalizada]

        # Obtener datos
        datos = get_kpis_diarios(fecha_inicio, fecha_fin, unidades_permitidas)

        return KPIsDiariosResponse(
            success=True,
            data=serialize_response(datos),
            total=len(datos),
            periodo={
                "fecha_inicio": fecha_inicio.isoformat(),
                "fecha_fin": fecha_fin.isoformat()
            },
            metadata=MetadataV2()
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"KPIs diarios v2 error: {e}")
        raise HTTPException(status_code=500, detail="Error interno del servidor")



# =============================================================================
# ENDPOINT: KPIS DIARIOS POR UNIDAD (para modal de detalle)
# =============================================================================

@router.get("/kpis-diarios/{unidad_negocio_pk}")
async def comercial_v2_kpis_diarios_unidad(
    unidad_negocio_pk: str,
    dias: int = Query(7, ge=1, le=30, description="Últimos N días"),
    current_user: dict = Depends(get_current_user_dual_dependency())
):
    """
    KPIs diarios de una unidad específica.

    Lee desde: vw_Comercial_KPIs_Diarios_v2_Runtime (EDARSAHUB SQL)
    NO consulta en vivo.

    Usado para: Modal de detalle - Ventas por Día de Semana
    """
    try:
        from datetime import timedelta

        unidades_permitidas = await get_unidades_permitidas_v2(current_user)

        if not unidades_permitidas:
            raise HTTPException(status_code=403, detail="No tiene unidades asignadas")

        unidad_normalizada = _normalizar_unidad_solicitada_v2(
            unidad_negocio_pk,
            unidades_permitidas,
        )
        if unidad_normalizada not in unidades_permitidas:
            raise HTTPException(status_code=403, detail="No tiene acceso a esa unidad")
        unidad_negocio_pk = unidad_normalizada

        # Buscar la última fecha disponible para esta unidad
        from modules.comercial_v2.repository_readonly import _execute_readonly_query

        query_ultima_fecha = f"""
        SELECT MAX(fecha_operacion) as ultima_fecha
        FROM vw_Comercial_KPIs_Diarios_v2_Runtime
        WHERE {_unidad_runtime_where_sql(unidad_negocio_pk)}
        """
        result = _execute_readonly_query(query_ultima_fecha)

        if not result or not result[0].get('ultima_fecha'):
            return {
                "success": True,
                "data": [],
                "total": 0,
                "unidad_negocio_pk": unidad_negocio_pk,
                "periodo": None
            }

        fecha_fin = result[0]['ultima_fecha']
        if isinstance(fecha_fin, str):
            fecha_fin = date.fromisoformat(fecha_fin)
        fecha_inicio = fecha_fin - timedelta(days=dias)

        # Obtener datos desde EDARSAHUB SQL
        datos = get_kpis_diarios(fecha_inicio, fecha_fin, [unidad_negocio_pk])

        return {
            "success": True,
            "data": serialize_response(datos),
            "total": len(datos),
            "unidad_negocio_pk": unidad_negocio_pk,
            "periodo": {
                "fecha_inicio": fecha_inicio.isoformat(),
                "fecha_fin": fecha_fin.isoformat() if hasattr(fecha_fin, 'isoformat') else str(fecha_fin),
                "dias": dias
            }
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"KPIs diarios unidad error: {e}")
        raise HTTPException(status_code=500, detail="Error interno del servidor")



# =============================================================================
# ENDPOINT: KPIS MENSUALES
# =============================================================================

@router.get("/kpis-mensuales", response_model=KPIsMensualesResponse)
async def comercial_v2_kpis_mensuales(
    anio: int = Query(..., description="Año"),
    mes_inicio: int = Query(1, ge=1, le=12, description="Mes inicio"),
    mes_fin: int = Query(12, ge=1, le=12, description="Mes fin"),
    unidad_negocio_pk: Optional[str] = Query(None, description="Filtrar por unidad"),
    current_user: dict = Depends(get_current_user_dual_dependency())
):
    """
    KPIs mensuales v2.

    Lee desde: vw_Comercial_KPIs_Mensuales_v2_Runtime
    """
    try:
        unidades_permitidas = await get_unidades_permitidas_v2(current_user)

        if not unidades_permitidas:
            raise HTTPException(status_code=403, detail="No tiene unidades asignadas")

        if unidad_negocio_pk:
            unidad_normalizada = _normalizar_unidad_solicitada_v2(
                unidad_negocio_pk,
                unidades_permitidas,
            )
            if unidad_normalizada not in unidades_permitidas:
                raise HTTPException(status_code=403, detail="No tiene acceso a esa unidad")
            unidades_permitidas = [unidad_normalizada]

        # Obtener datos
        datos = get_kpis_mensuales(anio, mes_inicio, mes_fin, unidades_permitidas)

        return KPIsMensualesResponse(
            success=True,
            data=serialize_response(datos),
            total=len(datos),
            anio=anio,
            metadata=MetadataV2()
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"KPIs mensuales v2 error: {e}")
        raise HTTPException(status_code=500, detail="Error interno del servidor")


# =============================================================================
# ENDPOINT: VENTAS DIA
# =============================================================================

@router.get("/ventas-dia", response_model=VentasDiaResponse)
async def comercial_v2_ventas_dia(
    fecha: date = Query(default=None, description="Fecha (default: FechaOperacion activa)"),
    current_user: dict = Depends(get_current_user_dual_dependency())
):
    """
    Ventas del día v2.

    Lee desde: Comercial_Ventas_Dia_Abiertas_v2 (EDARSAHUB SQL)
    Actualizado cada 5 minutos por sync_comercial_abiertas_v2_job.py

    REGLAS IMPLEMENTADAS:
    - Tablero lee SOLO desde EDARSAHUB SQL (no conexiones live)
    - Muestra última actualización (snapshot_timestamp)
    - Ordenamiento por venta DESC (mayor a menor)
    - dato_vencido si última actualización > 10 minutos
    - NO mostrar $0 falso si no hay dato sincronizado válido

    FIX 2026-05-15: Calcula FechaOperacion activa usando operational_window.py
    - A las 00:30 del día 15, si el restaurante cierra a las 03:00, muestra ventas del día 14
    - No usa fecha calendario simple

    Retorna:
    - total_estimado_dia: Total del día (abiertas + cerradas)
    - snapshot_timestamp: Última actualización del dato
    - minutos_desde_ultima_actualizacion
    - dato_vencido: true si > 10 minutos sin actualizar
    """
    try:
        unidades_permitidas = await get_unidades_permitidas_v2(current_user)

        if not unidades_permitidas:
            raise HTTPException(status_code=403, detail="No tiene unidades asignadas")

        # Obtener datos exclusivamente desde EDARSAHUB SQL.
        # Sin fecha explicita:
        # 1. Motor operativo configurado.
        # 2. Ultima fecha_operacion almacenada en SQL.
        # Nunca usar fecha civil como fallback.
        datos = []
        fechas_consultadas = set()
        unidades_sin_fecha_operativa = []

        if fecha is None:
            from collections import defaultdict

            unidades_por_fecha_operativa = defaultdict(list)
            fechas_por_unidad, unidades_sin_fecha_operativa = (
                _resolver_fechas_operativas_comercial(unidades_permitidas)
            )
            for unidad_id, fecha_op in fechas_por_unidad.items():
                unidades_por_fecha_operativa[fecha_op].append(unidad_id)
                fechas_consultadas.add(fecha_op)

            if not unidades_por_fecha_operativa:
                raise HTTPException(
                    status_code=503,
                    detail={
                        "error": "FECHA_OPERACION_NO_DISPONIBLE",
                        "message": (
                            "No fue posible resolver fecha_operacion "
                            "para ninguna unidad permitida"
                        ),
                        "unidades_sin_fecha_operativa": (
                            unidades_sin_fecha_operativa
                        ),
                    },
                )

            for fecha_op, unidades_fecha in sorted(
                unidades_por_fecha_operativa.items()
            ):
                logger.info(
                    "[V2-VENTAS-DIA] Consultando "
                    "FechaOperacion=%s unidades=%s",
                    fecha_op,
                    unidades_fecha,
                )
                datos.extend(
                    get_ventas_dia_abiertas(
                        fecha_op,
                        unidades_fecha,
                    )
                )
        else:
            fechas_consultadas.add(fecha)
            datos = get_ventas_dia_abiertas(
                fecha,
                unidades_permitidas,
            )

        # Hora actual para calcular frescura
        ahora = datetime.now(timezone.utc)

        # Procesar y enriquecer datos.
        # Cada fila conserva la fecha_operacion devuelta por SQL.
        datos_enriquecidos = []
        fechas_operacion_datos = set()

        for d in datos:
            # Calcular minutos desde última actualización
            snapshot = d.get('snapshot_timestamp')
            minutos_desde_actualizacion = None
            dato_vencido = False

            if snapshot:
                try:
                    if isinstance(snapshot, str):
                        snapshot_dt = datetime.fromisoformat(snapshot.replace('Z', '+00:00'))
                    else:
                        snapshot_dt = snapshot

                    if snapshot_dt.tzinfo is None:
                        snapshot_dt = snapshot_dt.replace(tzinfo=timezone.utc)

                    diff = ahora - snapshot_dt
                    minutos_desde_actualizacion = int(diff.total_seconds() / 60)
                    dato_vencido = minutos_desde_actualizacion > 10
                except Exception:
                    minutos_desde_actualizacion = None
                    dato_vencido = True
            else:
                dato_vencido = True

            raw_fecha_fila = d.get("fecha_operacion")

            try:
                if isinstance(raw_fecha_fila, datetime):
                    fecha_fila = raw_fecha_fila.date()
                elif isinstance(raw_fecha_fila, date):
                    fecha_fila = raw_fecha_fila
                elif raw_fecha_fila not in (None, ""):
                    fecha_fila = date.fromisoformat(
                        str(raw_fecha_fila).strip()[:10]
                    )
                else:
                    raise ValueError("fecha_operacion ausente")
            except Exception as exc:
                logger.error(
                    "[V2-VENTAS-DIA] fecha_operacion SQL invalida. "
                    "unidad=%s valor=%r error=%s",
                    d.get("unidad_negocio_id")
                    or d.get("unidad_negocio_codigo")
                    or d.get("unidad_negocio_pk"),
                    raw_fecha_fila,
                    exc,
                )
                raise HTTPException(
                    status_code=500,
                    detail={
                        "error": "FECHA_OPERACION_INVALIDA_EN_SQL",
                        "unidad": (
                            d.get("unidad_negocio_id")
                            or d.get("unidad_negocio_codigo")
                            or d.get("unidad_negocio_pk")
                        ),
                    },
                )

            fechas_operacion_datos.add(fecha_fila)

            total_dia = float(d.get('total_estimado_dia') or 0)
            tickets_dia = int(d.get('tickets_abiertos') or 0) + int(d.get('tickets_cerrados_dia') or 0)
            pax_dia = int(d.get('pax_abiertos') or 0) + int(d.get('pax_cerrados_dia') or 0)
            ticket_promedio = round(total_dia / tickets_dia, 2) if tickets_dia > 0 else 0
            cheque_promedio = ticket_promedio
            pax_promedio = round(total_dia / pax_dia, 2) if pax_dia > 0 else 0

            # Obtener comparativos usando el codigo operativo almacenado
            # en unidad_negocio_id de las tablas comerciales.
            unidad_codigo = (
                d.get("unidad_negocio_codigo")
                or d.get("unidad_negocio_id")
                or d["unidad_negocio_pk"]
            )
            comparativos = get_comparativos_diarios(
                unidad_codigo,
                fecha_fila,
            )

            datos_enriquecidos.append({
                "unidad_negocio_pk": d["unidad_negocio_pk"],
                "unidad_negocio_codigo": unidad_codigo,
                "unidad_negocio_id": unidad_codigo,
                "unidad_negocio_nombre": d["unidad_negocio_nombre"],
                "fecha_operacion": fecha_fila.isoformat(),
                "server_id": d.get('server_id'),
                "sistema_origen": d['sistema_origen'],
                "ventas_abiertas": float(d.get('ventas_abiertas') or 0),
                "tickets_abiertos": int(d.get('tickets_abiertos') or 0),
                "pax_abiertos": int(d.get('pax_abiertos') or 0),
                "ventas_cerradas_dia": float(d.get('ventas_cerradas_dia') or 0),
                "tickets_cerrados_dia": int(d.get('tickets_cerrados_dia') or 0),
                "pax_cerrados_dia": int(d.get('pax_cerrados_dia') or 0),
                "total_estimado_dia": total_dia,
                "cheque_promedio": cheque_promedio,
                "ticket_promedio": ticket_promedio,
                "pax_promedio": pax_promedio,
                # Comparativos diarios (de EDARSAHUB SQL)
                "dia_anterior_ventas": comparativos['dia_anterior']['ventas'],
                "dia_anterior_pax": comparativos['dia_anterior']['pax'],
                "dia_anterior_cheques": comparativos['dia_anterior']['cheques'],
                "dia_anio_ant_ventas": comparativos['dia_anio_ant']['ventas'],
                "dia_anio_ant_pax": comparativos['dia_anio_ant']['pax'],
                "dia_anio_ant_cheques": comparativos['dia_anio_ant']['cheques'],
                # Campos de última actualización (REGLA PRINCIPAL)
                "snapshot_timestamp": str(d.get('snapshot_timestamp') or ''),
                "minutos_desde_ultima_actualizacion": minutos_desde_actualizacion,
                "dato_vencido": dato_vencido,
                # Campos técnicos opcionales
                "fuente_original": d.get('fuente_original'),
                "sync_run_id": d.get('sync_run_id'),
                "_fuente": "EDARSAHUB_SQL"
            })

        # ORDENAMIENTO: Mayor venta a menor venta
        # Regla: Ventas positivas primero (DESC), luego ceros, luego sin dato/vencido
        def sort_key(item):
            venta = item.get('total_estimado_dia', 0)
            vencido = item.get('dato_vencido', True)
            # Prioridad:
            # 1. Ventas positivas válidas (orden desc)
            # 2. Ventas en cero válidas
            # 3. Sin dato o vencido
            if vencido and venta == 0:
                return (2, 0, item.get('unidad_negocio_nombre', ''))
            elif venta == 0:
                return (1, 0, item.get('unidad_negocio_nombre', ''))
            else:
                return (0, -venta, item.get('unidad_negocio_nombre', ''))

        datos_ordenados = sorted(datos_enriquecidos, key=sort_key)

        # Calcular totales (solo de datos válidos)
        total_ventas_abiertas = sum(d['ventas_abiertas'] for d in datos_ordenados)
        total_ventas_cerradas = sum(d['ventas_cerradas_dia'] for d in datos_ordenados)
        total_estimado = sum(d['total_estimado_dia'] for d in datos_ordenados)
        total_tickets = sum(d['tickets_abiertos'] + d['tickets_cerrados_dia'] for d in datos_ordenados)
        total_pax = sum(d['pax_abiertos'] + d['pax_cerrados_dia'] for d in datos_ordenados)
        ticket_promedio_total = round(total_estimado / total_tickets, 2) if total_tickets > 0 else 0
        cheque_promedio_total = ticket_promedio_total
        pax_promedio_total = round(total_estimado / total_pax, 2) if total_pax > 0 else 0

        fechas_operacion_efectivas = sorted(
            fechas_operacion_datos or fechas_consultadas
        )

        if not fechas_operacion_efectivas:
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "FECHA_OPERACION_NO_DISPONIBLE",
                    "message": (
                        "No existe una fecha_operacion efectiva "
                        "para construir la respuesta"
                    ),
                    "unidades_sin_fecha_operativa": (
                        unidades_sin_fecha_operativa
                    ),
                },
            )

        fecha_referencia = max(fechas_operacion_efectivas)

        fechas_operacion_iso = [
            fecha_item.isoformat()
            for fecha_item in fechas_operacion_efectivas
        ]

        fecha_operacion_multiple = (
            len(fechas_operacion_efectivas) > 1
        )

        return VentasDiaResponse(
            success=True,
            data=serialize_response({
                "fecha_operacion": fecha_referencia.isoformat(),
                "fechas_operacion": fechas_operacion_iso,
                "fecha_operacion_multiple": fecha_operacion_multiple,
                "resumen": {
                    "fecha": fecha_referencia.isoformat(),
                    "total_ventas_abiertas": total_ventas_abiertas,
                    "total_ventas_cerradas_dia": total_ventas_cerradas,
                    "total_estimado_dia": total_estimado,
                    "total_tickets": total_tickets,
                    "total_pax": total_pax,
                    "cheque_promedio": cheque_promedio_total,
                    "ticket_promedio": ticket_promedio_total,
                    "pax_promedio": pax_promedio_total,
                    "unidades_con_datos": len(datos_ordenados),
                    "unidades_dato_vencido": sum(1 for d in datos_ordenados if d['dato_vencido'])
                },
                "por_unidad": datos_ordenados,
                "_info": {
                    "fuente": "EDARSAHUB_SQL",
                    "tabla": "Comercial_Ventas_Dia_Abiertas_v2",
                    "frecuencia_sync": "5 minutos",
                    "ordenamiento": "venta_desc",
                    "criterio_fecha_global": (
                        "max_fecha_operacion_para_compatibilidad"
                    ),
                    "unidades_sin_fecha_operativa": (
                        unidades_sin_fecha_operativa
                    )
                }
            }),
            fecha=fecha_referencia.isoformat(),
            metadata=MetadataV2()
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Ventas día v2 error: {e}")
        raise HTTPException(status_code=500, detail="Error interno del servidor")


# =============================================================================
# ENDPOINT: UNIDADES
# =============================================================================

@router.get("/unidades", response_model=UnidadesResponse)
async def comercial_v2_unidades(
    current_user: dict = Depends(get_current_user_dual_dependency())
):
    """
    Unidades de negocio disponibles en v2.

    Lee desde: vw_Comercial_KPIs_Diarios_v2_Runtime (DISTINCT)
    """
    try:
        unidades_permitidas = _require_unidades_permitidas(
            await get_unidades_permitidas_v2(current_user)
        )

        # Obtener unidades con datos
        unidades = get_unidades_disponibles(unidades_permitidas)

        return UnidadesResponse(
            success=True,
            unidades=serialize_response(unidades),
            total=len(unidades),
            metadata=MetadataV2()
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Unidades v2 error: {e}")
        raise HTTPException(status_code=500, detail="Error interno del servidor")


# =============================================================================
# ENDPOINT: SYNC STATUS
# =============================================================================

@router.get("/sync-status", response_model=SyncStatusResponse)
async def comercial_v2_sync_status(
    limit: int = Query(50, ge=1, le=200, description="Límite de registros"),
    current_user: dict = Depends(get_current_user_dual_dependency())
):
    """
    Estado de sincronización v2.

    Lee desde: Comercial_SyncLog_v2
    """
    try:
        unidades_permitidas = _require_unidades_permitidas(
            await get_unidades_permitidas_v2(current_user)
        )

        # Obtener logs
        logs = get_sync_status(unidades_permitidas, limit)

        # Obtener última sync por unidad
        ultima_sync = get_last_sync_by_unidad(unidades_permitidas)

        return SyncStatusResponse(
            success=True,
            logs=serialize_response(logs),
            ultima_sync_por_unidad=serialize_response(ultima_sync),
            metadata=MetadataV2()
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Sync status v2 error: {e}")
        raise HTTPException(status_code=500, detail="Error interno del servidor")


# =============================================================================
# GETTER DEL ROUTER
# =============================================================================

def get_comercial_v2_router():
    """Retorna el router de Comercial v2."""
    return router
