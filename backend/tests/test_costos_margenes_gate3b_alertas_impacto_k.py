"""
Pruebas herméticas de contrato — Gate 3B: 8 Alertas de Rentabilidad + Macrolote K (Impacto Económico Real).
"""
from decimal import Decimal
import pytest

from modules.costos_margenes.alertas_rentabilidad_service import (
    ALERTA_TYPES,
    calcular_impacto_economico_macrolote_k,
    calcular_precio_sugerido_decimal,
    evaluar_ocho_alertas_producto,
)


def test_evaluacion_cubre_las_8_alertas_canonicas_sin_inventar_umbrales():
    umbrales = [
        {"severidad": "INFORMATIVA", "puntos_desde": 0, "puntos_hasta": 1.99, "incluir_utilidad_negativa": False, "incluir_costo_mayor_precio": False},
        {"severidad": "MEDIA", "puntos_desde": 2, "puntos_hasta": 4.99, "incluir_utilidad_negativa": False, "incluir_costo_mayor_precio": False},
        {"severidad": "ALTA", "puntos_desde": 5, "puntos_hasta": 9.99, "incluir_utilidad_negativa": False, "incluir_costo_mayor_precio": False},
        {"severidad": "CRITICA", "puntos_desde": 10, "puntos_hasta": 999, "incluir_utilidad_negativa": True, "incluir_costo_mayor_precio": True},
    ]

    # Caso 1: margen negativo + costo >= precio + bajo objetivo + variacion costo + desactualizado + anomalia
    p_critico = {
        "precio_venta": 100,
        "precio_sin_impuestos": 86.21,
        "tasa_impuesto": 16,
        "costo_receta": 110,
        "costo_anterior": 80,
        "tiene_receta": True,
    }
    a1 = evaluar_ocho_alertas_producto(
        p_critico,
        margen_objetivo_pct=Decimal("65"),
        umbrales_severidad=umbrales,
        umbral_variacion_costo_pct=Decimal("10"),
        datos_desactualizados=True,
        anomalias_presentacion=["REVISAR_PRESENTACION_UNIDAD"],
    )
    tipos_1 = {a["tipo_alerta"] for a in a1}
    assert {"COSTO_MAYOR_PRECIO", "MARGEN_NEGATIVO", "MARGEN_BAJO_OBJETIVO", "VARIACION_COSTO_ALTA", "DATOS_DESACTUALIZADOS", "PRESENTACION_O_UNIDAD_ANOMALA"}.issubset(tipos_1)

    # Caso 2: sin precio/impuesto + receta sin costo
    p_incompleto = {"precio_venta": 0, "precio_sin_impuestos": None, "tasa_impuesto": None, "costo_receta": 0, "tiene_receta": True}
    a2 = evaluar_ocho_alertas_producto(p_incompleto)
    tipos_2 = {a["tipo_alerta"] for a in a2}
    assert {"SIN_PRECIO_O_IMPUESTO", "RECETA_SIN_COSTO_O_CERO"}.issubset(tipos_2)
    assert set(ALERTA_TYPES) == tipos_1 | tipos_2

    # Sin margen_objetivo ni umbral_variacion_costo -> NO inventa umbrales
    p_ok = {"precio_venta": 200, "precio_sin_impuestos": 172.41, "tasa_impuesto": 16, "costo_receta": 100, "costo_anterior": 80, "tiene_receta": True}
    assert evaluar_ocho_alertas_producto(p_ok) == []


def test_macrolote_k_distingue_historico_vs_futuro_prioriza_por_perdida_y_calcula_precio_sugerido():
    productos = [
        {
            "codigo": "A030002",
            "nombre": "AGUACHILE CIENFUEGOS",
            "familia": "ENTRADAS",
            "precio_venta": 290,
            "precio_sin_impuestos": 250,
            "tasa_impuesto": 16,
            "costo_receta": 125,  # margen real = 50% vs objetivo 65% -> brecha 15 pp
            "costo_anterior": 100,
            "tiene_receta": True,
            "margen_efectivo": 65,
            "multiplo_redondeo": Decimal("1"),
            "metodo_redondeo": "MAS_CERCANO",
        },
        {
            "codigo": "B000001",
            "nombre": "SIN VENTAS",
            "familia": "ENTRADAS",
            "precio_venta": 116,
            "precio_sin_impuestos": 100,
            "tasa_impuesto": 16,
            "costo_receta": 50,
            "tiene_receta": True,
            "margen_efectivo": 70,
        },
    ]
    ventas = {
        "A030002": {"volumen_vendido": Decimal("100"), "ventas_netas": Decimal("25000.00")},
    }
    res = calcular_impacto_economico_macrolote_k(
        productos,
        ventas,
        dias_periodo=15,
        horizonte_estimacion_dias=30,
    )
    assert res["usa_ventas_hipoteticas"] is False
    assert res["usa_umbrales_inventados"] is False

    top = res["productos_priorizados"][0]
    assert top["codigo"] == "A030002"
    assert top["prioridad_rank"] == 1
    assert top["margen_real_pct"] == 50.0
    assert top["brecha_margen_pp"] == 15.0
    assert top["variacion_costo_pct"] == 25.0
    assert top["impacto_economico_historico"]["tipo"] == "HISTORICO_REAL"
    assert top["impacto_economico_historico"]["monto"] == 3750.0  # 15% de 25,000 netas
    assert top["estimacion_impacto_futuro"]["tipo"] == "ESTIMACION_PROYECTADA"
    assert top["estimacion_impacto_futuro"]["monto"] == 7500.0  # 30d extrapolado de 15d reales
    assert top["precio_sugerido"] == 414.0  # 125 / 0.35 * 1.16 = 414.28 -> MAS_CERCANO a 1 = 414

    sin_ventas = res["productos_priorizados"][1]
    assert sin_ventas["codigo"] == "B000001"
    assert sin_ventas["impacto_economico_historico"]["monto"] == 0.0
    assert sin_ventas["estimacion_impacto_futuro"]["monto"] is None  # NUNCA ventas hipotéticas
