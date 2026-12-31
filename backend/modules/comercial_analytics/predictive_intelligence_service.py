"""Motor canónico de Inteligencia Predictiva Comercial (Frente D — Worker 14.0 / M5).

Evidencia reutilizada: M5 ``SEM-REQUEST-6ABED079E52C57E0105CE92A`` (CERTIFIED_READ_ONLY).

Lógica pura determinista (sin dependencias SQL ni HTTP):
1. **Pronósticos**: reutiliza directamente ``proyectar_mes_por_dia_semana``
   (prohibida extrapolación lineal 31/8), diferenciando ventas reales,
   ventas pendientes proyectadas y proyección total.
2. **Walk-forward Backtesting & Champion/Challenger**:
   - ``DIA_SEMANA_ESTACIONAL`` (Champion base canónico)
   - ``EWMA_DIA_SEMANA`` (Challenger exponencial por día de la semana)
   - ``NAIVE_ESTACIONAL_7D`` (Referencia estacional 7 días para MASE)
   Calcula **MAPE**, **WAPE**, **MASE** y **Forecast Bias (%)** estrictamente
   fuera de muestra (out-of-sample) y nunca reporta la meta <= 5% como
   cumplida sin evidencia real suficiente.
3. **Intervalos de predicción (P10 / P50 / P90)**: calibrados sobre residuales
   empíricos del backtesting (o ``SIN_BASE_RESIDUAL`` si faltan observaciones).
4. **Factores externos y explicabilidad**: CANIRAC, ocupación hotelera y
   calendario especial, diferenciando explícitamente ``OBSERVADO`` vs
   ``NO_DISPONIBLE`` (sin inventar datos ni consultar fuentes LIVE).
5. **Simulaciones what-if**: deterministas sobre precio, elasticidad, PAX,
   ocupación hotelera y días cerrados (sin mutar SQL).
6. **Alertas predictivas y seguimiento de recomendaciones**: alertas por banda
   P10/P90, deriva de sesgo y error WAPE, más recomendaciones trazables con
   estado y seguimiento de impacto.
"""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from datetime import date, timedelta
from statistics import mean
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from modules.comercial_v2.periodos import proyectar_mes_por_dia_semana

MODELO_CHAMPION_DOW = "DIA_SEMANA_ESTACIONAL"
MODELO_CHALLENGER_EWMA = "EWMA_DIA_SEMANA"
MODELO_NAIVE_7D = "NAIVE_ESTACIONAL_7D"

ESTADO_FACTOR_OBSERVADO = "OBSERVADO"
ESTADO_FACTOR_NO_DISPONIBLE = "NO_DISPONIBLE"

META_PRECISION_WAPE_PCT = 5.0
MIN_OBSERVACIONES_BACKTEST = 7


def _to_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _coerce_date(value: Any) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _r2(value: float) -> float:
    return round(float(value), 2)


def _r4(value: float) -> float:
    return round(float(value), 4)


def _quantile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = max(0.0, min(1.0, q)) * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo]))


def _normalizar_serie_diaria(historico_rows: Iterable[Mapping[str, Any]]) -> List[tuple[date, float]]:
    por_fecha: Dict[date, float] = defaultdict(float)
    for row in historico_rows:
        raw_f = row.get("fecha_operacion") or row.get("fecha")
        raw_v = row.get("ventas_total") if row.get("ventas_total") is not None else row.get("ventas")
        if raw_f in (None, "") or raw_v is None:
            continue
        f = _coerce_date(raw_f)
        por_fecha[f] += _to_float(raw_v, 0.0)
    return sorted(por_fecha.items(), key=lambda x: x[0])


def _predict_dow_mean(history: Sequence[tuple[date, float]], target_date: date, window: int = 4) -> Optional[float]:
    same_dow = [v for d, v in history if d.weekday() == target_date.weekday()]
    if not same_dow:
        return None
    recent = same_dow[-max(1, window):]
    return float(mean(recent))


