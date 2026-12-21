from datetime import date
from decimal import Decimal
import pytest
from modules.comercial_v2 import repository_readonly as repo
from modules.comercial_analytics.repository_operational import build_current_operation


@pytest.mark.parametrize("detalle", [False, True])
def test_neto_cinco_unidades(monkeypatch, detalle):
    fecha = date(2026, 12, 21)
    casos = {
        "130MID": ("55111.80", "0", "889.20", 7, 0, 29, 0),
        "130QRO": ("29094", "0", "0", 8, 0, 21, 0),
        "CIENFUEGOS": ("37187", "0", "162", 12, 0, 43, 0),
        "ESTELAR": ("5637", "4800", "63", 4, 2, 10, 2),
        "ORIGEN": ("50676.02", "13633.99", "1419.85", 18, 6, 59, 20),
    }
    def consulta(sql):
        assert "OPENJSON" not in sql
        assert ("a.detalle_abiertas_json" in sql) == detalle
        assert "a.fecha_operacion = '2026-12-21'" in sql
        assert all("'" + u + "'" in sql for u in casos)
        return [dict(unidad_negocio_codigo=u, unidad_negocio_pk=u, fecha_operacion=fecha,
                     sistema_origen="MPRO" if u == "ORIGEN" else "SoftRestaurant",
                     ventas_abiertas=Decimal(a), ventas_cerradas_dia=Decimal(c),
                     propinas_abiertas=Decimal(p), propinas_cerradas_dia=0,
                     tickets_abiertos=t, tickets_cerrados_dia=tc, pax_abiertos=n,
                     pax_cerrados_dia=nc, total_estimado_dia=Decimal(a)+Decimal(c),
                     detalle_abiertas_json='[{"folio":1,"total_ticket":999}]' if detalle else None)
                for u, (a,c,p,t,tc,n,nc) in casos.items()]

    monkeypatch.setattr(repo, "_execute_readonly_query", consulta)
    monkeypatch.setattr(repo, "_resolver_unidades_abiertas", lambda us: (us, {u:u for u in us}))
    def leer(d, us):
        return repo.get_ventas_dia_abiertas(d, us, include_detalle_json=detalle)
    monkeypatch.setattr("modules.comercial_analytics.repository_operational.get_ventas_dia_abiertas", leer)
    corte = build_current_operation(allowed_unit_codes=list(casos), date_resolver=lambda u: fecha)
    total = corte["totales"]["operacion_estimada"]
    assert total["ventas"] == 196139.81
    assert total["propinas"] == 2534.05
    assert total["cheques"] == 57 and total["pax"] == 184
    for fila in corte["items"]:
        a,c,p,*_ = casos[fila["unidad_negocio_id"]]
        assert fila["operacion_estimada"]["ventas"] == float(Decimal(a)+Decimal(c))
        assert fila["operacion_estimada"]["propinas"] == float(p)
