"""Caso de referencia del folio 20. Identificadores de catálogo simulados."""
import pytest
from modules.comercial_v2.prevencion_cuentas import evaluar_cuenta


def caso(**cambios):
    cab = dict(folio="20", mesa="AFUERA4", sistema_origen="SR", pax=6,
               estado_ticket="ABIERTA", cantidad=1)
    filas = [dict(cab, partida_origen_id=str(i), producto_codigo=str(i),
                  producto_nombre=nombre, precio_unitario=precio)
             for i, (nombre, precio) in enumerate([
                 ("LIMONADA", 49), ("TECATE LIGHT BARRIL DRAFT 20 OZ", 99),
                 ("86 AZUCAR", 0)], 1)]
    datos = dict(unidad="DOGHAUS MERIDA", fecha_operativa="2026-12-29",
                 sistema="SR", folio="20", partidas=filas,
                 catalogo={"1": ("BEBIDA", 1), "2": ("BEBIDA", 1),
                           "3": ("MODIFICADOR", 0)}, minutos=None, vigente=True,
                 completa=True, dividida=False, limites=(10, 15, 25), objetivo=1)
    datos.update(cambios)
    return datos


def test_folio_20_sin_inventar_antiguedad():
    datos = caso()
    assert sum(p["precio_unitario"] for p in datos["partidas"]) == 148
    r = evaluar_cuenta(**datos)
    assert (r["pax"], r["bebidas"], r["alimentos"], r["por_pax"]) == (6, 2, 0, 0.33)
    assert r["diferencia_referencia"] == 4
    assert r["estado"] == "FALTA_ANTIGUEDAD" and r["accion"] is None


def test_transiciones_sin_duplicados():
    anterior = None
    for minutos, esperado in [(3, None), (10, "AVISAR_CAPITAN"), (12, None),
                               (15, "CREAR_ACTIVIDAD"), (25, "ESCALAR_GERENTE"), (40, None)]:
        anterior = evaluar_cuenta(**caso(minutos=minutos, anterior=anterior))
        assert anterior["accion"] == esperado
    datos = caso(anterior=anterior)
    datos["catalogo"]["1"] = ("BEBIDA", 5)
    assert evaluar_cuenta(**datos)["accion"] == "RESOLVER"
    for p in datos["partidas"]:
        p["estado_ticket"] = "CERRADA"
    salida = evaluar_cuenta(**datos)
    assert salida["accion"] == "RESOLVER"
    datos["anterior"] = salida
    assert evaluar_cuenta(**datos)["accion"] is None


@pytest.mark.parametrize("cambio", [dict(vigente=False), dict(completa=False),
    dict(dividida=True), dict(catalogo={}), dict(limites=(5,5,10)), dict(objetivo=0)])
def test_incompleta_no_alerta(cambio):
    r = evaluar_cuenta(**caso(minutos=30, **cambio))
    assert r == {"estado": "SIN_VERIFICAR", "accion": None}


def test_duplicado_cancelacion_y_conflicto():
    datos = caso()
    filas = datos["partidas"]
    filas.append(dict(filas[0]))
    assert evaluar_cuenta(**datos)["bebidas"] == 2
    filas[1]["partida_fecha_baja"] = "2026-12-29"
    assert evaluar_cuenta(**datos)["bebidas"] == 1
    filas[-1]["cantidad"] = 2
    assert evaluar_cuenta(**datos)["estado"] == "SIN_VERIFICAR"


def test_referencia_solo_cuentas_comparables():
    from modules.comercial_v2.prevencion_cuentas import evaluar_con_historial
    fila = dict(unidad="DOGHAUS MERIDA", sistema="SR", servicio="MESA", turno="CENA",
                fecha_operativa="2026-12-28", minutos=11, pax=6, bebidas=9,
                verificada=True, folio="a")
    datos = dict(cuenta=caso(minutos=12), servicio="MESA", turno="CENA", minimo=3,
                 tramo_minutos=5, historico=[fila, fila, dict(fila, folio="b", bebidas=8),
                    dict(fila, folio="c", unidad="OTRA"), dict(fila, folio="d", turno="DIA"),
                    dict(fila, folio="e", minutos=13), dict(fila, folio="f", pax=2),
                    dict(fila, folio="g", fecha_operativa="2026-12-29")])
    base = evaluar_con_historial(**datos)
    assert base["muestras"] == 2 and base["origen_referencia"] == "CONFIGURACION"
    datos["historico"].append(dict(fila, folio="h", bebidas=90))
    r = evaluar_con_historial(**datos)
    assert r["muestras"] == 3 and r["referencia_por_pax"] == 1.5
    assert r["diferencia_referencia"] == 7
    datos["historico"].append(dict(fila, folio="h", bebidas=5))
    assert evaluar_con_historial(**datos)["muestras"] == 2


