from datetime import date
import pytest
from modules.comercial_v2 import periodos_routes as routes
from modules.comercial_analytics import repository_operational as repo


@pytest.mark.parametrize("caso", ["ok", "fecha", "scope", "arrastre", "incompleto", "stale"])
def test_corte(monkeypatch, caso):
    fecha = date(2026, 12, 21)
    unidades = list("ABCDE")
    monkeypatch.setattr(routes.UnidadesService, "resolver_codigo", staticmethod(str))
    filas = [dict(unidad_negocio_id=u, current_display_policy="CURRENT_OPERATION_DATE")
             for u in unidades]
    if caso == "scope":
        filas[0]["unidad_negocio_id"] = "X"
    if caso == "arrastre":
        filas[0]["arrastre_pendiente"] = {"ventas": 100}
    if caso == "incompleto":
        filas.pop()
    if caso == "stale":
        filas[0]["stale"] = True

    def leer(*, allowed_unit_codes):
        assert allowed_unit_codes == unidades
        return dict(items=filas, unidades_sin_fecha_operativa=[],
                    fecha_operacion=None if caso == "fecha" else fecha.isoformat(),
                    totales={"operacion_estimada": dict(ventas=126689.80, pax=164, cheques=48)})

    monkeypatch.setattr(repo, "build_current_operation", leer)
    actual = routes._actual_operativo(fecha, unidades)
    if caso != "ok":
        assert actual is None
        return
    assert round(actual["ventas"] - 82412.80, 2) == 39512 + 4765
    assert actual["pax"] == 164 and actual["cheques"] == 48
    assert actual["unidades_con_datos"] == 5
