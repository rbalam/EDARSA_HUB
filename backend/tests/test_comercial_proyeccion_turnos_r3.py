from datetime import date, datetime, time
from decimal import Decimal
from core.utils import operational_window as ventana
from modules.comercial_v2 import periodos_routes as rutas


def turno(a, b):
    return dict(hora_inicio=time(a), hora_fin=time(b), cruza_medianoche=b<a)


def test_turno_nocturno_y_pausas():
    d = date(2026,12,21)
    assert rutas._fraccion_pendiente(d, [turno(20,4)], datetime(2026,12,22)) == .5
    assert rutas._fraccion_pendiente(d, [turno(10,14), turno(16,20)], datetime(2026,12,21,15)) == .5
    assert rutas._fraccion_pendiente(d, [turno(10,16), turno(14,20)], datetime(2026,12,21,15)) == .5
    assert rutas._fraccion_pendiente(d, [], datetime(2026,12,21,15)) is None


def test_consolidado_y_unidad_sobre_promedio(monkeypatch):
    d = date(2026,12,21)
    ventas = {u: dict(ventas=v) for u,v in zip("ABCDE", [76260,56296,43850,32720,11850])}
    filas = [dict(unidad_negocio_id=u, fecha_operacion=date(2026,12,dia), ventas=69460.01)
             for u in ventas for dia in (14,7)]
    monkeypatch.setattr(rutas, "_execute_readonly_query", lambda q: filas)
    monkeypatch.setattr(ventana, "get_mexico_now", lambda: datetime(2026,12,21,15))
    monkeypatch.setattr(ventana, "get_operational_datetime_range_for_fecha_operacion",
                        lambda u,d: (None,None,dict(turnos=[turno(10,20)])))
    r = rutas._proyeccion_por_turnos(d, ventas)
    assert r["proyeccion_al_corte"] == 173650.05
    assert all(u["proyeccion_al_corte"] == 34730.01 for u in r["por_unidad"].values())
    monkeypatch.setattr(ventana, "get_mexico_now", lambda: datetime(2026,12,21,14))
    assert rutas._proyeccion_por_turnos(d, ventas)["por_unidad"]["A"]["proyeccion_al_corte"] == 27784.0
    originales = filas[:]
    filas[:] = [f for f in filas if f["unidad_negocio_id"] != "A"]
    assert rutas._proyeccion_por_turnos(d, ventas)["proyeccion_al_corte"] is None
    filas[:] = originales
    monkeypatch.setattr(ventana, "get_mexico_now", lambda: datetime(2026,12,21,15))
    assert r["por_unidad"]["A"]["proyeccion_total"] == 110990.01
    assert sum(Decimal(str(x["proyeccion_total"])) for x in r["por_unidad"].values()) == Decimal(str(r["proyeccion_total"]))
    assert r["proyeccion_total"] == 394626.05
    del filas[-2:]
    assert rutas._proyeccion_por_turnos(d, ventas)["proyeccion_total"] is None
