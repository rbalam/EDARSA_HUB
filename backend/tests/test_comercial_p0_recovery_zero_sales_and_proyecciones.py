"""Regression tests for COMERCIAL P0 Recovery:
- Artificial zero visibility (snapshot_disponible / sin_snapshot_vigente / unidades_sin_snapshot)
- Proyeccion al corte recovery when onboarding unit (DOGHAUS_MERIDA) has no snapshot/history
- Fail-closed behavior preserved when operational units with history lack snapshots
- Suppression of artificial -100.0% comparativos when actual has zero rows/days
"""
from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal

from core.utils import operational_window as ventana
from modules.comercial_analytics import repository_operational as op_repo
from modules.comercial_v2 import periodos_routes as rutas
from modules.comercial_v2.periodos import ModoPeriodo


def test_build_current_operation_marks_missing_snapshots_without_artificial_zero_ambiguity():
    d = date(2026, 12, 22)

    def reader(op_date, units):
        if "130QRO" not in units:
            return []
        return [
            {
                "unidad_negocio_id": "130QRO",
                "unidad_negocio_nombre": "130 QUERETARO",
                "fecha_operacion": d.isoformat(),
                "sistema_origen": "MPRO",
                "ventas_abiertas": 1000.0,
                "propinas_abiertas": 100.0,
                "tickets_abiertos": 2,
                "pax_abiertos": 4,
                "ventas_cerradas_dia": 5000.0,
                "propinas_cerradas_dia": 500.0,
                "tickets_cerrados_dia": 10,
                "pax_cerrados_dia": 20,
            }
        ]

    res = op_repo.build_current_operation(
        allowed_unit_codes=["130QRO", "DOGHAUS_MERIDA"],
        date_resolver=lambda u: d,
        sales_reader=reader,
    )
    by_unit = {it["unidad_negocio_id"]: it for it in res["items"]}
    assert by_unit["130QRO"]["snapshot_disponible"] is True
    assert by_unit["130QRO"]["sin_snapshot_vigente"] is False
    assert by_unit["DOGHAUS_MERIDA"]["snapshot_disponible"] is False
    assert by_unit["DOGHAUS_MERIDA"]["sin_snapshot_vigente"] is True
    assert res["unidades_sin_snapshot"] == ["DOGHAUS_MERIDA"]


