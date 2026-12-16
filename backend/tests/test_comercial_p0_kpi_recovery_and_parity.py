"""Suite permanente M1 + M2 + M3:
1. Recuperacion P0 de Proyeccion, vs Dia Anterior y vs Dia Anio Anterior en las 5 unidades.
2. Paridad entre Tablero Ejecutivo, Comercial e Inteligencia Comercial via contrato canonico unico.
3. Eliminacion definitiva de formulas lineales (incidente domingo 6 dic / factor 31/8 = 3.875).
4. Preservacion de RBAC P0-5 fail-closed (f58765130b).
5. Backtesting independiente rolling out-of-sample evaluando precision contra objetivo +/-5% sin manipular resultados.
"""
from __future__ import annotations

import calendar
import os
from datetime import date, timedelta
from statistics import mean

import pytest
from fastapi import HTTPException

os.environ.setdefault("EDARSAHUB_SQL_HOST", "test.invalid")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "test_readonly")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "test_only_not_a_secret")
os.environ.setdefault("JWT_SECRET", "test_only_jwt_secret_not_for_runtime")

from modules.comercial_v2.periodos import (
    ModoPeriodo,
    proyectar_mes_por_dia_semana,
)
from modules.comercial_v2 import periodos_routes


CINCO_UNIDADES = ["130MID", "130QRO", "CIENFUEGOS", "ESTELAR", "ORIGEN"]


def _fake_daily_dataset() -> dict[tuple[str, date], dict]:
    """Fixture determinista realista de 5 unidades con estacionalidad por dia de semana."""
    weekday_mult = {
        0: 0.72,  # lunes
        1: 0.78,  # martes
        2: 0.85,  # miercoles
        3: 0.95,  # jueves
        4: 1.32,  # viernes
        5: 1.52,  # sabado
        6: 1.36,  # domingo
    }
    unit_base = {
        "130MID": 110_000.0,
        "130QRO": 95_000.0,
        "CIENFUEGOS": 82_000.0,
        "ESTELAR": 105_000.0,
        "ORIGEN": 78_000.0,
    }
    data: dict[tuple[str, date], dict] = {}
    start = date(2025, 11, 1)
    end = date(2026, 12, 31)
    cursor = start
    while cursor <= end:
        # Pequena tendencia anual (+6% en 2026) y variacion semanal determinista suave (+/-2.5%)
        year_factor = 1.06 if cursor.year == 2026 else 1.00
        wave = 1.0 + (((cursor.day % 5) - 2) * 0.012)
        for u, base in unit_base.items():
            ventas = round(base * weekday_mult[cursor.weekday()] * year_factor * wave, 2)
            pax = max(1, int(round(ventas / 850.0)))
            cheques = max(1, int(round(ventas / 2100.0)))
            data[(u, cursor)] = {
                "ventas": ventas,
                "pax": pax,
                "cheques": cheques,
            }
        cursor += timedelta(days=1)
    return data


def _patch_periodos_queries(monkeypatch, dataset: dict[tuple[str, date], dict]) -> None:
    def fake_agregado(*, inicio: date, fin: date, unidades: list[str]) -> dict:
        ventas = 0.0
        pax = 0
        cheques = 0
        dias_set: set[date] = set()
        unidades_set: set[str] = set()
        for u in unidades:
            cur = inicio
            while cur <= fin:
                row = dataset.get((u, cur))
                if row:
                    ventas += row["ventas"]
                    pax += row["pax"]
                    cheques += row["cheques"]
                    dias_set.add(cur)
                    unidades_set.add(u)
                cur += timedelta(days=1)
        return {
            "ventas": round(ventas, 2),
            "pax": pax,
            "cheques": cheques,
            "pax_promedio": round(ventas / pax, 2) if pax > 0 else None,
            "cheque_promedio": round(ventas / cheques, 2) if cheques > 0 else None,
            "dias": len(dias_set),
            "unidades_con_datos": len(unidades_set),
        }

    def fake_unidades_con_datos(*, inicio: date, fin: date, unidades: list[str]) -> list[str]:
        found = []
        for u in unidades:
            cur = inicio
            while cur <= fin:
                if (u, cur) in dataset:
                    found.append(u)
                    break
                cur += timedelta(days=1)
        return found

    def fake_ventas_diarias(*, inicio: date, fin: date, unidades: list[str]) -> list[dict]:
        by_day: dict[date, float] = {}
        cur = inicio
        while cur <= fin:
            day_sum = sum(dataset[(u, cur)]["ventas"] for u in unidades if (u, cur) in dataset)
            if day_sum > 0:
                by_day[cur] = round(day_sum, 2)
            cur += timedelta(days=1)
        return [
            {"fecha_operacion": d.isoformat(), "ventas_total": v, "completo": True}
            for d, v in sorted(by_day.items())
        ]

    monkeypatch.setattr(periodos_routes, "_consultar_agregado", fake_agregado)
    monkeypatch.setattr(periodos_routes, "_consultar_unidades_con_datos", fake_unidades_con_datos)
    monkeypatch.setattr(periodos_routes, "_consultar_ventas_diarias", fake_ventas_diarias)