def _predict_dow_ewma(history: Sequence[tuple[date, float]], target_date: date, alpha: float = 0.50) -> Optional[float]:
    same_dow = [v for d, v in history if d.weekday() == target_date.weekday()]
    if not same_dow:
        return None
    est = float(same_dow[0])
    for v in same_dow[1:]:
        est = alpha * float(v) + (1.0 - alpha) * est
    return est


def _predict_naive_7d(history: Sequence[tuple[date, float]], target_date: date) -> Optional[float]:
    lookup = dict(history)
    prev = target_date - timedelta(days=7)
    if prev in lookup:
        return float(lookup[prev])
    same_dow = [v for d, v in history if d.weekday() == target_date.weekday()]
    return float(same_dow[-1]) if same_dow else None


def _evaluar_metricas_modelo(
    pares: Sequence[tuple[float, float]],
    *,
    mae_naive_escala: Optional[float],
) -> Dict[str, Any]:
    """Calcula MAPE, WAPE, MASE, Forecast Bias (%) y residuales relativos."""
    n = len(pares)
    if n == 0:
        return {
            "observaciones": 0,
            "mape_pct": None,
            "wape_pct": None,
            "mase": None,
            "forecast_bias_pct": None,
            "objetivo_5pct_cumplido": False,
            "residuales_relativos": [],
        }

    abs_errors = [abs(actual - pred) for actual, pred in pares]
    signed_errors = [pred - actual for actual, pred in pares]
    sum_actual = sum(actual for actual, _ in pares)
    mae = sum(abs_errors) / n

    ape_list = [abs(actual - pred) / actual for actual, pred in pares if actual > 0]
    mape_pct = _r2((sum(ape_list) / len(ape_list)) * 100.0) if ape_list else None
    wape_pct = _r2((sum(abs_errors) / sum_actual) * 100.0) if sum_actual > 0 else None
    bias_pct = _r2((sum(signed_errors) / sum_actual) * 100.0) if sum_actual > 0 else None
    mase = _r4(mae / mae_naive_escala) if (mae_naive_escala and mae_naive_escala > 0) else None

    residuales_rel = sorted(
        (actual - pred) / pred
        for actual, pred in pares
        if pred > 0
    )

    cumple_meta = bool(
        n >= MIN_OBSERVACIONES_BACKTEST
        and wape_pct is not None
        and wape_pct <= META_PRECISION_WAPE_PCT
    )
    return {
        "observaciones": n,
        "mape_pct": mape_pct,
        "wape_pct": wape_pct,
        "mase": mase,
        "forecast_bias_pct": bias_pct,
        "objetivo_5pct_cumplido": cumple_meta,
        "residuales_relativos": residuales_rel,
    }


