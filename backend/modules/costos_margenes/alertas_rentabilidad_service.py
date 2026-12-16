"""
Motor canónico de 8 Alertas de Rentabilidad y Macrolote K (Impacto Económico Real).

Reglas de arquitectura obligatorias:
- EDARSAHUB SQL como única fuente de verdad (NO-LIVE, CERO MongoDB).
- Reutiliza contratos canónicos existentes:
  * reglas_margen_service / configuracion_repository (margen objetivo efectivo, sin umbrales inventados)
  * redondeo.redondear_a_multiplo (precio sugerido en Decimal)
  * costeo_receta (frescura por proceso y anomalías de presentación/unidad)
  * dbo.Comercial_Inteligencia_VentasDetalleProducto (ventas netas `importe_neto` y volumen real en periodos comparables)
- Distingue explícitamente impacto histórico real vs estimación futura proyectada.
- NUNCA inventa umbrales ni utiliza ventas hipotéticas.
- Cero dependencias hacia modules.comercial (dominio propietario: costos_margenes).
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Sequence

from core.db import execute_sql_query_params
from core.server_registry import EDARSAHUB_CONFIG
from modules.costos_margenes.redondeo import redondear_a_multiplo

ALERTA_TYPES = (
    "MARGEN_NEGATIVO",
    "MARGEN_BAJO_OBJETIVO",
    "COSTO_MAYOR_PRECIO",
    "VARIACION_COSTO_ALTA",
    "RECETA_SIN_COSTO_O_CERO",
    "SIN_PRECIO_O_IMPUESTO",
    "DATOS_DESACTUALIZADOS",
    "PRESENTACION_O_UNIDAD_ANOMALA",
)


def _dec(val: Any, default: Optional[Decimal] = None) -> Optional[Decimal]:
    if val is None:
        return default
    if isinstance(val, Decimal):
        return val
    try:
        d = Decimal(str(val))
        return d if d.is_finite() else default
    except Exception:
        return default


def _q2(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def calcular_precio_sugerido_decimal(
    *,
    costo_receta: Decimal,
    margen_objetivo_pct: Decimal,
    tasa_impuesto_pct: Optional[Decimal],
    multiplo_redondeo: Optional[Decimal] = None,
    metodo_redondeo: Optional[str] = None,
) -> Optional[Decimal]:
    """Calcula precio público sugerido exacto en Decimal sobre precio neto + tasa de impuesto."""
    if costo_receta <= 0:
        return None
    if margen_objetivo_pct <= 0 or margen_objetivo_pct >= Decimal("100"):
        return None
    if tasa_impuesto_pct is None or tasa_impuesto_pct < 0:
        return None

    denom = Decimal("1") - (margen_objetivo_pct / Decimal("100"))
    if denom <= 0:
        return None
    precio_neto_sugerido = costo_receta / denom
    factor_iva = Decimal("1") + (tasa_impuesto_pct / Decimal("100"))
    precio_publico = precio_neto_sugerido * factor_iva
    if multiplo_redondeo is not None and metodo_redondeo:
        precio_publico = redondear_a_multiplo(precio_publico, multiplo_redondeo, metodo_redondeo)
    return _q2(precio_publico)


def evaluar_ocho_alertas_producto(
    producto: Dict[str, Any],
    *,
    margen_objetivo_pct: Optional[Decimal] = None,
    umbrales_severidad: Optional[Sequence[Dict[str, Any]]] = None,
    umbral_variacion_costo_pct: Optional[Decimal] = None,
    datos_desactualizados: bool = False,
    anomalias_presentacion: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """
    Evalúa las 8 alertas canónicas de rentabilidad para un producto sin inventar umbrales.
    Si no existe margen objetivo configurado ni umbral de variación de costo configurado,
    esas alertas específicas no inventan un porcentaje arbitrario.
    """
    alertas: List[Dict[str, Any]] = []
    precio_venta = _dec(producto.get("precio_venta"))
    precio_neto = _dec(producto.get("precio_sin_impuestos"))
    tasa_imp = _dec(producto.get("tasa_impuesto"))
    costo = _dec(producto.get("costo_receta"))
    tiene_receta = bool(producto.get("tiene_receta"))
    costo_anterior = _dec(producto.get("costo_anterior"))

    def _sev_por_brecha(brecha_pp: Decimal, negativa: bool = False, costo_mayor: bool = False) -> str:
        for u in (umbrales_severidad or []):
            if (negativa and u.get("incluir_utilidad_negativa")) or (costo_mayor and u.get("incluir_costo_mayor_precio")):
                return str(u.get("severidad") or "CRITICA")
        for u in (umbrales_severidad or []):
            desde = _dec(u.get("puntos_desde"), Decimal("0"))
            hasta = _dec(u.get("puntos_hasta"), Decimal("999"))
            if desde <= brecha_pp <= hasta:
                return str(u.get("severidad") or "MEDIA")
        return "CRITICA" if (negativa or costo_mayor) else "MEDIA"

    # 1. SIN_PRECIO_O_IMPUESTO
    if precio_neto is None or precio_neto <= 0 or tasa_imp is None or tasa_imp < 0:
        alertas.append({
            "tipo_alerta": "SIN_PRECIO_O_IMPUESTO",
            "severidad": "ALTA",
            "detalle": "Producto sin precio neto o tasa de impuesto canónica; margen neto no calculable.",
        })

    # 2. RECETA_SIN_COSTO_O_CERO
    if tiene_receta and (costo is None or costo <= 0):
        alertas.append({
            "tipo_alerta": "RECETA_SIN_COSTO_O_CERO",
            "severidad": "ALTA",
            "detalle": "Producto con receta activa pero costo de receta cero o faltante.",
        })

    # 3. COSTO_MAYOR_PRECIO
    if precio_venta is not None and precio_venta > 0 and costo is not None and costo >= precio_venta:
        alertas.append({
            "tipo_alerta": "COSTO_MAYOR_PRECIO",
            "severidad": _sev_por_brecha(Decimal("100"), negativa=True, costo_mayor=True),
            "detalle": f"Costo (${_q2(costo)}) mayor o igual al precio público (${_q2(precio_venta)}).",
        })

    # 4. MARGEN_NEGATIVO
    margen_real_pct: Optional[Decimal] = None
    if precio_neto is not None and precio_neto > 0 and costo is not None and costo > 0:
        margen_pesos = precio_neto - costo
        margen_real_pct = _q2((margen_pesos / precio_neto) * Decimal("100"))
        if margen_pesos < 0:
            alertas.append({
                "tipo_alerta": "MARGEN_NEGATIVO",
                "severidad": _sev_por_brecha(abs(margen_real_pct), negativa=True),
                "detalle": f"Margen neto negativo ({margen_real_pct}%).",
            })

    # 5. MARGEN_BAJO_OBJETIVO (solo cuando existe margen objetivo canónico configurado)
    if margen_real_pct is not None and margen_objetivo_pct is not None and margen_real_pct < margen_objetivo_pct:
        brecha = _q2(margen_objetivo_pct - margen_real_pct)
        alertas.append({
            "tipo_alerta": "MARGEN_BAJO_OBJETIVO",
            "severidad": _sev_por_brecha(brecha, negativa=(margen_real_pct < 0)),
            "brecha_margen_pp": float(brecha),
            "detalle": f"Margen real {margen_real_pct}% debajo del objetivo canónico {margen_objetivo_pct}% (brecha {brecha} pp).",
        })

    # 6. VARIACION_COSTO_ALTA (solo con costo anterior real y umbral configurado explícitamente)
    if (
        costo is not None
        and costo_anterior is not None
        and costo_anterior > 0
        and umbral_variacion_costo_pct is not None
        and umbral_variacion_costo_pct > 0
    ):
        var_pct = _q2(((costo - costo_anterior) / costo_anterior) * Decimal("100"))
        if var_pct >= umbral_variacion_costo_pct:
            alertas.append({
                "tipo_alerta": "VARIACION_COSTO_ALTA",
                "severidad": "ALTA",
                "variacion_costo_pct": float(var_pct),
                "detalle": f"Incremento real de costo de {var_pct}% vs costo anterior (${_q2(costo_anterior)} -> ${_q2(costo)}).",
            })

    # 7. DATOS_DESACTUALIZADOS
    if datos_desactualizados:
        alertas.append({
            "tipo_alerta": "DATOS_DESACTUALIZADOS",
            "severidad": "MEDIA",
            "detalle": "Sincronización de costos/recetas/productos vencida según umbrales de frescura.",
        })

    # 8. PRESENTACION_O_UNIDAD_ANOMALA
    if anomalias_presentacion:
        alertas.append({
            "tipo_alerta": "PRESENTACION_O_UNIDAD_ANOMALA",
            "severidad": "ALTA",
            "anomalias": list(anomalias_presentacion),
            "detalle": f"Anomalías de presentación/unidad detectadas: {', '.join(anomalias_presentacion)}.",
        })

    return alertas


def calcular_impacto_economico_macrolote_k(
    productos: Sequence[Dict[str, Any]],
    ventas_por_codigo: Dict[str, Dict[str, Any]],
    *,
    dias_periodo: int,
    horizonte_estimacion_dias: int = 30,
    umbrales_severidad: Optional[Sequence[Dict[str, Any]]] = None,
    umbral_variacion_costo_pct: Optional[Decimal] = None,
    datos_desactualizados: bool = False,
) -> Dict[str, Any]:
    """
    Macrolote K: Calcula impacto económico real (ventas netas y volumen vendido en periodo comparable),
    distingue impacto histórico real vs estimación futura proyectada y prioriza por pérdida estimada.
    NUNCA utiliza ventas hipotéticas ni inventa umbrales.
    """
    if dias_periodo <= 0:
        raise ValueError("dias_periodo debe ser mayor a cero")
    if horizonte_estimacion_dias <= 0:
        raise ValueError("horizonte_estimacion_dias debe ser mayor a cero")

    items: List[Dict[str, Any]] = []
    total_perdida_historica = Decimal("0.00")
    total_estimacion_futura = Decimal("0.00")
    conteo_por_alerta: Dict[str, int] = {t: 0 for t in ALERTA_TYPES}

    for p in productos:
        codigo = str(p.get("codigo") or p.get("codigo_producto") or "").strip()
        venta = ventas_por_codigo.get(codigo) or {}

        precio_neto = _dec(p.get("precio_sin_impuestos"))
        tasa_imp = _dec(p.get("tasa_impuesto"))
        costo = _dec(p.get("costo_receta"))
        costo_ant = _dec(p.get("costo_anterior"))
        margen_obj = _dec(p.get("margen_efectivo") if p.get("margen_efectivo") is not None else p.get("margen_objetivo"))
        multiplo = _dec(p.get("multiplo_redondeo"))
        metodo_red = p.get("metodo_redondeo")

        volumen_vendido = _dec(venta.get("volumen_vendido"), Decimal("0"))
        ventas_netas = _dec(venta.get("ventas_netas"), Decimal("0"))

        margen_real_pct = None
        brecha_pp = None
        if precio_neto is not None and precio_neto > 0 and costo is not None and costo > 0:
            margen_real_pct = _q2(((precio_neto - costo) / precio_neto) * Decimal("100"))
            if margen_obj is not None:
                brecha_pp = _q2(margen_obj - margen_real_pct)

        var_costo_pesos = None
        var_costo_pct = None
        if costo is not None and costo_ant is not None and costo_ant > 0:
            var_costo_pesos = _q2(costo - costo_ant)
            var_costo_pct = _q2(((costo - costo_ant) / costo_ant) * Decimal("100"))

        # Impacto económico histórico REAL (solo sobre ventas netas reales del periodo comparable)
        impacto_historico_real = Decimal("0.00")
        estimacion_futura = None
        if (
            brecha_pp is not None
            and brecha_pp > 0
            and ventas_netas > 0
            and volumen_vendido > 0
        ):
            # Pérdida de margen histórico realizado sobre ventas netas canónicas del periodo
            impacto_historico_real = _q2(ventas_netas * (brecha_pp / Decimal("100")))
            estimacion_futura = _q2(
                (impacto_historico_real / Decimal(str(dias_periodo))) * Decimal(str(horizonte_estimacion_dias))
            )

        precio_sugerido = None
        if costo is not None and margen_obj is not None:
            precio_sugerido = calcular_precio_sugerido_decimal(
                costo_receta=costo,
                margen_objetivo_pct=margen_obj,
                tasa_impuesto_pct=tasa_imp,
                multiplo_redondeo=multiplo,
                metodo_redondeo=metodo_red,
            )

        alertas = evaluar_ocho_alertas_producto(
            p,
            margen_objetivo_pct=margen_obj,
            umbrales_severidad=umbrales_severidad,
            umbral_variacion_costo_pct=umbral_variacion_costo_pct,
            datos_desactualizados=datos_desactualizados,
            anomalias_presentacion=p.get("anomalias_presentacion") or (),
        )
        for a in alertas:
            t = a["tipo_alerta"]
            if t in conteo_por_alerta:
                conteo_por_alerta[t] += 1

        total_perdida_historica += impacto_historico_real
        if estimacion_futura is not None:
            total_estimacion_futura += estimacion_futura

        items.append({
            "codigo": codigo,
            "nombre": p.get("nombre") or p.get("nombre_producto"),
            "familia": p.get("familia"),
            "margen_real_pct": float(margen_real_pct) if margen_real_pct is not None else None,
            "margen_objetivo_pct": float(margen_obj) if margen_obj is not None else None,
            "brecha_margen_pp": float(brecha_pp) if brecha_pp is not None else None,
            "variacion_costo_pesos": float(var_costo_pesos) if var_costo_pesos is not None else None,
            "variacion_costo_pct": float(var_costo_pct) if var_costo_pct is not None else None,
            "volumen_vendido": float(_q2(volumen_vendido)),
            "ventas_netas_periodo": float(_q2(ventas_netas)),
            "impacto_economico_historico": {
                "tipo": "HISTORICO_REAL",
                "monto": float(impacto_historico_real),
                "dias_medidos": dias_periodo,
                "fuente": "Comercial_Inteligencia_VentasDetalleProducto.importe_neto",
            },
            "estimacion_impacto_futuro": {
                "tipo": "ESTIMACION_PROYECTADA",
                "monto": float(estimacion_futura) if estimacion_futura is not None else None,
                "horizonte_dias": horizonte_estimacion_dias,
                "nota": (
                    "Proyección lineal sobre ventas netas reales del periodo comparable"
                    if estimacion_futura is not None
                    else "Sin ventas reales en el periodo comparable; no se proyectan ventas hipotéticas"
                ),
            },
            "precio_sugerido": float(precio_sugerido) if precio_sugerido is not None else None,
            "alertas": alertas,
            "total_alertas": len(alertas),
            "_sort_loss": impacto_historico_real,
        })

    # Priorización determinista por pérdida económica estimada/histórica descendente
    items.sort(key=lambda x: (x["_sort_loss"], x["total_alertas"], x["codigo"]), reverse=True)
    for idx, it in enumerate(items, 1):
        it.pop("_sort_loss", None)
        it["prioridad_rank"] = idx

    return {
        "dias_periodo_comparable": dias_periodo,
        "horizonte_estimacion_dias": horizonte_estimacion_dias,
        "total_productos_evaluados": len(items),
        "total_impacto_historico_real": float(_q2(total_perdida_historica)),
        "total_estimacion_futura_proyectada": float(_q2(total_estimacion_futura)),
        "conteo_por_alerta": conteo_por_alerta,
        "productos_priorizados": items,
        "usa_ventas_hipoteticas": False,
        "usa_umbrales_inventados": False,
        "source_type": "EDARSAHUB_SQL",
    }


def obtener_ventas_netas_periodo_comparable(
    *,
    unidad_codigo: str,
    fecha_inicio: date,
    fecha_fin: date,
) -> Dict[str, Dict[str, Any]]:
    """
    Consulta ventas netas (`importe_neto`) y volumen vendido real desde el contrato canónico
    `dbo.Comercial_Inteligencia_VentasDetalleProducto` con rango acotado e índices canónicos.
    Excluye registros cancelados, inactivos, no válidos para KPI y ajustes sintéticos (`__%`).
    """
    conn = (
        EDARSAHUB_CONFIG["host"],
        EDARSAHUB_CONFIG["port"],
        EDARSAHUB_CONFIG["database"],
        EDARSAHUB_CONFIG["username"],
        EDARSAHUB_CONFIG["password"],
    )
    query = """
    SELECT
        LTRIM(RTRIM(producto_codigo_fuente)) AS producto_codigo,
        SUM(ISNULL(cantidad, 0)) AS volumen_vendido,
        SUM(ISNULL(importe_neto, 0)) AS ventas_netas
    FROM dbo.Comercial_Inteligencia_VentasDetalleProducto
    WHERE es_kpi_valido = 1
      AND activo = 1
      AND ISNULL(cancelado_origen, 0) = 0
      AND unidad_negocio_id = %s
      AND fecha_operacion >= %s
      AND fecha_operacion <= %s
      AND producto_codigo_fuente IS NOT NULL
      AND producto_codigo_fuente NOT LIKE '\_\_%' ESCAPE '\'
      AND ISNULL(cantidad, 0) > 0
    GROUP BY LTRIM(RTRIM(producto_codigo_fuente))
    """
    rows = execute_sql_query_params(
        *conn,
        query,
        (str(unidad_codigo).strip(), fecha_inicio.isoformat(), fecha_fin.isoformat()),
    ) or []
    return {
        str(r["producto_codigo"]): {
            "volumen_vendido": _dec(r.get("volumen_vendido"), Decimal("0")),
            "ventas_netas": _dec(r.get("ventas_netas"), Decimal("0")),
        }
        for r in rows
        if r.get("producto_codigo")
    }