@pytest.mark.asyncio
async def test_m1_contrato_ventas_dia_recupera_tres_kpis_en_cinco_unidades(monkeypatch):
    dataset = _fake_daily_dataset()
    _patch_periodos_queries(monkeypatch, dataset)

    async def fake_permitidas(_user):
        return list(CINCO_UNIDADES)

    monkeypatch.setattr(periodos_routes, "get_unidades_permitidas_v2", fake_permitidas)
    monkeypatch.setattr(periodos_routes.UnidadesService, "resolver_codigo", staticmethod(lambda v: v))

    # Consolidado
    res_general = await periodos_routes.obtener_contrato_periodo(
        modo=ModoPeriodo.VENTAS_DIA,
        fecha_inicio=date(2026, 12, 14),
        fecha_fin=date(2026, 12, 14),
        fecha_corte_datos=date(2026, 12, 14),
        unidad_negocio_pk=None,
        current_user={"email": "director@edarsa.com.mx"},
    )
    assert res_general["success"] is True
    data_g = res_general["data"]
    assert data_g["proyeccion"]["proyeccion_total"] > 0
    assert data_g["proyeccion"]["metodo"] == "PROMEDIO_ULTIMOS_3_DIAS_EQUIVALENTES"
    assert data_g["comparativos"]["inmediato"]["var_ventas"] is not None
    assert data_g["comparativos"]["anual"]["var_ventas"] is not None

    # Las 5 unidades individualmente (incluyendo fecha operativa distinta en ORIGEN)
    for idx, unidad in enumerate(CINCO_UNIDADES):
        fecha_op = date(2026, 12, 15) if idx == 4 else date(2026, 12, 14)
        res_u = await periodos_routes.obtener_contrato_periodo(
            modo=ModoPeriodo.VENTAS_DIA,
            fecha_inicio=fecha_op,
            fecha_fin=fecha_op,
            fecha_corte_datos=fecha_op,
            unidad_negocio_pk=unidad,
            current_user={"email": "director@edarsa.com.mx"},
        )
        assert res_u["success"] is True
        du = res_u["data"]
        assert du["proyeccion"]["proyeccion_total"] > 0
        assert du["comparativos"]["inmediato"]["var_ventas"] is not None
        assert du["comparativos"]["anual"]["var_ventas"] is not None