def test_contrato_recovers_proyeccion_al_corte_with_onboarding_doghaus_and_blocks_artificial_minus_100(monkeypatch):
    fecha = date(2026, 12, 22)
    cinco = ["130MID", "130QRO", "CIENFUEGOS", "ESTELAR", "ORIGEN"]
    seis = cinco + ["DOGHAUS_MERIDA"]

    monkeypatch.setattr(rutas.UnidadesService, "resolver_codigo", staticmethod(lambda v: v))

    def fake_consolidado(*, rangos, unidades):
        ag = {}
        um = {}
        for k in rangos:
            if k == "actual":
                ag[k] = {
                    "ventas": 100000.0, "pax": 200, "cheques": 60,
                    "pax_promedio": 500.0, "cheque_promedio": 1666.67,
                    "dias": 1, "unidades_con_datos": 5,
                }
                um[k] = list(cinco)
            else:
                ag[k] = {
                    "ventas": 500000.0, "pax": 500, "cheques": 150,
                    "pax_promedio": 1000.0, "cheque_promedio": 3333.33,
                    "dias": 1, "unidades_con_datos": 5,
                }
                um[k] = list(cinco)
        return ag, um

    monkeypatch.setattr(rutas, "_consultar_resumen_comparativo_consolidado", fake_consolidado)

    def fake_build_op(*, allowed_unit_codes):
        items = [
            {
                "unidad_negocio_id": u,
                "fecha_operacion": fecha.isoformat(),
                "current_display_policy": "CURRENT_OPERATION_DATE",
                "snapshot_disponible": True,
                "sin_snapshot_vigente": False,
                "operacion_estimada": {"ventas": 20000.0, "propinas": 2000.0, "cheques": 10, "pax": 30},
            }
            for u in cinco
            if u in allowed_unit_codes
        ]
        if "DOGHAUS_MERIDA" in allowed_unit_codes:
            items.append({
                "unidad_negocio_id": "DOGHAUS_MERIDA",
                "fecha_operacion": fecha.isoformat(),
                "snapshot_disponible": False,
                "sin_snapshot_vigente": True,
                "operacion_estimada": {"ventas": 0.0, "propinas": 0.0, "cheques": 0, "pax": 0},
            })
        return {
            "fecha_operacion": fecha.isoformat(),
            "unidades_sin_fecha_operativa": [],
            "unidades_sin_snapshot": ["DOGHAUS_MERIDA"] if "DOGHAUS_MERIDA" in allowed_unit_codes else [],
            "items": items,
            "totales": {
                "operacion_estimada": {"ventas": 100000.0, "propinas": 10000.0, "cheques": 50, "pax": 150},
            },
        }

    monkeypatch.setattr(op_repo, "build_current_operation", fake_build_op)
    monkeypatch.setattr(ventana, "get_mexico_now", lambda: datetime(2026, 12, 22, 16, 0))
    monkeypatch.setattr(
        ventana,
        "get_operational_datetime_range_for_fecha_operacion",
        lambda u, d: (None, None, {"turnos": [{"hora_inicio": time(12, 0), "hora_fin": time(22, 0), "cruza_medianoche": False}]}),
    )

    hist_rows = [
        {"unidad_negocio_id": u, "fecha_operacion": date(2026, 12, d_num), "ventas": Decimal("50000.00")}
        for u in cinco
        for d_num in (15, 8, 1)
    ]
    monkeypatch.setattr(rutas, "_execute_readonly_query", lambda q: [] if "WITH tickets" in q else hist_rows)

    contrato = rutas.construir_contrato_periodo_interno(
        modo=ModoPeriodo.VENTAS_DIA,
        fecha_inicio=fecha,
        fecha_fin=fecha,
        unidades=seis,
    )
    assert contrato["trazabilidad"]["fuente_actual"] == "Comercial_Ventas_Dia_Abiertas_v2"
    assert contrato["trazabilidad"]["unidades_sin_snapshot"] == ["DOGHAUS_MERIDA"]
    assert contrato["actual"]["unidades_con_datos"] == 5
    assert contrato["unidades_con_datos"]["unidades_actuales"] == sorted(cinco)
    assert contrato["proyeccion"]["proyeccion_al_corte"] == 100000.0
    assert contrato["proyeccion"]["proyeccion_total"] == 250000.0
    assert sorted(contrato["proyeccion"]["por_unidad"].keys()) == sorted(cinco)

    # If a unit WITH commercial history (130MID) has no snapshot -> STILL fails closed!
    def fake_build_op_stale(*, allowed_unit_codes):
        res = fake_build_op(allowed_unit_codes=allowed_unit_codes)
        for it in res["items"]:
            if it["unidad_negocio_id"] == "130MID":
                it.pop("current_display_policy", None)
                it["snapshot_disponible"] = False
                it["sin_snapshot_vigente"] = True
        res["unidades_sin_snapshot"] = ["130MID", "DOGHAUS_MERIDA"]
        return res

    monkeypatch.setattr(op_repo, "build_current_operation", fake_build_op_stale)
    contrato_stale = rutas.construir_contrato_periodo_interno(
        modo=ModoPeriodo.VENTAS_DIA,
        fecha_inicio=fecha,
        fecha_fin=fecha,
        unidades=seis,
    )
    assert contrato_stale["trazabilidad"]["fuente_actual"] == "vw_Comercial_KPIs_Diarios_v2_Runtime"
    assert "130MID" in contrato_stale["trazabilidad"]["unidades_sin_snapshot"]

    # When actual has NO data at all (dias=0, unidades_con_datos=0), comparativos MUST NOT emit artificial -100.0%
    def fake_consolidado_empty_actual(*, rangos, unidades):
        ag = {}
        um = {}
        for k in rangos:
            if k == "actual":
                ag[k] = {
                    "ventas": 0.0, "pax": 0, "cheques": 0,
                    "pax_promedio": None, "cheque_promedio": None,
                    "dias": 0, "unidades_con_datos": 0,
                }
                um[k] = []
            else:
                ag[k] = {
                    "ventas": 500000.0, "pax": 500, "cheques": 150,
                    "pax_promedio": 1000.0, "cheque_promedio": 3333.33,
                    "dias": 1, "unidades_con_datos": 5,
                }
                um[k] = list(cinco)
        return ag, um

    monkeypatch.setattr(rutas, "_consultar_resumen_comparativo_consolidado", fake_consolidado_empty_actual)
    contrato_empty = rutas.construir_contrato_periodo_interno(
        modo=ModoPeriodo.VENTAS_DIA,
        fecha_inicio=date(2026, 12, 23),
        fecha_fin=date(2026, 12, 23),
        unidades=seis,
    )
    assert contrato_empty["comparativos"]["inmediato"]["var_ventas"] is None
    assert contrato_empty["comparativos"]["anual"]["var_ventas"] is None
    assert contrato_empty["comparativos"]["inmediato"]["var_pax"] is None
    assert contrato_empty["comparativos"]["anual"]["var_cheques"] is None