def ejecutar_walk_forward_backtest(
    historico_rows: Iterable[Mapping[str, Any]],
    *,
    ventana_minima_entrenamiento: int = 14,
    ewma_alpha: float = 0.50,
) -> Dict[str, Any]:
    """Ejecuta backtesting walk-forward estricto (out-of-sample) Champion/Challenger."""
    serie = _normalizar_serie_diaria(historico_rows)
    if len(serie) <= ventana_minima_entrenamiento:
        return {
            "estado": "INSUFICIENTE_HISTORICO",
            "observaciones_serie": len(serie),
            "ventana_minima_entrenamiento": ventana_minima_entrenamiento,
            "modelo_ganador": MODELO_CHAMPION_DOW,
            "meta_precision_pct": META_PRECISION_WAPE_PCT,
            "meta_cumplida_con_evidencia": False,
            "modelos": {},
            "residuales_relativos_ganador": [],
        }

    pares_dow: List[tuple[float, float]] = []
    pares_ewma: List[tuple[float, float]] = []
    pares_naive: List[tuple[float, float]] = []

    for idx in range(ventana_minima_entrenamiento, len(serie)):
        train = serie[:idx]
        target_d, actual_v = serie[idx]
        if actual_v <= 0:
            continue
        p_dow = _predict_dow_mean(train, target_d)
        p_ewma = _predict_dow_ewma(train, target_d, alpha=ewma_alpha)
        p_naive = _predict_naive_7d(train, target_d)
        if p_dow is not None:
            pares_dow.append((actual_v, p_dow))
        if p_ewma is not None:
            pares_ewma.append((actual_v, p_ewma))
        if p_naive is not None:
            pares_naive.append((actual_v, p_naive))

    mae_naive_escala = (
        sum(abs(a - p) for a, p in pares_naive) / len(pares_naive)
        if pares_naive
        else None
    )

    resultados_modelos = {
        MODELO_CHAMPION_DOW: _evaluar_metricas_modelo(pares_dow, mae_naive_escala=mae_naive_escala),
        MODELO_CHALLENGER_EWMA: _evaluar_metricas_modelo(pares_ewma, mae_naive_escala=mae_naive_escala),
        MODELO_NAIVE_7D: _evaluar_metricas_modelo(pares_naive, mae_naive_escala=mae_naive_escala),
    }

    # Selección objetiva por menor WAPE (desempate por menor MAPE, preferencia Champion)
    candidatos = [
        (nombre, m)
        for nombre, m in resultados_modelos.items()
        if m["wape_pct"] is not None and m["observaciones"] > 0
    ]
    if candidatos:
        candidatos.sort(
            key=lambda kv: (
                kv[1]["wape_pct"],
                kv[1]["mape_pct"] if kv[1]["mape_pct"] is not None else 999.0,
                0 if kv[0] == MODELO_CHAMPION_DOW else 1,
            )
        )
        ganador = candidatos[0][0]
    else:
        ganador = MODELO_CHAMPION_DOW

    res_ganador = resultados_modelos[ganador]
    residuales_ganador = list(res_ganador.get("residuales_relativos") or [])

    modelos_publicos = {
        k: {mk: mv for mk, mv in v.items() if mk != "residuales_relativos"}
        for k, v in resultados_modelos.items()
    }

    return {
        "estado": "EVALUADO" if res_ganador["observaciones"] >= MIN_OBSERVACIONES_BACKTEST else "MUESTRA_LIMITADA",
        "observaciones_serie": len(serie),
        "observaciones_evaluadas": res_ganador["observaciones"],
        "ventana_minima_entrenamiento": ventana_minima_entrenamiento,
        "modelo_ganador": ganador,
        "meta_precision_pct": META_PRECISION_WAPE_PCT,
        "meta_cumplida_con_evidencia": bool(res_ganador["objetivo_5pct_cumplido"]),
        "modelos": modelos_publicos,
        "residuales_relativos_ganador": residuales_ganador,
    }


