from datetime import date
import pytest
from fastapi import HTTPException
from modules.inteligencia_comercial import routes as portal
from modules.comercial_v2 import periodos_routes as periodo
from modules.comercial_analytics import repository_operational as repo


def test_alcance_vacio():
    with pytest.raises(HTTPException) as exc:
        portal._aplicar_operacion_portal(
            {"filtros": {"fecha_inicio": "2026-12-21", "fecha_fin": "2026-12-21"}}, [], False)
    assert exc.value.status_code == 403


@pytest.mark.parametrize("caso", ["unidad", "grupo", "incompleto", "historico"])
def test_operacion_portal(monkeypatch, caso):
    fecha = date(2026, 12, 21)
    monkeypatch.setattr(repo, "resolve_current_operational_date", lambda u: fecha)
    monkeypatch.setattr(portal.UnidadesService, "resolver_codigo", staticmethod(str))
    monkeypatch.setattr(portal.UnidadesService, "get_nombre", staticmethod(str))
    codigos = ["A"] if caso == "unidad" else list("ABCDE")

    def corte(d, unidades, operaciones):
        assert unidades == codigos and d == fecha
        if caso == "incompleto":
            return None
        for u in unidades:
            operaciones[u] = dict(ventas=120, pax=3, cheques=2, propinas=9)
        return dict(ventas=120*len(unidades), pax=3*len(unidades), cheques=2*len(unidades))

    monkeypatch.setattr(periodo, "_actual_operativo", corte)
    monkeypatch.setattr(periodo, "_proyeccion_por_turnos",
                        lambda d, ops: {"proyeccion_total": 150*len(ops)})
    cerrado = dict(ventas_totales=80, pax_total=2, cheques_total=1, propinas_total=5)
    base = {"kpis": cerrado, "filtros": {"fecha_inicio": "2026-12-01",
            "fecha_fin": "2026-12-20" if caso == "historico" else fecha.isoformat()},
            "ventas_dia_actual": {"kpis": {"ventas_totales": 10}}}
    r = portal._aplicar_operacion_portal(base, codigos, caso == "unidad")
    dia = r["ventas_dia_actual"]
    if caso == "historico":
        assert dia["kpis"]["ventas_totales"] == 10
    elif caso == "incompleto":
        assert dia["estado"] == "EN_CONCILIACION" and dia["kpis"] is None
    else:
        n = len(codigos)
        assert dia["kpis"]["ventas_totales"] == 120*n
        assert dia["kpis"]["propinas_total"] == 9*n
        assert dia["proyeccion"]["proyeccion_total"] == 150*n
        assert len(dia["ventas_por_unidad"]) == (0 if n == 1 else n)
        assert r["total_incluyendo_dia_actual"]["kpis"]["ventas_totales"] == 80+120*n
        assert r["kpis"]["ventas_totales"] == 80