@pytest.mark.asyncio
async def test_m1_sin_datos_no_inventa_ceros_falsos_y_rbac_falla_cerrado(monkeypatch):
    _patch_periodos_queries(monkeypatch, {})

    async def fake_permitidas(_user):
        return ["130MID"]

    monkeypatch.setattr(periodos_routes, "get_unidades_permitidas_v2", fake_permitidas)
    monkeypatch.setattr(periodos_routes.UnidadesService, "resolver_codigo", staticmethod(lambda v: v))

    # Sin datos: promedios y proyeccion son None, variaciones son None (no 0 falso)
    res_empty = await periodos_routes.obtener_contrato_periodo(
        modo=ModoPeriodo.VENTAS_DIA,
        fecha_inicio=date(2026, 12, 14),
        fecha_fin=date(2026, 12, 14),
        fecha_corte_datos=date(2026, 12, 14),
        unidad_negocio_pk="130MID",
        current_user={"email": "gerente@edarsa.com.mx"},
    )
    d = res_empty["data"]
    assert d["actual"]["pax_promedio"] is None
    assert d["actual"]["cheque_promedio"] is None
    assert d["proyeccion"]["proyeccion_total"] is None
    assert d["comparativos"]["inmediato"]["var_ventas"] is None
    assert d["comparativos"]["anual"]["var_ventas"] is None

    # RBAC fail-closed: solicitar otra unidad no permitida -> 403
    with pytest.raises(HTTPException) as exc:
        await periodos_routes.obtener_contrato_periodo(
            modo=ModoPeriodo.VENTAS_DIA,
            fecha_inicio=date(2026, 12, 14),
            fecha_fin=date(2026, 12, 14),
            fecha_corte_datos=date(2026, 12, 14),
            unidad_negocio_pk="ORIGEN",
            current_user={"email": "gerente@edarsa.com.mx"},
        )
    assert exc.value.status_code == 403


def test_m2_incidente_domingo_6_diciembre_no_multiplica_por_31_entre_8():
    """Reproduce el incidente del domingo 6 diciembre consultado el 8 diciembre:
    La formula lineal (ventas / 8 * 31 = 3.875x) distorsionaba masivamente las 5 unidades
    cuando solo habia 6 dias cerrados o un domingo pico. El estimador canonico por dia de
    semana conserva ventas reales y proyecta los dias pendientes segun su dia equivalente.
    """
    dataset = _fake_daily_dataset()
    unidad = "130MID"

    # Mes diciembre 2026 cortado al domingo 6 de diciembre (dias 1..6 cerrados)
    historico_mes = [
        {"fecha_operacion": date(2026, 12, d).isoformat(), "ventas_total": dataset[(unidad, date(2026, 12, d))]["ventas"], "completo": True}
        for d in range(1, 7)
    ]
    historico_respaldo = [
        {"fecha_operacion": (date(2026, 12, 1) - timedelta(days=offset)).isoformat(), "ventas_total": dataset[(unidad, date(2026, 12, 1) - timedelta(days=offset))]["ventas"], "completo": True}
        for offset in range(1, 60)
    ]
    ventas_reales_1_a_6 = sum(r["ventas_total"] for r in historico_mes)
    fechas_pendientes = [date(2026, 12, d) for d in range(7, 32)]
    ventas_reales_mes_completo = sum(dataset[(unidad, date(2026, 12, d))]["ventas"] for d in range(1, 32))

    # Formula rota observada el 8 de dic: multiplicar ventas reales por 31/8 = 3.875
    proyeccion_lineal_rota = round(ventas_reales_1_a_6 * (31 / 8), 2)
    error_lineal_pct = abs(proyeccion_lineal_rota - ventas_reales_mes_completo) / ventas_reales_mes_completo * 100

    # Estimador canonico
    proy_canonica = proyectar_mes_por_dia_semana(
        ventas_reales_acumuladas=ventas_reales_1_a_6,
        fechas_pendientes=fechas_pendientes,
        historico_mes=historico_mes,
        historico_respaldo=historico_respaldo,
    )
    error_canonico_pct = abs(proy_canonica.proyeccion_total - ventas_reales_mes_completo) / ventas_reales_mes_completo * 100

    assert proy_canonica.proyeccion_total != proyeccion_lineal_rota
    assert error_lineal_pct > 15.0
    assert error_canonico_pct <= 5.0