def evaluar_factores_externos_explicabilidad(
    *,
    proyeccion_base_pendiente: float,
    factores_externos: Optional[Mapping[str, Any]] = None,
    sensibilidades: Optional[Mapping[str, float]] = None,
) -> Dict[str, Any]:
    """Evalúa CANIRAC, ocupación hotelera y calendario especial con explicabilidad fail-closed.

    Nunca inventa valores: todo factor sin dato observado se reporta como
    ``NO_DISPONIBLE`` con impacto 0.0 MXN.
    """
    raw = dict(factores_externos or {})
    sens = {
        "canirac_delta_pct": _to_float((sensibilidades or {}).get("canirac_delta_pct"), 0.35),
        "ocupacion_hotelera_delta_pp": _to_float((sensibilidades or {}).get("ocupacion_hotelera_delta_pp"), 0.45),
        "calendario_especial_impacto_pct": _to_float((sensibilidades or {}).get("calendario_especial_impacto_pct"), 1.00),
    }

    factores_def = [
        (
            "canirac_indice_sectorial",
            "Índice sectorial restaurantero CANIRAC",
            raw.get("canirac_delta_pct"),
            sens["canirac_delta_pct"],
            "Variación porcentual interanual CANIRAC aplicada con elasticidad sectorial.",
        ),
        (
            "ocupacion_hotelera_plaza",
            "Ocupación hotelera de la plaza",
            raw.get("ocupacion_hotelera_delta_pp"),
            sens["ocupacion_hotelera_delta_pp"],
            "Diferencia en puntos porcentuales de ocupación hotelera local vs base histórica.",
        ),
        (
            "calendario_especial_eventos",
            "Calendario laboral y eventos confirmados",
            raw.get("calendario_especial_impacto_pct"),
            sens["calendario_especial_impacto_pct"],
            "Ajuste por días festivos, puentes o eventos confirmados en calendario corporativo.",
        ),
    ]

    contribuciones: List[Dict[str, Any]] = []
    ajuste_pct_total = 0.0
    observados = 0

    for codigo, nombre, valor_raw, peso, explicacion in factores_def:
        if valor_raw is None or valor_raw == "":
            contribuciones.append({
                "factor": codigo,
                "nombre": nombre,
                "estado": ESTADO_FACTOR_NO_DISPONIBLE,
                "valor_observado": None,
                "sensibilidad": _r4(peso),
                "impacto_pct": 0.0,
                "impacto_mxn": 0.0,
                "explicabilidad": "Sin dato observado cargado en EDARSAHUB; no se aplica ajuste sintético.",
            })
            continue
        val = _to_float(valor_raw, 0.0)
        imp_pct = max(-35.0, min(35.0, val * peso))
        imp_mxn = proyeccion_base_pendiente * (imp_pct / 100.0)
        ajuste_pct_total += imp_pct
        observados += 1
        contribuciones.append({
            "factor": codigo,
            "nombre": nombre,
            "estado": ESTADO_FACTOR_OBSERVADO,
            "valor_observado": _r2(val),
            "sensibilidad": _r4(peso),
            "impacto_pct": _r2(imp_pct),
            "impacto_mxn": _r2(imp_mxn),
            "explicabilidad": explicacion,
        })

    ajuste_pct_acotado = max(-40.0, min(40.0, ajuste_pct_total))
    ajuste_mxn_total = _r2(proyeccion_base_pendiente * (ajuste_pct_acotado / 100.0))

    return {
        "factores_observados": observados,
        "factores_no_disponibles": len(factores_def) - observados,
        "ajuste_total_pct": _r2(ajuste_pct_acotado),
        "ajuste_total_mxn": ajuste_mxn_total,
        "contribuciones": contribuciones,
    }


