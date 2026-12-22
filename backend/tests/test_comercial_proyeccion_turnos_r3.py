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


def test_perfil_por_unidad_pausa_y_conciliacion():
    d = date(2026, 12, 21)
    muestras = [(dia, Decimal("100")) for dia in ("2026-12-07", "2026-12-14")]
    perfil = {(u, dia): [dict(minuto=780, neto=p), dict(minuto=1200, neto=100-p)]
              for u, p in (("A", 30), ("B", 70)) for dia, _ in muestras}
    def peso(u):
        return rutas._ponderar_corte(u, muestras, perfil, d, datetime(2026,12,21,17),
                                     [turno(12,16), turno(18,22)], .5)
    assert peso("A")[0] == Decimal("0.30")
    assert peso("B")[0] == Decimal("0.70")
    perfil[("B", muestras[0][0])].pop()
    assert peso("B") == (Decimal("0.5"), [])
    for bloques in perfil.values():
        bloques[0]["minuto"] = 1380
        if len(bloques) == 2:
            bloques[1]["minuto"] = 1500
    assert rutas._ponderar_corte("A", muestras, perfil, d, datetime(2026,12,22),
                                  [turno(20,4)], .5)[0] == Decimal("0.30")


def test_ponderacion_integrada_por_ticket(monkeypatch):
    d = date(2026, 12, 21)
    dias = [date(2026,12,n) for n in (14,7)]
    diario = [dict(unidad_negocio_id="A", fecha_operacion=dia, ventas=100) for dia in dias]
    bloques = [dict(unidad_negocio_id="A", fecha_operacion=dia, minuto=m, neto=v, minimo=v)
               for dia in dias for m,v in ((780,30),(1200,70))]
    monkeypatch.setattr(rutas, "_execute_readonly_query", lambda q: bloques if "WITH tickets" in q else diario)
    monkeypatch.setattr(ventana, "get_mexico_now", lambda: datetime(2026,12,21,17))
    monkeypatch.setattr(ventana, "get_operational_datetime_range_for_fecha_operacion",
                        lambda u,d: (None,None,dict(turnos=[turno(12,16),turno(18,22)])))
    r = rutas._proyeccion_por_turnos(d, {"A": {"ventas": 48}})
    assert r["proyeccion_al_corte"] == 30
    assert r["por_unidad"]["A"]["fechas_perfil"] == [dia.isoformat() for dia in dias]
    bloques.clear()
    assert rutas._proyeccion_por_turnos(d, {"A": {"ventas": 48}})["proyeccion_al_corte"] == 50

    # R8: tres jornadas recientes inválidas, dos anteriores conciliadas.
    dias = [date.fromordinal(d.toordinal()-7*n) for n in range(1,6)]
    diario[:] = [dict(unidad_negocio_id="A", fecha_operacion=dia, ventas=100) for dia in dias]
    bloques.extend(dict(unidad_negocio_id="A", fecha_operacion=dia, minuto=m, neto=v, minimo=v)
                   for dia in dias for m,v in ((780,30),(1200,70)))
    bloques[0]["neto"] = 29
    bloques[2]["minuto"] = 1020
    bloques[4]["minuto"] = None
    def consulta(q):
        if "WITH tickets" in q:
            assert all(dia.isoformat() in q for dia in dias)
            return bloques
        return diario
    monkeypatch.setattr(rutas, "_execute_readonly_query", consulta)
    def calcular():
        return rutas._proyeccion_por_turnos(d, {"A": {"ventas": 48}})["por_unidad"]["A"]
    resultado = calcular()
    assert resultado["fechas_perfil"] == [dia.isoformat() for dia in dias[3:]]
    assert resultado["proyeccion_al_corte"] == 30
    bloques[6]["minimo"] = -1
    assert calcular()["fechas_perfil"] == []
    for fila in bloques:
        fila.update(minuto=780, neto=50, minimo=50)
    assert calcular()["fechas_perfil"] == [dia.isoformat() for dia in dias[:3]]


def test_r9_previas_concilian_sin_desplazar_comida_a_cena():
    d = date(2026,12,21)
    serie = [(dia, Decimal("150")) for dia in ("2026-12-14", "2026-12-07")]
    perfil = {("A", dia): [dict(minuto=-120, neto=50), dict(minuto=780, neto=30),
                           dict(minuto=1200, neto=70)] for dia, _ in serie}
    def calcular():
        return rutas._ponderar_corte("A", serie, perfil, d, datetime(2026,12,21,17),
                                      [turno(12,16),turno(18,22)], .5)
    assert calcular() == (Decimal("0.3"), [dia for dia, _ in serie])
    previa = perfil[("A", serie[0][0])][0]
    previa["neto"] = 49
    assert calcular() == (Decimal("0.5"), [])
    previa.update(neto=50, minuto=None)
    assert calcular() == (Decimal("0.5"), [])
    assert rutas._ponderar_corte("A", serie, {("A", dia): [dict(minuto=-1, neto=150)]
        for dia, _ in serie}, d, datetime(2026,12,21,17), [turno(12,22)], .5)[1] == []


def test_r9_hora_comanda_sin_sustituir_por_cierre(monkeypatch):
    consultas = []
    monkeypatch.setattr(rutas, "_execute_readonly_query", lambda q: consultas.append(q) or [])
    rutas._perfil_intradia({"A": [("2026-12-14", Decimal("100"))]})
    sql = consultas[0]
    assert "MIN(ticket_fecha)<>MAX(ticket_fecha)" in sql
    assert "MIN(ticket_fecha_alta)=MAX(ticket_fecha_alta)" in sql
    assert "THEN MIN(ticket_fecha_alta)" in sql and "THEN MIN(ticket_fecha_cierre)" not in sql
