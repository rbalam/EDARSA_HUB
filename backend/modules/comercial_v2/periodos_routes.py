"""Contrato dinamico de periodos para los tableros comerciales.

Conecta las reglas puras de :mod:`periodos` con la vista canonica de KPIs. El
router es solo lectura, respeta RBAC y no consulta fuentes LIVE ni MongoDB.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, timedelta
from statistics import mean
from typing import Any, Iterable, Optional
import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from core.security import get_current_user_dual_dependency
from core.unidades_service import UnidadesService
from core.comercial_temporal_availability import build_temporal_availability

from .periodos import (
    ModoPeriodo,
    NivelConfianza,
    calcular_variacion,
    contar_unidades_comparables,
    proyectar_mes_por_dia_semana,
    resolver_etiquetas,
    resolver_periodos_comparables,
)
from .repository_readonly import _execute_readonly_query
from .routes import (
    _require_unidades_permitidas,
    _unidades_runtime_where_sql,
    get_unidades_permitidas_v2,
    serialize_response,
)


router = APIRouter(prefix="/comercial", tags=["Comercial V2 - Periodos"])

logger = logging.getLogger(__name__)


def _fecha_sql(value: date) -> str:
    return value.isoformat()


def _normalizar_unidad_solicitada(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    return UnidadesService.resolver_codigo(raw) or raw


def _scope_unidades(
    unidades_permitidas: Iterable[str],
    unidad_solicitada: Optional[str],
) -> list[str]:
    permitidas = sorted({str(value).strip() for value in unidades_permitidas if value})
    solicitada = _normalizar_unidad_solicitada(unidad_solicitada)
    if not solicitada:
        return permitidas

    permitidas_resueltas = {
        UnidadesService.resolver_codigo(value) or value
        for value in permitidas
    }
    if solicitada not in permitidas_resueltas:
        raise HTTPException(
            status_code=403,
            detail=f"No tiene acceso a la unidad {solicitada}",
        )
    return [solicitada]


def _consultar_agregado(
    *,
    inicio: date,
    fin: date,
    unidades: list[str],
) -> dict[str, Any]:
    where_unidades = _unidades_runtime_where_sql(unidades)
    query = f"""
    SELECT
        SUM(ISNULL(ventas_total, 0)) AS ventas,
        SUM(ISNULL(pax_total, 0)) AS pax,
        SUM(ISNULL(tickets_total, 0)) AS cheques,
        COUNT(DISTINCT fecha_operacion) AS dias,
        COUNT(DISTINCT unidad_negocio_id) AS unidades_con_datos
    FROM vw_Comercial_KPIs_Diarios_v2_Runtime
    WHERE {where_unidades}
      AND fecha_operacion >= '{_fecha_sql(inicio)}'
      AND fecha_operacion < '{_fecha_sql(fin + timedelta(days=1))}'
    """
    rows = _execute_readonly_query(query)
    row = rows[0] if rows else {}
    ventas = float(row.get("ventas") or 0)
    pax = int(row.get("pax") or 0)
    cheques = int(row.get("cheques") or 0)
    return {
        "ventas": ventas,
        "pax": pax,
        "cheques": cheques,
        "pax_promedio": round(ventas / pax, 2) if pax > 0 else None,
        "cheque_promedio": round(ventas / cheques, 2) if cheques > 0 else None,
        "dias": int(row.get("dias") or 0),
        "unidades_con_datos": int(row.get("unidades_con_datos") or 0),
    }


def _consultar_unidades_con_datos(
    *,
    inicio: date,
    fin: date,
    unidades: list[str],
) -> list[str]:
    where_unidades = _unidades_runtime_where_sql(unidades)
    query = f"""
    SELECT DISTINCT unidad_negocio_id
    FROM vw_Comercial_KPIs_Diarios_v2_Runtime
    WHERE {where_unidades}
      AND fecha_operacion >= '{_fecha_sql(inicio)}'
      AND fecha_operacion < '{_fecha_sql(fin + timedelta(days=1))}'
      AND (
          ISNULL(ventas_total, 0) <> 0
          OR ISNULL(pax_total, 0) <> 0
          OR ISNULL(tickets_total, 0) <> 0
      )
    """
    rows = _execute_readonly_query(query)
    return [
        str(row.get("unidad_negocio_id"))
        for row in rows
        if row.get("unidad_negocio_id") not in (None, "")
    ]


def _consultar_ventas_diarias(
    *,
    inicio: date,
    fin: date,
    unidades: list[str],
) -> list[dict[str, Any]]:
    if inicio > fin:
        return []
    where_unidades = _unidades_runtime_where_sql(unidades)
    query = f"""
    SELECT
        fecha_operacion,
        SUM(ISNULL(ventas_total, 0)) AS ventas_total
    FROM vw_Comercial_KPIs_Diarios_v2_Runtime
    WHERE {where_unidades}
      AND fecha_operacion >= '{_fecha_sql(inicio)}'
      AND fecha_operacion < '{_fecha_sql(fin + timedelta(days=1))}'
    GROUP BY fecha_operacion
    ORDER BY fecha_operacion ASC
    """
    return [
        {
            "fecha_operacion": row.get("fecha_operacion"),
            "ventas_total": float(row.get("ventas_total") or 0),
            "completo": True,
        }
        for row in _execute_readonly_query(query)
    ]


def _proyectar_dia(
    *,
    fecha_actual: date,
    ventas_actuales: float,
    unidades: list[str],
) -> dict[str, Any]:
    historico = _consultar_ventas_diarias(
        inicio=fecha_actual - timedelta(days=35),
        fin=fecha_actual - timedelta(days=1),
        unidades=unidades,
    )
    equivalentes = [
        row
        for row in reversed(historico)
        if date.fromisoformat(str(row["fecha_operacion"])[:10]).weekday()
        == fecha_actual.weekday()
    ][:3]
    muestras = [float(row["ventas_total"]) for row in equivalentes]
    promedio = round(mean(muestras), 2) if muestras else 0.0
    ventas_actuales_num = float(ventas_actuales or 0)
    proyectado = (
        round(max(ventas_actuales_num, promedio), 2)
        if (muestras or ventas_actuales_num > 0)
        else None
    )
    if len(muestras) >= 3:
        confianza = NivelConfianza.ALTA
    elif len(muestras) >= 2:
        confianza = NivelConfianza.MEDIA
    elif muestras:
        confianza = NivelConfianza.BAJA
    else:
        confianza = NivelConfianza.SIN_BASE

    return {
        "ventas_reales": round(float(ventas_actuales or 0), 2),
        "proyeccion_total": proyectado,
        "metodo": (
            "PROMEDIO_ULTIMOS_3_DIAS_EQUIVALENTES"
            if muestras
            else "SIN_BASE_HISTORICA"
        ),
        "nivel_confianza": confianza.value,
        "muestras": len(muestras),
        "fechas_referencia": [
            str(row["fecha_operacion"])[:10] for row in equivalentes
        ],
        "promedio_dias_equivalentes": promedio,
    }


def _rango_to_dict(rango: Any) -> dict[str, str]:
    return {
        "fecha_inicio": rango.inicio.isoformat(),
        "fecha_fin": rango.fin.isoformat(),
    }


def _resumen_unidades_comparables(
    unidades_actuales: Iterable[str],
    unidades_inmediatas: Iterable[str],
    unidades_anuales: Iterable[str],
) -> dict[str, Any]:
    resumen = contar_unidades_comparables(unidades_actuales, unidades_anuales)
    actuales = {str(value) for value in unidades_actuales if value not in (None, "")}
    inmediatas = {str(value) for value in unidades_inmediatas if value not in (None, "")}
    resumen.update(
        {
            "periodo_anterior": len(inmediatas),
            "diferencia_periodo_anterior": len(actuales) - len(inmediatas),
            "unidades_periodo_anterior": sorted(inmediatas),
        }
    )
    return resumen


def _consultar_periodos_disponibles(
    *,
    unidades: list[str],
) -> dict[str, Any]:
    """Compatibilidad del router con el servicio temporal compartido."""
    return build_temporal_availability(
        units=unidades,
        readonly_query=_execute_readonly_query,
        units_where_builder=_unidades_runtime_where_sql,
    )


@router.get("/periodos/disponibles")
async def obtener_periodos_disponibles(
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user_dual_dependency()),
):
    """Cobertura temporal canónica disponible para filtros de tableros."""

    try:
        permitidas = _require_unidades_permitidas(
            await get_unidades_permitidas_v2(current_user)
        )
        unidades = _scope_unidades(
            permitidas,
            unidad_negocio_pk,
        )

        disponibilidad = await asyncio.to_thread(
            _consultar_periodos_disponibles,
            unidades=unidades,
        )

        response = {
            **disponibilidad,
            "trazabilidad": {
                "fuente": "vw_Comercial_KPIs_Diarios_v2_Runtime",
                "campo_temporal": "fecha_operacion",
                "sql_vivo": False,
                "mongodb": False,
                "hardcode": False,
                "unidades_rbac": unidades,
            },
        }

        return {
            "success": True,
            "data": serialize_response(response),
        }

    except HTTPException:
        raise
    except Exception as exc:
        logger.exception(
            "[PERIODOS-DISPONIBLES] Error consultando cobertura temporal: %s",
            exc,
        )
        raise HTTPException(
            status_code=500,
            detail=(
                "No fue posible consultar la disponibilidad "
                "temporal canónica"
            ),
        ) from exc


class PeriodoHistoricoSeleccionado(BaseModel):
    anio: int = Field(..., ge=1900, le=9999)
    meses: list[int] = Field(..., min_length=1)

    @field_validator("meses")
    @classmethod
    def validar_meses(cls, values: list[int]) -> list[int]:
        normalized = sorted({int(value) for value in values})
        if not normalized or any(value < 1 or value > 12 for value in normalized):
            raise ValueError("Los meses deben estar entre 1 y 12")
        return normalized


class PeriodosHistoricosRequest(BaseModel):
    periodos: list[PeriodoHistoricoSeleccionado] = Field(
        ...,
        min_length=1,
    )
    unidad_negocio_pk: Optional[str] = None


def _normalizar_periodos_historicos(
    periodos: list[PeriodoHistoricoSeleccionado],
) -> list[dict[str, Any]]:
    grouped: dict[int, set[int]] = {}

    for periodo in periodos:
        grouped.setdefault(periodo.anio, set()).update(periodo.meses)

    return [
        {
            "anio": anio,
            "meses": sorted(grouped[anio]),
        }
        for anio in sorted(grouped, reverse=True)
    ]


def _periodos_where_sql(
    periodos: list[dict[str, Any]],
    alias: str = "k",
) -> str:
    clauses = []

    for periodo in periodos:
        anio = int(periodo["anio"])
        meses = ",".join(str(int(value)) for value in periodo["meses"])
        clauses.append(
            f"(YEAR({alias}.fecha_operacion) = {anio} "
            f"AND MONTH({alias}.fecha_operacion) IN ({meses}))"
        )

    if not clauses:
        return "1 = 0"

    return "(" + " OR ".join(clauses) + ")"


def _consultar_periodos_agregados(
    *,
    periodos: list[dict[str, Any]],
    unidades: list[str],
) -> dict[str, Any]:
    """Agrega exclusivamente los meses/años solicitados.

    No usa rangos continuos para selecciones discontinuas.
    Lee el KPI base persistido, nunca la vista Runtime con overlay.
    No aplica un nuevo criterio de cierre operativo: ese corte pertenece
    al contrato canonico compartido.
    """
    where_unidades = _unidades_runtime_where_sql(unidades)
    where_periodos = _periodos_where_sql(periodos, "k")

    query_totales = f"""
    SELECT
        COUNT(DISTINCT k.fecha_operacion) AS dias,
        COUNT(DISTINCT k.unidad_negocio_id) AS unidades_con_datos,
        MIN(k.fecha_operacion) AS fecha_min,
        MAX(k.fecha_operacion) AS fecha_max,
        SUM(ISNULL(k.ventas_total, 0)) AS ventas_total,
        SUM(ISNULL(k.propinas_total, 0)) AS propinas_total,
        SUM(ISNULL(k.tickets_total, 0)) AS tickets_total,
        SUM(ISNULL(k.pax_total, 0)) AS pax_total
    FROM dbo.Comercial_KPIs_Diarios_v2 AS k
    WHERE {where_unidades}
      AND {where_periodos}
      AND ISNULL(k.activo, 1) = 1
      AND ISNULL(k.es_demo, 0) = 0
    """

    query_unidades = f"""
    SELECT
        CONVERT(varchar(36), k.unidad_negocio_pk) AS unidad_negocio_pk,
        MAX(k.unidad_negocio_id) AS unidad_negocio_codigo,
        MAX(k.unidad_negocio_nombre) AS unidad_negocio_nombre,
        MAX(k.sistema_origen) AS sistema_origen,
        COUNT(DISTINCT k.fecha_operacion) AS dias,
        MIN(k.fecha_operacion) AS fecha_min,
        MAX(k.fecha_operacion) AS fecha_max,
        SUM(ISNULL(k.ventas_total, 0)) AS ventas_total,
        SUM(ISNULL(k.propinas_total, 0)) AS propinas_total,
        SUM(ISNULL(k.tickets_total, 0)) AS tickets_total,
        SUM(ISNULL(k.pax_total, 0)) AS pax_total
    FROM dbo.Comercial_KPIs_Diarios_v2 AS k
    WHERE {where_unidades}
      AND {where_periodos}
      AND ISNULL(k.activo, 1) = 1
      AND ISNULL(k.es_demo, 0) = 0
    GROUP BY k.unidad_negocio_pk
    ORDER BY ventas_total DESC
    """

    total_rows = _execute_readonly_query(query_totales)
    unit_rows = _execute_readonly_query(query_unidades)

    totals = total_rows[0] if total_rows else {}

    def enrich(row: dict[str, Any]) -> dict[str, Any]:
        ventas = float(row.get("ventas_total") or 0)
        tickets = int(row.get("tickets_total") or 0)
        pax = int(row.get("pax_total") or 0)

        return {
            **row,
            "ventas_total": ventas,
            "propinas_total": float(row.get("propinas_total") or 0),
            "tickets_total": tickets,
            "pax_total": pax,
            "cheque_promedio": round(ventas / tickets, 2) if tickets else 0.0,
            "ticket_promedio": round(ventas / tickets, 2) if tickets else 0.0,
            "pax_promedio": round(ventas / pax, 2) if pax else 0.0,
        }

    return {
        "totales": enrich(totals),
        "unidades": [enrich(row) for row in unit_rows],
    }


@router.post("/periodos/agregado")
async def obtener_periodos_agregados(
    payload: PeriodosHistoricosRequest,
    current_user: dict = Depends(get_current_user_dual_dependency()),
):
    """KPIs de periodos históricos explícitos y potencialmente discontinuos."""

    try:
        permitidas = _require_unidades_permitidas(
            await get_unidades_permitidas_v2(current_user)
        )
        unidades = _scope_unidades(
            permitidas,
            payload.unidad_negocio_pk,
        )
        periodos = _normalizar_periodos_historicos(payload.periodos)

        agregado = await asyncio.to_thread(
            _consultar_periodos_agregados,
            periodos=periodos,
            unidades=unidades,
        )

        response = {
            **agregado,
            "modo_periodo": "historical_periods",
            "periodos_seleccionados": periodos,
            "overlay_dia_actual_incluido": False,
            "trazabilidad": {
                "fuente": "Comercial_KPIs_Diarios_v2",
                "campo_temporal": "fecha_operacion",
                "sql_vivo": False,
                "mongodb": False,
                "agregacion_frontend": False,
                "unidades_rbac": unidades,
            },
        }

        return {
            "success": True,
            "data": serialize_response(response),
        }

    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail="No fue posible agregar los periodos históricos",
        ) from exc


_DEFAULT_CONSULTAR_AGREGADO = _consultar_agregado
_DEFAULT_CONSULTAR_UNIDADES_CON_DATOS = _consultar_unidades_con_datos


def _consultar_resumen_comparativo_consolidado(
    *,
    rangos: dict[str, tuple[date, date]],
    unidades: list[str],
) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
    """Consolida en una sola lectura SQL los agregados y unidades activas de multiples rangos."""
    where_unidades = _unidades_runtime_where_sql(unidades)
    clauses = [
        f"(fecha_operacion >= '{_fecha_sql(ini)}' AND fecha_operacion < '{_fecha_sql(fin + timedelta(days=1))}')"
        for ini, fin in rangos.values()
    ]
    query = f"""
    SELECT
        CAST(fecha_operacion AS DATE) AS fecha_operacion,
        unidad_negocio_id,
        SUM(ISNULL(ventas_total, 0)) AS ventas,
        SUM(ISNULL(pax_total, 0)) AS pax,
        SUM(ISNULL(tickets_total, 0)) AS cheques
    FROM vw_Comercial_KPIs_Diarios_v2_Runtime WITH (NOLOCK)
    WHERE {where_unidades}
      AND ({' OR '.join(clauses)})
    GROUP BY CAST(fecha_operacion AS DATE), unidad_negocio_id
    """
    rows = _execute_readonly_query(query)

    agregados: dict[str, dict[str, Any]] = {}
    unidades_con_datos: dict[str, list[str]] = {}

    for key, (ini, fin) in rangos.items():
        ventas = 0.0
        pax = 0
        cheques = 0
        dias_set: set[date] = set()
        units_all: set[str] = set()
        units_nonzero: set[str] = set()

        for row in rows:
            raw_fecha = row.get("fecha_operacion")
            if raw_fecha is None:
                continue
            f = (
                raw_fecha
                if type(raw_fecha) is date
                else (raw_fecha.date() if hasattr(raw_fecha, "date") else date.fromisoformat(str(raw_fecha)[:10]))
            )
            if not (ini <= f <= fin):
                continue
            v = float(row.get("ventas") or 0)
            p = int(row.get("pax") or 0)
            c = int(row.get("cheques") or 0)
            uid = row.get("unidad_negocio_id")
            ventas += v
            pax += p
            cheques += c
            dias_set.add(f)
            if uid not in (None, ""):
                uid_str = str(uid)
                units_all.add(uid_str)
                if v != 0 or p != 0 or c != 0:
                    units_nonzero.add(uid_str)

        agregados[key] = {
            "ventas": ventas,
            "pax": pax,
            "cheques": cheques,
            "pax_promedio": round(ventas / pax, 2) if pax > 0 else None,
            "cheque_promedio": round(ventas / cheques, 2) if cheques > 0 else None,
            "dias": len(dias_set),
            "unidades_con_datos": len(units_all),
        }
        unidades_con_datos[key] = sorted(units_nonzero)

    return agregados, unidades_con_datos


def _tramos_servicio(fecha, turnos):
    from datetime import datetime

    tramos = []
    for turno in turnos:
        inicio = datetime.combine(fecha, turno["hora_inicio"])
        if tramos and inicio < tramos[-1][0]:
            inicio += timedelta(days=1)
        fin = datetime.combine(inicio.date(), turno["hora_fin"])
        if turno["cruza_medianoche"] and fin <= inicio:
            fin += timedelta(days=1)
        if fin <= inicio:
            return None
        if tramos and inicio <= tramos[-1][1]:
            tramos[-1] = (tramos[-1][0], max(fin, tramos[-1][1]))
        else:
            tramos.append((inicio, fin))
    return tramos


def _fraccion_pendiente(fecha, turnos, ahora):
    tramos = _tramos_servicio(fecha, turnos) or []
    duracion = sum((b-a).total_seconds() for a,b in tramos)
    restante = sum(max(0, (b-max(a, ahora)).total_seconds()) for a,b in tramos)
    return restante / duracion if duracion else None


def _perfil_intradia(historia):
    """Minutos desde medianoche operativa, incluyendo servicio posterior a medianoche."""
    from modules.comercial_analytics.repository_tickets import DETAIL_TABLE
    from .repository_readonly import _sql_quote

    fechas = {dia for serie in historia.values() for dia, _ in serie}
    if not fechas:
        return {}
    dias = ",".join(_sql_quote(_fecha_sql(date.fromisoformat(d))) for d in sorted(fechas))
    unidades = ",".join(_sql_quote(u) for u in sorted(historia))
    try:
        filas = _execute_readonly_query(f"""
            WITH tickets AS (
                SELECT unidad_negocio_id, fecha_operacion, numero_ticket,
                       DATEDIFF(minute, CAST(fecha_operacion AS date),
                           CASE WHEN MIN(sistema_origen)<>MAX(sistema_origen) THEN NULL
                            WHEN MAX(sistema_origen)='MPRO' THEN
                            CASE WHEN MIN(ticket_fecha)<>MAX(ticket_fecha) THEN NULL
                            WHEN MIN(ticket_fecha)>=CAST(fecha_operacion AS date) AND CAST(MIN(ticket_fecha) AS time)<>'00:00:00' THEN MIN(ticket_fecha)
                            WHEN MIN(ticket_fecha_alta)>=CAST(fecha_operacion AS date) AND MIN(ticket_fecha_alta)=MAX(ticket_fecha_alta)
                            AND CAST(MIN(ticket_fecha_alta) AS time)<>'00:00:00'
                            AND (MIN(ticket_fecha) IS NULL OR (CAST(MIN(ticket_fecha) AS time)='00:00:00' AND CAST(MIN(ticket_fecha) AS date)=CAST(MIN(ticket_fecha_alta) AS date)))
                            THEN MIN(ticket_fecha_alta) END
                            WHEN MIN(fecha_hora)=MAX(fecha_hora) AND
 (MIN(fecha_hora)>=CAST(fecha_operacion AS date) OR
 (MAX(sistema_origen)='SOFTRESTAURANT' AND MIN(ticket_fecha)=MIN(fecha_hora)
 AND MAX(ticket_fecha)=MIN(fecha_hora) AND MIN(ticket_fecha_cierre)=MAX(ticket_fecha_cierre)
 AND MIN(ticket_fecha_cierre)>=CAST(fecha_operacion AS date) AND MAX(ticket_fecha_cierre)<DATEADD(day,2,CAST(fecha_operacion AS date))))
 THEN MIN(fecha_hora) END) AS minuto,
                       SUM(importe_neto) AS neto
                FROM {DETAIL_TABLE}
                WHERE unidad_negocio_id IN ({unidades}) AND fecha_operacion IN ({dias})
                  AND ISNULL(activo,1)=1 AND ISNULL(es_kpi_valido,1)=1
                  AND ISNULL(cancelado_origen,0)=0 AND numero_ticket IS NOT NULL
                GROUP BY unidad_negocio_id, fecha_operacion, numero_ticket
            )
            SELECT unidad_negocio_id, fecha_operacion, minuto, SUM(neto) AS neto,
                   MIN(neto) AS minimo
            FROM tickets GROUP BY unidad_negocio_id, fecha_operacion, minuto
        """)
    except Exception:
        logger.exception("Perfil intradía no disponible. Se conserva cálculo por tiempo de servicio")
        return {}
    perfil = {}
    for fila in filas:
        clave = (str(fila["unidad_negocio_id"]).strip(), str(fila["fecha_operacion"])[:10])
        perfil.setdefault(clave, []).append(fila)
    return perfil


def _ponderar_corte(codigo, muestras, perfil, fecha, ahora, turnos, pendiente):
    from decimal import Decimal, ROUND_HALF_UP
    from datetime import datetime, time

    base = datetime.combine(fecha, time.min)
    tramos = _tramos_servicio(fecha, turnos)
    dias = []
    vendido = total = Decimal(0)
    for dia, valor in muestras:
        bloques = perfil.get((codigo, dia), [])
        if valor <= 0 or not bloques:
            continue
        suma = parcial = previas = Decimal(0)
        for fila in bloques:
            minuto = fila.get("minuto")
            if minuto is None or fila.get("neto") is None or fila.get("minimo", 0) < 0:
                break
            importe = Decimal(str(fila["neto"]))
            # Las cuentas previas concilian el día contable, pero no prueban consumo en un turno.
            if minuto < 0:
                previas += importe
                continue
            instante = base + timedelta(minutes=int(minuto))
            if not any(a <= instante < b for a, b in tramos):
                break
            suma += importe
            if instante < ahora:
                parcial += importe
        else:
            if suma > 0 and (suma + previas).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) == valor:
                dias.append(dia)
                vendido += parcial
                total += suma
                if len(dias) == 3:
                    break
    if len(dias) < 2:
        return Decimal(1) - Decimal(str(pendiente)), []
    return vendido / total, dias


def _proyeccion_por_turnos(fecha, operaciones):
    from decimal import Decimal, ROUND_HALF_UP
    from core.utils.operational_window import (
        get_mexico_now, get_operational_datetime_range_for_fecha_operacion,
    )

    ahora = get_mexico_now().replace(tzinfo=None, second=0, microsecond=0)
    filtro = _unidades_runtime_where_sql(list(operaciones))
    filas = _execute_readonly_query(f"""
        SELECT unidad_negocio_id, fecha_operacion, SUM(ventas_total) AS ventas
        FROM vw_Comercial_KPIs_Diarios_v2_Runtime
        WHERE {filtro} AND fecha_operacion >= '{_fecha_sql(fecha - timedelta(days=35))}'
          AND fecha_operacion < '{_fecha_sql(fecha)}'
        GROUP BY unidad_negocio_id, fecha_operacion ORDER BY fecha_operacion DESC
    """)
    historia = {u: [] for u in operaciones}
    for fila in filas:
        codigo = str(fila["unidad_negocio_id"]).strip()
        dia = date.fromisoformat(str(fila["fecha_operacion"])[:10])
        if codigo in historia and dia.weekday() == fecha.weekday() and fila["ventas"] is not None:
            historia[codigo].append((dia.isoformat(), Decimal(str(fila["ventas"]))))
    perfil = _perfil_intradia(historia)
    detalle = {}
    acumulado = Decimal(0)
    suma = Decimal(0)
    for codigo, actual in operaciones.items():
        try:
            _, _, meta = get_operational_datetime_range_for_fecha_operacion(codigo, fecha)
            pendiente = _fraccion_pendiente(fecha, meta["turnos"], ahora)
        except (RuntimeError, ValueError, KeyError):
            pendiente = None
        muestras = historia[codigo][:3]
        dias_perfil = []
        meta_corte = None
        importe = None
        if pendiente is not None and (muestras or pendiente == 0):
            promedio = mean(v for _, v in muestras) if muestras else Decimal(0)
            importe = (Decimal(str(actual["ventas"])) + max(Decimal(0), promedio)
                       * Decimal(str(pendiente))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            suma += importe
            if muestras:
                peso, dias_perfil = _ponderar_corte(
                    codigo, historia[codigo], perfil, fecha, ahora, meta["turnos"], pendiente)
                meta_corte = (max(Decimal(0), promedio) * peso).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP)
                acumulado += meta_corte
        detalle[codigo] = {
            "proyeccion_al_corte": float(meta_corte) if meta_corte is not None else None,
            "fechas_perfil": dias_perfil,
            "neto_aperturas_previas_perfil": round(sum(
                float(b["neto"]) for d in dias_perfil for b in perfil[(codigo, d)]
                if b["minuto"] < 0), 2),
            "base_corte": ("Histórico por apertura o alta de comanda" if dias_perfil else
                           "Por tiempo de servicio" if meta_corte is not None else "Sin base"),
            "actual": actual, "proyeccion_total": float(importe) if importe is not None else None,
            "fraccion_pendiente": pendiente, "fechas_referencia": [d for d, _ in muestras],
        }
    completa = bool(detalle) and all(x["proyeccion_total"] is not None for x in detalle.values())
    n = min((len(x["fechas_referencia"]) for x in detalle.values()), default=0)
    bases = {x["base_corte"] for x in detalle.values()}
    return {
        "base_corte": next(iter(bases)) if len(bases) == 1 else "Método variable por unidad",
        "proyeccion_al_corte": float(acumulado) if completa and n else None,
        "ventas_reales": round(sum(x["ventas"] for x in operaciones.values()), 2),
        "proyeccion_total": float(suma) if completa else None,
        "metodo": "VENTAS_MAS_PROMEDIO_EQUIVALENTE_PRORRATEADO_POR_TURNOS",
        "muestras": n, "nivel_confianza": (NivelConfianza.BAJA if completa and n else NivelConfianza.SIN_BASE).value,
        "corte_local": ahora.isoformat(), "por_unidad": detalle,
    }


def _actual_operativo(
    fecha,
    unidades,
    operaciones=None,
    *,
    unidades_sin_snapshot_out=None,
    permitir_exclusion_sin_snapshot=None,
):
    from modules.comercial_analytics.repository_operational import build_current_operation

    codigos = {UnidadesService.resolver_codigo(u) or u for u in unidades}
    if not codigos:
        return None
    corte = build_current_operation(allowed_unit_codes=sorted(codigos))
    filas = corte["items"]
    sin_snapshot = sorted({
        *(corte.get("unidades_sin_snapshot") or []),
        *(
            f["unidad_negocio_id"]
            for f in filas
            if f.get("sin_snapshot_vigente") is True
        ),
    })
    if unidades_sin_snapshot_out is not None:
        unidades_sin_snapshot_out.clear()
        unidades_sin_snapshot_out.extend(sin_snapshot)

    permitidas_excluir = (
        {UnidadesService.resolver_codigo(u) or u for u in permitir_exclusion_sin_snapshot}
        if permitir_exclusion_sin_snapshot
        else set()
    )
    unresolved = [
        u for u in (corte.get("unidades_sin_fecha_operativa") or [])
        if (u.get("unidad_negocio_id") if isinstance(u, dict) else str(u)) not in permitidas_excluir
    ]
    if permitidas_excluir:
        filas_activas = [
            f for f in filas
            if not (
                f["unidad_negocio_id"] in permitidas_excluir
                and f.get("sin_snapshot_vigente") is True
                and not f.get("current_display_policy")
            )
        ]
        excluidas = {
            f["unidad_negocio_id"] for f in filas
        } - {f["unidad_negocio_id"] for f in filas_activas}
        unresolved_excluidas = {
            (u.get("unidad_negocio_id") if isinstance(u, dict) else str(u))
            for u in (corte.get("unidades_sin_fecha_operativa") or [])
        } & permitidas_excluir
        codigos_esperados = codigos - excluidas - unresolved_excluidas
    else:
        filas_activas = filas
        codigos_esperados = codigos

    if (not codigos_esperados
            or corte["fecha_operacion"] != fecha.isoformat()
            or unresolved
            or len(filas_activas) != len(codigos_esperados)
            or {f["unidad_negocio_id"] for f in filas_activas} != codigos_esperados
            or any(not f.get("current_display_policy") or f.get("arrastre_pendiente")
                   or f.get("stale") for f in filas_activas)):
        return None
    if operaciones is not None:
        operaciones.update({f["unidad_negocio_id"]: f["operacion_estimada"] for f in filas_activas})
    if len(filas_activas) == len(filas):
        total = corte["totales"]["operacion_estimada"]
        ventas, pax, cheques = total["ventas"], total["pax"], total["cheques"]
    else:
        ventas = round(sum(float(f["operacion_estimada"]["ventas"]) for f in filas_activas), 2)
        pax = sum(int(f["operacion_estimada"]["pax"]) for f in filas_activas)
        cheques = sum(int(f["operacion_estimada"]["cheques"]) for f in filas_activas)
    return {
        "ventas": ventas, "pax": pax, "cheques": cheques,
        "pax_promedio": round(ventas / pax, 2) if pax else None,
        "cheque_promedio": round(ventas / cheques, 2) if cheques else None,
        "dias": 1, "unidades_con_datos": len(codigos_esperados),
    }


def construir_contrato_periodo_interno(
    *,
    modo: ModoPeriodo,
    fecha_inicio: date,
    fecha_fin: date,
    unidades: list[str],
    fecha_corte_datos: Optional[date] = None,
) -> dict[str, Any]:
    """Construye el contrato canonico compartido por Ejecutivo, Comercial e Inteligencia."""
    periodos = resolver_periodos_comparables(
        modo=modo,
        fecha_inicio=fecha_inicio,
        fecha_fin=fecha_fin,
        fecha_corte_datos=fecha_corte_datos,
    )
    etiquetas = resolver_etiquetas(modo)

    rangos_consulta: dict[str, tuple[date, date]] = {
        "actual": (periodos.actual.inicio, periodos.actual.fin),
        "inmediato": (periodos.inmediato.inicio, periodos.inmediato.fin),
        "anual": (periodos.anual.inicio, periodos.anual.fin),
    }
    necesita_completos = modo is not ModoPeriodo.VENTAS_DIA and not periodos.periodo_cerrado
    if necesita_completos:
        periodos_completos = resolver_periodos_comparables(
            modo=modo,
            fecha_inicio=fecha_inicio,
            fecha_fin=fecha_fin,
            fecha_corte_datos=fecha_fin,
        )
        rangos_consulta["inmediato_completo"] = (
            periodos_completos.inmediato.inicio,
            periodos_completos.inmediato.fin,
        )
        rangos_consulta["anual_completo"] = (
            periodos_completos.anual.inicio,
            periodos_completos.anual.fin,
        )
    else:
        periodos_completos = None

    usar_consolidado = (
        _consultar_agregado is _DEFAULT_CONSULTAR_AGREGADO
        and _consultar_unidades_con_datos is _DEFAULT_CONSULTAR_UNIDADES_CON_DATOS
    )
    if usar_consolidado:
        agregados_map, unidades_map = _consultar_resumen_comparativo_consolidado(
            rangos=rangos_consulta,
            unidades=unidades,
        )
        actual = agregados_map["actual"]
        inmediato = agregados_map["inmediato"]
        anual = agregados_map["anual"]
        unidades_actuales = unidades_map["actual"]
        unidades_inmediatas = unidades_map["inmediato"]
        unidades_anuales = unidades_map["anual"]
    else:
        agregados_map = {}
        actual = _consultar_agregado(
            inicio=periodos.actual.inicio,
            fin=periodos.actual.fin,
            unidades=unidades,
        )
        inmediato = _consultar_agregado(
            inicio=periodos.inmediato.inicio,
            fin=periodos.inmediato.fin,
            unidades=unidades,
        )
        anual = _consultar_agregado(
            inicio=periodos.anual.inicio,
            fin=periodos.anual.fin,
            unidades=unidades,
        )

        unidades_actuales = _consultar_unidades_con_datos(
            inicio=periodos.actual.inicio,
            fin=periodos.actual.fin,
            unidades=unidades,
        )
        unidades_inmediatas = _consultar_unidades_con_datos(
            inicio=periodos.inmediato.inicio,
            fin=periodos.inmediato.fin,
            unidades=unidades,
        )
        unidades_anuales = _consultar_unidades_con_datos(
            inicio=periodos.anual.inicio,
            fin=periodos.anual.fin,
            unidades=unidades,
        )

    operativo = None
    operaciones = {}
    unidades_sin_snapshot: list[str] = []
    if modo is ModoPeriodo.VENTAS_DIA:
        if usar_consolidado and periodos.actual.inicio == periodos.actual.fin:
            unidades_con_historia = (
                set(unidades_actuales) | set(unidades_inmediatas) | set(unidades_anuales)
            )
            codigos_scope = {UnidadesService.resolver_codigo(u) or u for u in unidades}
            onboarding_sin_historia = (
                {u for u in codigos_scope if u not in unidades_con_historia}
                if unidades_con_historia
                else set()
            )
            operativo = _actual_operativo(
                periodos.actual.fin,
                unidades,
                operaciones,
                unidades_sin_snapshot_out=unidades_sin_snapshot,
                permitir_exclusion_sin_snapshot=onboarding_sin_historia or None,
            )
            if operativo is not None:
                actual = operativo
                unidades_actuales = set(operaciones.keys())
        proyeccion = _proyeccion_por_turnos(periodos.actual.fin, operaciones) if operaciones else _proyectar_dia(
            fecha_actual=periodos.actual.fin,
            ventas_actuales=actual["ventas"],
            unidades=unidades,
        )
    else:
        fechas_pendientes = []
        cursor = periodos.actual.fin + timedelta(days=1)
        while cursor <= fecha_fin:
            fechas_pendientes.append(cursor)
            cursor += timedelta(days=1)

        historico_mes = _consultar_ventas_diarias(
            inicio=fecha_inicio,
            fin=periodos.actual.fin,
            unidades=unidades,
        )
        historico_respaldo = _consultar_ventas_diarias(
            inicio=fecha_inicio - timedelta(days=120),
            fin=fecha_inicio - timedelta(days=1),
            unidades=unidades,
        )
        proyeccion = proyectar_mes_por_dia_semana(
            ventas_reales_acumuladas=actual["ventas"],
            fechas_pendientes=fechas_pendientes,
            historico_mes=historico_mes,
            historico_respaldo=historico_respaldo,
        ).to_dict()

    proyeccion_total_raw = proyeccion.get("proyeccion_total")
    proyeccion_total = (
        float(proyeccion_total_raw)
        if proyeccion_total_raw is not None
        else None
    )
    tiene_actual = actual["dias"] > 0 or actual["unidades_con_datos"] > 0
    tiene_inmediato = inmediato["dias"] > 0
    tiene_anual = anual["dias"] > 0
    if necesita_completos and periodos_completos is not None:
        if usar_consolidado:
            inmediato_completo = agregados_map["inmediato_completo"]
            anual_completo = agregados_map["anual_completo"]
        else:
            inmediato_completo = _consultar_agregado(
                inicio=periodos_completos.inmediato.inicio,
                fin=periodos_completos.inmediato.fin,
                unidades=unidades,
            )
            anual_completo = _consultar_agregado(
                inicio=periodos_completos.anual.inicio,
                fin=periodos_completos.anual.fin,
                unidades=unidades,
            )
        base_proy_inmediato = (
            inmediato_completo["ventas"] if inmediato_completo["dias"] > 0 else None
        )
        base_proy_anual = (
            anual_completo["ventas"] if anual_completo["dias"] > 0 else None
        )
    else:
        base_proy_inmediato = inmediato["ventas"] if tiene_inmediato else None
        base_proy_anual = anual["ventas"] if tiene_anual else None
    es_intradia_vs_jornada_completa = (
        modo is ModoPeriodo.VENTAS_DIA and not periodos.periodo_cerrado
    )
    return {
        "modo_periodo": modo.value,
        "etiquetas": asdict(etiquetas),
        "periodos": {
            "actual": _rango_to_dict(periodos.actual),
            "inmediato": _rango_to_dict(periodos.inmediato),
            "anual": _rango_to_dict(periodos.anual),
            "periodo_cerrado": periodos.periodo_cerrado,
            "fecha_corte_datos": periodos.actual.fin.isoformat(),
            "comparativo_intradia_vs_jornada_completa": es_intradia_vs_jornada_completa,
        },
        "actual": actual,
        "comparativos": {
            "comparativo_intradia_vs_jornada_completa": es_intradia_vs_jornada_completa,
            "base_comparativa": (
                "JORNADA_COMPLETA_CERRADA"
                if es_intradia_vs_jornada_completa
                else "PERIODO_EQUIVALENTE_CERRADO"
            ),
            "inmediato": {
                **inmediato,
                "ventas_periodo_completo": base_proy_inmediato,
                "var_ventas": calcular_variacion(
                    actual["ventas"] if tiene_actual else None,
                    inmediato["ventas"] if tiene_inmediato else None,
                ),
                "var_pax": calcular_variacion(
                    actual["pax"] if tiene_actual else None,
                    inmediato["pax"] if tiene_inmediato else None,
                ),
                "var_cheques": calcular_variacion(
                    actual["cheques"] if tiene_actual else None,
                    inmediato["cheques"] if tiene_inmediato else None,
                ),
                "var_proyeccion": calcular_variacion(
                    proyeccion_total,
                    base_proy_inmediato,
                ),
            },
            "anual": {
                **anual,
                "ventas_periodo_completo": base_proy_anual,
                "var_ventas": calcular_variacion(
                    actual["ventas"] if tiene_actual else None,
                    anual["ventas"] if tiene_anual else None,
                ),
                "var_pax": calcular_variacion(
                    actual["pax"] if tiene_actual else None,
                    anual["pax"] if tiene_anual else None,
                ),
                "var_cheques": calcular_variacion(
                    actual["cheques"] if tiene_actual else None,
                    anual["cheques"] if tiene_anual else None,
                ),
                "var_proyeccion": calcular_variacion(
                    proyeccion_total,
                    base_proy_anual,
                ),
            },
        },
        "proyeccion": proyeccion,
        "unidades_con_datos": _resumen_unidades_comparables(
            unidades_actuales,
            unidades_inmediatas,
            unidades_anuales,
        ),
        "trazabilidad": {
            "fuente_actual": "Comercial_Ventas_Dia_Abiertas_v2" if operativo is not None else "vw_Comercial_KPIs_Diarios_v2_Runtime",
            "fuente": "vw_Comercial_KPIs_Diarios_v2_Runtime",
            "sql_vivo": False,
            "mongodb": False,
            "unidades_rbac": unidades,
            **({"unidades_sin_snapshot": unidades_sin_snapshot} if unidades_sin_snapshot else {}),
        },
    }


@router.get("/periodos/contrato")
async def obtener_contrato_periodo(
    modo: ModoPeriodo = Query(..., description="ventas_dia o mensual"),
    fecha_inicio: date = Query(...),
    fecha_fin: date = Query(...),
    fecha_corte_datos: Optional[date] = Query(None),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user_dual_dependency()),
):
    """Devuelve comparativos, etiquetas y proyeccion con una sola semantica."""

    try:
        permitidas = _require_unidades_permitidas(
            await get_unidades_permitidas_v2(current_user)
        )
        unidades = _scope_unidades(permitidas, unidad_negocio_pk)
        response = await asyncio.to_thread(
            construir_contrato_periodo_interno,
            modo=modo,
            fecha_inicio=fecha_inicio,
            fecha_fin=fecha_fin,
            fecha_corte_datos=fecha_corte_datos,
            unidades=unidades,
        )
        return {"success": True, "data": serialize_response(response)}
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail="No fue posible construir el contrato canonico de periodo",
        ) from exc