def simular_escenario_what_if(
    *,
    ventas_reales_acumuladas: float,
    ventas_pendientes_base: float,
    tickets_base: int = 0,
    pax_base: int = 0,
    delta_precio_pct: float = 0.0,
    elasticidad_precio: float = -0.35,
    delta_pax_pct: float = 0.0,
    delta_ocupacion_hotelera_pp: float = 0.0,
    sensibilidad_ocupacion_hotelera: float = 0.45,
    dias_pendientes_totales: int = 0,
    dias_cierre_adicionales: int = 0,
) -> Dict[str, Any]:
    """Simulación determinista What-If sobre ventas pendientes (sin mutar SQL)."""
    if dias_cierre_adicionales < 0:
        raise ValueError("dias_cierre_adicionales no puede ser negativo")
    if dias_pendientes_totales > 0 and dias_cierre_adicionales > dias_pendientes_totales:
        raise ValueError("dias_cierre_adicionales no puede exceder los días pendientes")

    factor_dias = (
        (dias_pendientes_totales - dias_cierre_adicionales) / dias_pendientes_totales
        if dias_pendientes_totales > 0
        else 1.0
    )
    efecto_volumen_por_precio_pct = delta_precio_pct * elasticidad_precio
    efecto_ocupacion_pct = delta_ocupacion_hotelera_pp * sensibilidad_ocupacion_hotelera

    factor_precio = max(0.20, 1.0 + (delta_precio_pct / 100.0))
    factor_volumen = max(
        0.10,
        1.0 + ((delta_pax_pct + efecto_volumen_por_precio_pct + efecto_ocupacion_pct) / 100.0),
    )

    pendientes_sim = _r2(ventas_pendientes_base * factor_dias * factor_precio * factor_volumen)
    total_base = _r2(ventas_reales_acumuladas + ventas_pendientes_base)
    total_sim = _r2(ventas_reales_acumuladas + pendientes_sim)
    delta_mxn = _r2(total_sim - total_base)
    delta_pct = _r2((delta_mxn / total_base) * 100.0) if total_base > 0 else 0.0

    pax_sim = int(round(pax_base * factor_volumen * factor_dias)) if pax_base > 0 else 0
    tickets_sim = int(round(tickets_base * factor_volumen * factor_dias)) if tickets_base > 0 else 0

    return {
        "schema": "edarsahub.comercial.simulacion-whatif.frente-d.v1",
        "solo_simulacion_sin_mutacion_sql": True,
        "parametros": {
            "delta_precio_pct": _r2(delta_precio_pct),
            "elasticidad_precio": _r4(elasticidad_precio),
            "delta_pax_pct": _r2(delta_pax_pct),
            "delta_ocupacion_hotelera_pp": _r2(delta_ocupacion_hotelera_pp),
            "dias_cierre_adicionales": dias_cierre_adicionales,
        },
        "escenario_base": {
            "ventas_reales_acumuladas": _r2(ventas_reales_acumuladas),
            "ventas_pendientes_base": _r2(ventas_pendientes_base),
            "proyeccion_total_base": total_base,
            "tickets_base": tickets_base,
            "pax_base": pax_base,
        },
        "escenario_simulado": {
            "ventas_reales_acumuladas": _r2(ventas_reales_acumuladas),
            "ventas_pendientes_simuladas": pendientes_sim,
            "proyeccion_total_simulada": total_sim,
            "delta_ventas_mxn": delta_mxn,
            "delta_ventas_pct": delta_pct,
            "tickets_simulados": tickets_sim,
            "pax_simulados": pax_sim,
            "cheque_promedio_simulado": _r2(total_sim / tickets_sim) if tickets_sim > 0 else 0.0,
            "consumo_por_persona_simulado": _r2(total_sim / pax_sim) if pax_sim > 0 else 0.0,
        },
    }