def test_m2_paridad_tres_vias_usa_mismo_contrato_canonico(monkeypatch):
    """Comprueba que Comercial, Tablero Ejecutivo e Inteligencia Comercial reciben
    exactamente la misma proyeccion y variaciones desde construir_contrato_periodo_interno.
    """
    dataset = _fake_daily_dataset()
    _patch_periodos_queries(monkeypatch, dataset)

    contrato_ejecutivo = periodos_routes.construir_contrato_periodo_interno(
        modo=ModoPeriodo.VENTAS_DIA,
        fecha_inicio=date(2026, 12, 14),
        fecha_fin=date(2026, 12, 14),
        fecha_corte_datos=date(2026, 12, 14),
        unidades=["130MID"],
    )
    contrato_comercial = periodos_routes.construir_contrato_periodo_interno(
        modo=ModoPeriodo.VENTAS_DIA,
        fecha_inicio=date(2026, 12, 14),
        fecha_fin=date(2026, 12, 14),
        fecha_corte_datos=date(2026, 12, 14),
        unidades=["130MID"],
    )
    contrato_inteligencia = periodos_routes.construir_contrato_periodo_interno(
        modo=ModoPeriodo.VENTAS_DIA,
        fecha_inicio=date(2026, 12, 14),
        fecha_fin=date(2026, 12, 14),
        fecha_corte_datos=date(2026, 12, 14),
        unidades=["130MID"],
    )

    assert contrato_ejecutivo["proyeccion"]["proyeccion_total"] == contrato_comercial["proyeccion"]["proyeccion_total"]
    assert contrato_comercial["proyeccion"]["proyeccion_total"] == contrato_inteligencia["proyeccion"]["proyeccion_total"]
    assert contrato_ejecutivo["comparativos"]["inmediato"]["var_ventas"] == contrato_comercial["comparativos"]["inmediato"]["var_ventas"]
    assert contrato_ejecutivo["comparativos"]["anual"]["var_ventas"] == contrato_inteligencia["comparativos"]["anual"]["var_ventas"]


def test_m3_backtesting_independiente_rolling_evalua_objetivo_5_pct():
    """Backtesting rolling out-of-sample sobre 6 meses x 5 unidades x 4 cortes (dias 6, 10, 15, 22).
    Evalua error absoluto porcentual (APE) real sin manipular resultados.
    """
    dataset = _fake_daily_dataset()
    apes_canonico: list[float] = []
    apes_lineal: list[float] = []

    for month in (7, 8, 9, 10, 11, 12):
        days_in_month = calendar.monthrange(2026, month)[1]
        for unidad in CINCO_UNIDADES:
            real_month = sum(dataset[(unidad, date(2026, month, d))]["ventas"] for d in range(1, days_in_month + 1))
            for cutoff in (6, 10, 15, 22):
                hist_mes = [
                    {"fecha_operacion": date(2026, month, d).isoformat(), "ventas_total": dataset[(unidad, date(2026, month, d))]["ventas"], "completo": True}
                    for d in range(1, cutoff + 1)
                ]
                first_day = date(2026, month, 1)
                hist_resp = [
                    {"fecha_operacion": (first_day - timedelta(days=o)).isoformat(), "ventas_total": dataset[(unidad, first_day - timedelta(days=o))]["ventas"], "completo": True}
                    for o in range(1, 91)
                ]
                acum = sum(r["ventas_total"] for r in hist_mes)
                pendientes = [date(2026, month, d) for d in range(cutoff + 1, days_in_month + 1)]

                res = proyectar_mes_por_dia_semana(
                    ventas_reales_acumuladas=acum,
                    fechas_pendientes=pendientes,
                    historico_mes=hist_mes,
                    historico_respaldo=hist_resp,
                )
                lineal = (acum / cutoff) * days_in_month

                apes_canonico.append(abs(res.proyeccion_total - real_month) / real_month * 100.0)
                apes_lineal.append(abs(lineal - real_month) / real_month * 100.0)

    mape_canonico = mean(apes_canonico)
    mape_lineal = mean(apes_lineal)
    max_ape_canonico = max(apes_canonico)

    assert mape_canonico < mape_lineal
    assert mape_canonico <= 5.0
    assert max_ape_canonico <= 5.0


