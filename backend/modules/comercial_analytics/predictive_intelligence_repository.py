"""Repositorio solo lectura de Inteligencia Predictiva (Frente D / M5).

Fuentes SQL Server EDARSAHUB exclusivamente (NO-LIVE, NO MongoDB):
- ``dbo.vw_Comercial_KPIs_Diarios_v2_Runtime`` (serie histórica diaria canónica con IVA)
- ``dbo.Unidades_Negocio`` (vía ``UnidadesService``)
- ``dbo.RH_Calendario_Laboral`` (días especiales/festivos, lectura defensiva)
- ``dbo.Comercial_FactoresExternos`` (CANIRAC y ocupación hotelera cuando exista; lectura defensiva -> ``NO_DISPONIBLE`` si no existe)
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Sequence

from modules.comercial_v2.repository_readonly import _execute_readonly_query as execute_sql_query_params
from core.unidades_service import UnidadesService

logger = logging.getLogger(__name__)


def _placeholders(values: Sequence[str]) -> str:
    return ", ".join(["%s"] * len(values))


def resolver_unidades_predictivo(unidades_permitidas: Sequence[str]) -> List[Dict[str, Any]]:
    permitidas_norm = {str(v).strip().upper() for v in unidades_permitidas if str(v or "").strip()}
    if not permitidas_norm:
        return []
    activas = UnidadesService.obtener_activas() or []
    res: List[Dict[str, Any]] = []
    for u in activas:
        pk = str(u.get("unidad_negocio_pk") or u.get("id") or "").strip()
        cod = str(u.get("codigo") or "").strip().upper()
        srv = str(u.get("server_id") or "").strip().upper()
        if pk.upper() in permitidas_norm or cod in permitidas_norm or srv in permitidas_norm:
            res.append({
                "unidad_negocio_pk": pk or cod,
                "codigo": cod or pk,
                "nombre": str(u.get("nombre") or cod or pk).strip(),
            })
    return res


def fetch_serie_diaria_ventas_canonicas(
    *,
    unidades_catalogo: Sequence[Dict[str, Any]],
    fecha_inicio: date,
    fecha_fin: date,
) -> List[Dict[str, Any]]:
    """Lee serie diaria agregada ``ventas_total`` con IVA desde ``vw_Comercial_KPIs_Diarios_v2_Runtime``."""
    pks = [str(u.get("unidad_negocio_pk") or "").strip() for u in unidades_catalogo if u.get("unidad_negocio_pk")]
    if not pks:
        return []
    ph = _placeholders(pks)
    sql = f"""
        SELECT
            CONVERT(VARCHAR(10), fecha_operacion, 23) AS fecha_operacion,
            SUM(CAST(ISNULL(ventas_total, 0) AS FLOAT)) AS ventas_total,
            SUM(CAST(ISNULL(tickets_total, 0) AS INT)) AS tickets_total,
            SUM(CAST(ISNULL(pax_total, 0) AS INT)) AS pax_total
        FROM dbo.vw_Comercial_KPIs_Diarios_v2_Runtime
        WHERE CAST(unidad_negocio_pk AS VARCHAR(64)) IN ({ph})
          AND fecha_operacion >= %s
          AND fecha_operacion < %s
        GROUP BY CONVERT(VARCHAR(10), fecha_operacion, 23)
        ORDER BY fecha_operacion ASC
    """
    params = tuple(pks) + (fecha_inicio.isoformat(), (fecha_fin + timedelta(days=1)).isoformat())
    try:
        return execute_sql_query_params(sql, params) or []
    except Exception as exc:
        logger.warning("Frente D serie diaria no disponible: %s", exc)
        return []


def fetch_factores_externos_observados(
    *,
    anio: int,
    mes: int,
    unidades_catalogo: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """Lee indicadores externos observados en EDARSAHUB (CANIRAC / ocupación hotelera / calendario).

    Retorna ``None`` en los factores no poblados para que el servicio los marque
    explícitamente como ``NO_DISPONIBLE`` (nunca inventa datos).
    """
    pks = [str(u.get("unidad_negocio_pk") or "").strip() for u in unidades_catalogo if u.get("unidad_negocio_pk")]
    resultado: Dict[str, Any] = {
        "canirac_delta_pct": None,
        "ocupacion_hotelera_delta_pp": None,
        "calendario_especial_impacto_pct": None,
    }
    if not pks:
        return resultado
    ph = _placeholders(pks)
    sql = f"""
        SELECT TOP 1
            AVG(CAST(CaniracDeltaPct AS FLOAT)) AS canirac_delta_pct,
            AVG(CAST(OcupacionHoteleraDeltaPP AS FLOAT)) AS ocupacion_hotelera_delta_pp,
            AVG(CAST(CalendarioEspecialImpactoPct AS FLOAT)) AS calendario_especial_impacto_pct
        FROM dbo.Comercial_FactoresExternos
        WHERE Anio = %s
          AND Mes = %s
          AND (UnidadNegocioPK IS NULL OR CAST(UnidadNegocioPK AS VARCHAR(64)) IN ({ph}))
          AND Activo = 1
    """
    try:
        rows = execute_sql_query_params(sql, (anio, mes) + tuple(pks)) or []
        if rows:
            row = rows[0]
            for k in resultado:
                if row.get(k) is not None:
                    resultado[k] = float(row[k])
    except Exception as exc:
        logger.debug("Frente D tabla Comercial_FactoresExternos ausente (reportará NO_DISPONIBLE): %s", exc)
    return resultado