def test_seguimiento_sin_atribucion_automatica():
    from modules.comercial_v2.prevencion_cuentas import medir_seguimiento
    a = dict(clave="ticket", id_aviso="evento", entregado=True, verificado=True,
             moneda="MXN", con_iva=True, instante="2026-12-29T20:10:00-06:00", total_ticket=148)
    b = dict(a, instante="2026-12-29T20:25:00-06:00", total_ticket=248, estado="CERRADA")
    r = medir_seguimiento(aviso=a, corte=b, minimo_minutos=10)
    assert r["variacion_mxn"] == "100.00" and r["venta_atribuible_mxn"] is None
    assert not r["resuelta"]
    for cambio in (dict(clave="otro"), dict(moneda="USD"), dict(verificado=False),
                   dict(instante=a["instante"]), dict(id_aviso="otro")):
        assert medir_seguimiento(aviso=a, corte=dict(b, **cambio), minimo_minutos=10) is None


def test_aviso_corte_sincronizado_doghaus():
    import json
    from datetime import datetime, timedelta, timezone
    from modules.comercial_v2.prevencion_cuentas import avisos_sincronizados
    ahora = datetime(2026, 12, 29, 22, 30, tzinfo=timezone.utc)
    dia = ahora.date()
    unidad = dict(unidad_negocio_pk="pk", codigo="unidad", nombre="DOGHAUS MERIDA")
    lineas = caso()["partidas"][:2]
    for p in lineas:
        p.update(sistema_origen="SOFTRESTAURANT", folio_origen="920", vendedor_nombre="PRIVADO")
    lineas[0]["partida_comentario"] = "86 AZUCAR"
    corte = dict(unidad_negocio_pk="pk", unidad_negocio_codigo="unidad", fecha_operacion=dia,
                 sistema_origen="SOFTRESTAURANT", tickets_abiertos=1, sync_run_id="prueba",
                 fecha_ultima_actualizacion=ahora, detalle_abiertas_json=json.dumps(lineas))
    def leer(fecha, unidades, include_detalle_json):
        assert fecha == dia and unidades == ["pk"] and include_detalle_json
        return [corte]
    def consultar(sql, params):
        assert params[0] == "unidad" and params[-2:] == ("1", "2")
        return [dict(codigo=p["producto_codigo"], nombre=p["producto_nombre"], clase="BEBIDAS")
                for p in lineas]
    args = dict(unidad=unidad, dia=dia, leer=leer, consultar=consultar, ahora=ahora,
                vigencia=timedelta(minutes=10))
    avisos, parcial = avisos_sincronizados(**args)
    assert not parcial and len(avisos) == 1
    assert "6 comensales y 2 bebidas" in avisos[0]["mensaje"]
    assert "0.33" in avisos[0]["mensaje"] and "PRIVADO" not in str(avisos)
    assert avisos[0]["side_effect"] is False
    assert avisos_sincronizados(**args)[0][0]["dedup_key"] == avisos[0]["dedup_key"]
    assert avisos_sincronizados(**dict(args, consultar=lambda *_: [])) == ([], True)
    assert avisos_sincronizados(**dict(args, ahora=ahora+timedelta(minutes=11))) == ([], True)
    corte["tickets_abiertos"] = 0
    assert avisos_sincronizados(**args) == ([], True)
    corte["detalle_abiertas_json"] = "[]"
    assert avisos_sincronizados(**args) == ([], False)
    corte["tickets_abiertos"] = False
    assert avisos_sincronizados(**args) == ([], True)
    corte["tickets_abiertos"] = 1
    corte["detalle_abiertas_json"] = "["
    assert avisos_sincronizados(**args) == ([], True)
    corte["detalle_abiertas_json"] = json.dumps(lineas)
    corte["detalle_abiertas_json"] = json.dumps([dict(p, mesa="  ") for p in lineas])
    assert avisos_sincronizados(**args) == ([], True)
    corte["tickets_abiertos"] = 2
    corte["detalle_abiertas_json"] = json.dumps(
        lineas + [dict(lineas[0], folio="21"), dict(lineas[1], folio="21", mesa="OTRA")])
    assert avisos_sincronizados(**args) == ([], True)
    corte["tickets_abiertos"] = 1
    corte["detalle_abiertas_json"] = json.dumps(lineas)
    corte["unidad_negocio_pk"] = "otra"
    assert avisos_sincronizados(**args) == ([], True)