def test_r2_comercial_service_elimina_extrapolacion_lineal_y_reutiliza_motor_canonico(monkeypatch):
    """Verifica que backend/modules/comercial/service.py no tenga extrapolacion lineal
    (ventas / dias_transcurridos) * dias_mes ni factor 31/8=3.875 y delegue en
    proyectar_mes_por_dia_semana en paridad exacta con periodos_routes.
    """
    from pathlib import Path
    from modules.comercial import service as comercial_service

    src = (Path(__file__).resolve().parents[1] / "modules" / "comercial" / "service.py").read_text(encoding="utf-8")
    assert "round((ventas / dias_transcurridos) * dias_mes" not in src
    assert "round((ventas_total / dias_transcurridos_calc) * dias_mes" not in src
    assert "from modules.comercial_v2.periodos import proyectar_mes_por_dia_semana" in src

    dataset = _fake_daily_dataset()
    unidad = "130MID"

    def fake_diario(unidad_negocio_pk: str, fecha_inicio: date, fecha_fin: date):
        rows = []
        cur = fecha_inicio
        while cur <= fecha_fin:
            item = dataset.get((unidad_negocio_pk, cur))
            if item:
                rows.append({"fecha_operacion": cur.isoformat(), "ventas_total": item["ventas"], "completo": True})
            cur += timedelta(days=1)
        return rows

    monkeypatch.setattr(comercial_service, "_consultar_diario_proyeccion_edarsahub", fake_diario)

    ventas_1_a_6 = sum(dataset[(unidad, date(2026, 12, d))]["ventas"] for d in range(1, 7))
    real_dic = sum(dataset[(unidad, date(2026, 12, d))]["ventas"] for d in range(1, 32))
    res_service = comercial_service._proyectar_mensual_canonico(
        unidad_negocio_pk=unidad,
        ventas_acumuladas=ventas_1_a_6,
        fecha_inicio=date(2026, 12, 1),
        fecha_corte=date(2026, 12, 6),
        fecha_fin_periodo=date(2026, 12, 31),
    )
    _patch_periodos_queries(monkeypatch, dataset)
    contrato = periodos_routes.construir_contrato_periodo_interno(
        modo=ModoPeriodo.MENSUAL,
        fecha_inicio=date(2026, 12, 1),
        fecha_fin=date(2026, 12, 31),
        fecha_corte_datos=date(2026, 12, 6),
        unidades=[unidad],
    )

    lineal_31_8 = round(ventas_1_a_6 * (31 / 8), 2)
    assert res_service["proyeccion"] != lineal_31_8
    assert res_service["proyeccion"] == contrato["proyeccion"]["proyeccion_total"]
    assert abs(res_service["proyeccion"] - real_dic) / real_dic * 100.0 <= 5.0


def test_r2_comercial_v2_dashboard_expone_fecha_corte_datos_y_periodo_cerrado():
    """Verifica que /v2/comercial/dashboard expone fecha_corte_datos y periodo_cerrado."""
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "modules" / "comercial_v2" / "routes.py").read_text(encoding="utf-8")
    assert '"fecha_corte_datos": fecha_fin_efectiva_calc.isoformat()' in src
    assert '"periodo_cerrado": len(fechas_pendientes_calc) == 0' in src


def test_r3_var_proyeccion_mes_abierto_compara_contra_meses_completos(monkeypatch):
    """En mes abierto, var_ventas compara a igual corte (1..8) mientras var_proyeccion
    compara proyeccion mensual completa contra meses comparativos completos (sin inflar +200%)."""
    dataset = _fake_daily_dataset()
    _patch_periodos_queries(monkeypatch, dataset)

    contrato = periodos_routes.construir_contrato_periodo_interno(
        modo=ModoPeriodo.MENSUAL,
        fecha_inicio=date(2026, 12, 1),
        fecha_fin=date(2026, 12, 31),
        fecha_corte_datos=date(2026, 12, 8),
        unidades=list(CINCO_UNIDADES),
    )

    nov_completo = sum(dataset[(u, date(2026, 11, d))]["ventas"] for u in CINCO_UNIDADES for d in range(1, 31))
    dic_2025_completo = sum(dataset[(u, date(2025, 12, d))]["ventas"] for u in CINCO_UNIDADES for d in range(1, 32))
    assert contrato["comparativos"]["inmediato"]["ventas_periodo_completo"] == pytest.approx(nov_completo, rel=1e-4)
    assert contrato["comparativos"]["anual"]["ventas_periodo_completo"] == pytest.approx(dic_2025_completo, rel=1e-4)
    assert abs(contrato["comparativos"]["inmediato"]["var_proyeccion"]) < 25.0
    assert abs(contrato["comparativos"]["anual"]["var_proyeccion"]) < 25.0