def construir_inteligencia_predictiva(
    *,
    fecha_corte: date,
    ventas_reales_acumuladas: float,
    fechas_pendientes: Sequence[date],
    historico_mes: Iterable[Mapping[str, Any]],
    historico_respaldo: Iterable[Mapping[str, Any]] = (),
    presupuesto_objetivo: Optional[float] = None,
    factores_externos: Optional[Mapping[str, Any]] = None,
    seguimiento_recomendaciones: Optional[Mapping[str, Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """Construye el diagnóstico predictivo integral (Frente D / M5)."""
    proy_base = proyectar_mes_por_dia_semana(
        ventas_reales_acumuladas=ventas_reales_acumuladas,
        fechas_pendientes=fechas_pendientes,
        historico_mes=historico_mes,
        historico_respaldo=historico_respaldo,
    )

    serie_combinada = list(historico_respaldo) + list(historico_mes)
    backtest = ejecutar_walk_forward_backtest(serie_combinada)
    residuales_rel = backtest.pop("residuales_relativos_ganador", [])

    externos = evaluar_factores_externos_explicabilidad(
        proyeccion_base_pendiente=proy_base.ventas_pendientes_proyectadas,
        factores_externos=factores_externos,
    )

    pendiente_ajustada = _r2(max(0.0, proy_base.ventas_pendientes_proyectadas + externos["ajuste_total_mxn"]))
    proyeccion_p50 = _r2(proy_base.ventas_reales + pendiente_ajustada)

    # Intervalos de predicción P10/P50/P90 calibrados desde residuales empíricos reales
    if len(residuales_rel) >= MIN_OBSERVACIONES_BACKTEST and pendiente_ajustada > 0:
        q10 = max(-0.60, min(0.0, _quantile(residuales_rel, 0.10)))
        q90 = max(0.0, min(0.80, _quantile(residuales_rel, 0.90)))
        p10 = _r2(proy_base.ventas_reales + max(0.0, pendiente_ajustada * (1.0 + q10)))
        p90 = _r2(proy_base.ventas_reales + max(0.0, pendiente_ajustada * (1.0 + q90)))
        calibracion_intervalo = "CALIBRADO_EMPIRICO"
    else:
        p10 = None
        p90 = None
        calibracion_intervalo = "SIN_BASE_RESIDUAL"

    # Alertas predictivas deterministas
    alertas: List[Dict[str, Any]] = []
    modelo_ganador = backtest["modelo_ganador"]
    metricas_ganador = backtest["modelos"].get(modelo_ganador) or {}
    wape = metricas_ganador.get("wape_pct")
    bias = metricas_ganador.get("forecast_bias_pct")

    if wape is not None and wape > META_PRECISION_WAPE_PCT:
        alertas.append({
            "codigo": "ERROR_WAPE_SOBRE_UMBRAL",
            "severidad": "MEDIA",
            "valor": wape,
            "umbral": META_PRECISION_WAPE_PCT,
            "mensaje": (
                f"El error WAPE walk-forward actual ({wape:.2f}%) supera el objetivo de {META_PRECISION_WAPE_PCT:.1f}%; "
                "se mantiene visibilidad honesta sin declarar meta cumplida."
            ),
        })
    if bias is not None and abs(bias) >= 5.0:
        alertas.append({
            "codigo": "SESGO_PRONOSTICO_ALTO",
            "severidad": "MEDIA",
            "valor": bias,
            "umbral": 5.0,
            "mensaje": f"Se detecta sesgo sistemático en el pronóstico ({bias:+.2f}%).",
        })
    if presupuesto_objetivo and presupuesto_objetivo > 0:
        brecha_pres = _r2(proyeccion_p50 - presupuesto_objetivo)
        if p90 is not None and p90 < presupuesto_objetivo:
            alertas.append({
                "codigo": "PROYECCION_P90_BAJO_PRESUPUESTO",
                "severidad": "ALTA",
                "valor": p90,
                "umbral": _r2(presupuesto_objetivo),
                "brecha_mxn": brecha_pres,
                "mensaje": (
                    f"Incluso el escenario optimista P90 ({p90:,.2f}) queda por debajo "
                    f"del presupuesto ({presupuesto_objetivo:,.2f})."
                ),
            })
        elif brecha_pres < 0:
            alertas.append({
                "codigo": "BRECHA_PRONOSTICO_VS_PRESUPUESTO",
                "severidad": "MEDIA",
                "valor": proyeccion_p50,
                "umbral": _r2(presupuesto_objetivo),
                "brecha_mxn": brecha_pres,
                "mensaje": f"La proyección P50 ({proyeccion_p50:,.2f}) presenta una brecha de {brecha_pres:,.2f} vs presupuesto.",
            })
    if externos["factores_no_disponibles"] > 0:
        alertas.append({
            "codigo": "FACTORES_EXTERNOS_PARCIALES",
            "severidad": "BAJA",
            "valor": externos["factores_no_disponibles"],
            "umbral": 0,
            "mensaje": (
                f"{externos['factores_no_disponibles']} factor(es) externo(s) (CANIRAC/ocupación hotelera/calendario) "
                "no cuentan con dato observado; se reportan explícitamente sin inventar valores."
            ),
        })

    # Recomendaciones trazables con estado de seguimiento
    seguimiento_map = seguimiento_recomendaciones or {}
    recomendaciones_raw = []
    if presupuesto_objetivo and presupuesto_objetivo > 0 and proyeccion_p50 < presupuesto_objetivo:
        brecha = _r2(presupuesto_objetivo - proyeccion_p50)
        recomendaciones_raw.append({
            "tipo": "CIERRE_BRECHA_PRESUPUESTO",
            "prioridad": "ALTA",
            "titulo": "Activar campaña de cheque promedio y días valle para cerrar brecha proyectada",
            "impacto_esperado_mxn": brecha,
            "fundamento": f"Proyección P50={proyeccion_p50:,.2f} vs Presupuesto={presupuesto_objetivo:,.2f}.",
        })
    if externos["factores_no_disponibles"] > 0:
        recomendaciones_raw.append({
            "tipo": "COMPLETAR_FACTORES_EXTERNOS",
            "prioridad": "MEDIA",
            "titulo": "Cargar series vigentes de CANIRAC y ocupación hotelera en EDARSAHUB",
            "impacto_esperado_mxn": None,
            "fundamento": f"Actualmente hay {externos['factores_no_disponibles']} factor(es) externo(s) sin dato observado.",
        })
    if wape is not None and wape > META_PRECISION_WAPE_PCT:
        recomendaciones_raw.append({
            "tipo": "RECALIBRAR_HORIZONTE_ESTACIONAL",
            "prioridad": "MEDIA",
            "titulo": "Revisar días atípicos/cierres parciales en calendario operativo para reducir WAPE",
            "impacto_esperado_mxn": None,
            "fundamento": f"WAPE actual {wape:.2f}% (objetivo <= {META_PRECISION_WAPE_PCT:.1f}%).",
        })

    recomendaciones: List[Dict[str, Any]] = []
    for rec in recomendaciones_raw:
        rec_id = "REC-" + hashlib.sha256(f"{fecha_corte.isoformat()}|{rec['tipo']}".encode("utf-8")).hexdigest()[:12].upper()
        seg = seguimiento_map.get(rec_id) or {}
        recomendaciones.append({
            "recomendacion_id": rec_id,
            **rec,
            "estado_seguimiento": str(seg.get("estado") or "PROPUESTA").upper(),
            "responsable": seg.get("responsable"),
            "impacto_observado_mxn": seg.get("impacto_observado_mxn"),
        })

    return {
        "schema": "edarsahub.comercial.inteligencia-predictiva.frente-d.v1",
        "evidencia_base": "SEM-REQUEST-6ABED079E52C57E0105CE92A",
        "fecha_corte": fecha_corte.isoformat(),
        "pronostico": {
            "ventas_reales_acumuladas": proy_base.ventas_reales,
            "ventas_pendientes_base": proy_base.ventas_pendientes_proyectadas,
            "ajuste_factores_externos_mxn": externos["ajuste_total_mxn"],
            "ventas_pendientes_ajustadas": pendiente_ajustada,
            "proyeccion_total_base": proy_base.proyeccion_total,
            "proyeccion_p50": proyeccion_p50,
            "periodo_cerrado": proy_base.periodo_cerrado,
            "metodo_base": proy_base.metodo,
            "nivel_confianza": proy_base.nivel_confianza.value,
            "dias_pendientes": len(fechas_pendientes),
            "intervalo_prediccion": {
                "calibracion": calibracion_intervalo,
                "p10": p10,
                "p50": proyeccion_p50,
                "p90": p90,
            },
            "detalle_dia_semana": [
                {
                    "dia_semana": d.dia_semana,
                    "nombre": d.nombre,
                    "dias_pendientes": d.dias_pendientes,
                    "promedio_ventas": d.promedio_ventas,
                    "muestras": d.muestras,
                    "metodo": d.metodo,
                    "nivel_confianza": d.nivel_confianza.value,
                    "importe_proyectado": d.importe_proyectado,
                }
                for d in proy_base.detalle
            ],
        },
        "backtesting": backtest,
        "factores_externos": externos,
        "alertas": alertas,
        "recomendaciones": recomendaciones,
    }
