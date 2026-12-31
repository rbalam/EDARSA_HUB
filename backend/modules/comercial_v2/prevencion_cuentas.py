"""Evaluación interna sobre una cuenta autorizada de Comercial. Sin E/S."""
from decimal import Decimal, InvalidOperation
import json


def evaluar_cuenta(*, unidad, fecha_operativa, sistema, folio, partidas, catalogo,
                   minutos, vigente, completa, dividida, limites, objetivo, anterior=None):
    """Catálogo de la unidad por código -> (tipo, porciones por unidad).
    El consumidor debe verificar alcance, frescura y orden de sincronización.
    No deducir antigüedad de la hora impresa ni venta recuperada de un incremento.
    """
    def pendiente():
        return {"estado": "SIN_VERIFICAR", "accion": None}

    if (vigente is not True or completa is not True or dividida is not False
            or not partidas or not all((unidad, fecha_operativa, sistema, folio))):
        return pendiente()
    clave = json.dumps([str(x) for x in ("PAX_BEBIDAS", unidad, fecha_operativa, sistema, folio)],
                       separators=(",", ":"))
    previo = anterior if anterior and anterior.get("clave") == clave else {}
    if all(p.get("estado_ticket") == "CERRADA" and p.get("folio") == folio
           and p.get("sistema_origen") == sistema for p in partidas):
        return {"clave": clave, "estado": "CERRADA",
                "accion": "RESOLVER" if previo.get("nivel", 0) else None}
    pax = partidas[0].get("pax")
    mesa = partidas[0].get("mesa")
    if type(pax) is not int or pax <= 0 or not mesa:
        return pendiente()
    cantidades = {"BEBIDA": Decimal(0), "ALIMENTO": Decimal(0)}
    vistos = {}
    try:
        meta = Decimal(str(objetivo))
        if not meta.is_finite() or meta <= 0:
            return pendiente()
        for p in partidas:
            if (p.get("estado_ticket") != "ABIERTA" or p.get("folio") != folio
                    or p.get("sistema_origen") != sistema or p.get("mesa") != mesa
                    or p.get("pax") != pax or p.get("ticket_fecha_baja")):
                return pendiente()
            codigo = p.get("producto_codigo")
            linea = p.get("partida_key") or p.get("partida_origen_id")
            if not linea:
                return pendiente()
            if linea in vistos:
                if vistos[linea] != p:
                    return pendiente()
                continue
            vistos[linea] = p
            if p.get("partida_fecha_baja"):
                continue
            if not codigo or codigo == "SIN_CODIGO":
                return pendiente()
            tipo, porciones = catalogo[codigo]
            if tipo == "MODIFICADOR":
                continue
            n, factor = Decimal(str(p["cantidad"])), Decimal(str(porciones))
            if not n.is_finite() or not factor.is_finite() or n <= 0 or factor <= 0:
                return pendiente()
            cantidades[tipo] += n * factor
        if not any(cantidades.values()):
            return pendiente()
        if (len(limites) != 3 or any(type(v) is not int for v in limites)
                or not 0 < limites[0] < limites[1] < limites[2]):
            return pendiente()
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return pendiente()
    bebidas = cantidades["BEBIDA"]
    diferencia = max(Decimal(0), pax * meta - bebidas)
    base = {"clave": clave, "pax": pax, "bebidas": float(bebidas),
            "alimentos": float(cantidades["ALIMENTO"]), "por_pax": round(float(bebidas / pax), 2),
            "diferencia_referencia": float(diferencia), "accion": None}
    anterior_nivel = previo.get("nivel", 0)
    if not diferencia:
        return dict(base, estado="EN_REFERENCIA", nivel=0,
                    accion="RESOLVER" if anterior_nivel else None)
    if type(minutos) is not int or minutos < 0:
        return dict(base, estado="FALTA_ANTIGUEDAD", nivel=anterior_nivel)
    nivel = max(anterior_nivel, sum(minutos >= umbral for umbral in limites))
    accion = None
    if nivel > anterior_nivel:
        accion = ("AVISAR_CAPITAN", "CREAR_ACTIVIDAD", "ESCALAR_GERENTE")[nivel - 1]
    return dict(base, estado="REVISAR" if nivel else "OBSERVAR", nivel=nivel,
                accion=accion, mensaje=f"{pax} comensales y {bebidas:g} porciones de bebida. "
                "¿Son correctos los comensales y la captura? Verificar pedidos pendientes, "
                "consumo compartido y si alguien desea otra bebida.")


def evaluar_con_historial(*, cuenta, servicio, turno, historico, minimo, tramo_minutos):
    """Recibe cortes sincronizados y autorizados, nunca cierres usados como cortes intermedios."""
    from datetime import date
    from statistics import median

    base = evaluar_cuenta(**cuenta)
    base.update(origen_referencia="CONFIGURACION", muestras=0)
    edad = cuenta.get("minutos")
    if (base["estado"] not in {"EN_REFERENCIA", "OBSERVAR", "REVISAR"}
            or type(edad) is not int or edad < 0 or not servicio or not turno
            or type(minimo) is not int or minimo < 2
            or type(tramo_minutos) is not int or tramo_minutos < 1):
        return base
    try:
        dia = date.fromisoformat(str(cuenta["fecha_operativa"]))
    except (TypeError, ValueError):
        return base
    unicas, conflictos = {}, set()
    for fila in historico:
        if not isinstance(fila, dict) or fila.get("verificada") is not True:
            continue
        try:
            fecha = date.fromisoformat(str(fila["fecha_operativa"]))
            tiempo = fila["minutos"]
            if (fecha >= dia or fila["unidad"] != cuenta["unidad"]
                    or fila["sistema"] != cuenta["sistema"] or fila["servicio"] != servicio
                    or fila["turno"] != turno or fila["pax"] != base["pax"]
                    or type(fila["pax"]) is not int or not fila["folio"]
                    or type(tiempo) is not int or tiempo < 0 or tiempo > edad
                    or tiempo // tramo_minutos != edad // tramo_minutos):
                continue
            clave = (fecha, str(fila["folio"]))
            n = Decimal(str(fila["bebidas"]))
            if not n.is_finite() or n < 0:
                continue
            marca = (clave, tiempo)
            if marca in unicas and unicas[marca] != n:
                conflictos.add(clave)
            unicas[marca] = n
        except (KeyError, TypeError, ValueError, InvalidOperation):
            continue
    por_ticket = {}
    for (clave, tiempo), n in unicas.items():
        if clave not in conflictos and tiempo > por_ticket.get(clave, (-1,))[0]:
            por_ticket[clave] = (tiempo, n)
    base["muestras"] = len(por_ticket)
    if len(por_ticket) < minimo:
        return base
    objetivo = median(n for _, n in por_ticket.values()) / base["pax"]
    if objetivo <= 0:
        return base
    resultado = evaluar_cuenta(**dict(cuenta, objetivo=objetivo))
    return dict(resultado, origen_referencia="MEDIANA_HISTORICA",
                muestras=len(por_ticket), referencia_por_pax=float(objetivo))


def medir_seguimiento(*, aviso, corte, minimo_minutos):
    """Un par por alerta. Cambio observado en MXN con IVA, sin inferir causalidad."""
    from datetime import datetime
    if type(minimo_minutos) is not int or minimo_minutos < 0:
        return None
    try:
        if (not aviso["clave"] or not aviso["id_aviso"] or aviso["clave"] != corte["clave"]
                or aviso["id_aviso"] != corte["id_aviso"] or aviso["entregado"] is not True
                or any(x["verificado"] is not True or x["moneda"] != "MXN"
                       or x["con_iva"] is not True for x in (aviso, corte))):
            return None
        inicio, fin = (datetime.fromisoformat(x["instante"]) for x in (aviso, corte))
        if inicio.utcoffset() is None or fin.utcoffset() is None or fin <= inicio:
            return None
        if (fin - inicio).total_seconds() < minimo_minutos * 60:
            return None
        a, b = (Decimal(str(x["total_ticket"])) for x in (aviso, corte))
        if any(not n.is_finite() or n < 0 for n in (a, b)):
            return None
        return {"id_aviso": aviso["id_aviso"], "variacion_mxn": str((b-a).quantize(Decimal("0.01"))),
                "venta_atribuible_mxn": None, "resuelta": corte["estado"] == "EN_REFERENCIA"}
    except (TypeError, ValueError, KeyError, InvalidOperation):
        return None


def avisos_sincronizados(unidad, dia, *, leer, consultar, ahora, vigencia):
    """Vista consultiva del último corte. Nunca despacha acciones ni expone datos de clientes."""
    from datetime import timedelta, timezone, datetime
    from collections import defaultdict
    pk, codigo = unidad["unidad_negocio_pk"], unidad["codigo"]
    if not pk or not codigo or not str(codigo).strip() or ahora.utcoffset() is None:
        return [], True
    cortes = leer(dia, [pk], include_detalle_json=True)
    if len(cortes) != 1:
        return [], True
    corte = cortes[0]
    if (str(corte.get("unidad_negocio_pk")).lower() != str(pk).lower()
            or corte.get("unidad_negocio_codigo") != codigo
            or str(corte.get("fecha_operacion"))[:10] != dia.isoformat()
            or not corte.get("sync_run_id")):
        return [], True
    sello = corte.get("fecha_ultima_actualizacion")
    if not isinstance(sello, datetime):
        return [], True
    if sello.utcoffset() is None:
        sello = sello.replace(tzinfo=timezone.utc)  # SYSUTCDATETIME en el repositorio
    if not timedelta(0) <= ahora - sello <= vigencia:
        return [], True
    abiertos = corte.get("tickets_abiertos")
    if type(abiertos) is not int or abiertos < 0:
        return [], True
    detalle = corte.get("detalle_abiertas_json")
    try:
        filas = json.loads("[]" if detalle is None else detalle, parse_float=Decimal)
    except (ValueError, TypeError):
        return [], True
    if not isinstance(filas, list):
        return [], True
    if abiertos == 0:
        # Un resumen vacío no descarta cuentas si el detalle lo contradice.
        return [], any(not isinstance(p, dict) or p.get("estado_ticket") != "CERRADA"
                       for p in filas)
    if not filas:
        return [], True
    cuentas, mesas, productos = defaultdict(list), set(), set()
    for p in filas:
        if not isinstance(p, dict):
            return [], True
        if p.get("estado_ticket") == "CERRADA":
            continue
        if (p.get("estado_ticket") != "ABIERTA" or not p.get("folio")
                or not p.get("mesa") or not p.get("producto_codigo")
                or not p.get("sistema_origen") or p["sistema_origen"] != corte.get("sistema_origen")):
            return [], True
        cuentas[p["folio"]].append(p)
        productos.add(p["producto_codigo"])
        mesa = str(p["mesa"]).strip().casefold()
        if not mesa or (len(cuentas[p["folio"]]) == 1 and mesa in mesas):
            return [], True
        if mesa != str(cuentas[p["folio"]][0]["mesa"]).strip().casefold():
            return [], True
        mesas.add(mesa)
    if (not cuentas or len(cuentas) != corte.get("tickets_abiertos")
            or len(mesas) != len(cuentas) or len(productos) > 500):
        return [], True
    # Código y nombre exactos por unidad. Si hubo más de un producto, no inferir.
    marcadores = ",".join(["%s"] * len(productos))
    sql = f"""
        SELECT TOP (1001) d.producto_codigo_fuente AS codigo, d.producto_nombre AS nombre,
               MIN(cc.Codigo) AS clase
        FROM Comercial_Inteligencia_VentasDetalleProducto d
        LEFT JOIN Sync_Productos p ON p.ProductoID=d.producto_id
        LEFT JOIN Comercial_ClasificacionesProducto cc
          ON cc.ClasificacionProductoID=p.ClasificacionProductoID
        WHERE d.activo=1 AND d.unidad_negocio_id=%s AND d.fecha_operacion BETWEEN %s AND %s
          AND d.producto_codigo_fuente IN ({marcadores})
        GROUP BY d.producto_codigo_fuente, d.producto_nombre
        HAVING COUNT(DISTINCT d.producto_id)=1 AND COUNT(cc.Codigo)=COUNT(*)
          AND COUNT(DISTINCT cc.Codigo)=1
    """
    clases = {"BEBIDAS": "BEBIDA", "ALIMENTOS": "ALIMENTO"}
    filas_catalogo = consultar(sql, (codigo, dia - timedelta(days=30), dia, *sorted(productos)))
    if len(filas_catalogo) > 1000:
        return [], True
    catalogo = {(str(r["codigo"]), r["nombre"]): clases.get(r["clase"]) for r in filas_catalogo}
    avisos, parcial = [], False
    for folio, lineas in cuentas.items():
        tipos = {}
        for p in lineas:
            clave = p["producto_codigo"]
            tipo = catalogo.get((clave, p.get("producto_nombre")))
            if not tipo or tipos.setdefault(clave, (tipo, 1))[0] != tipo:
                parcial = True
                break
        else:
            if len({p.get("folio_origen") or folio for p in lineas}) != 1:
                parcial = True
                continue
            # Referencia inicial en unidades registradas. No presupone porciones ni edad.
            r = evaluar_cuenta(unidad=pk, fecha_operativa=dia, sistema=corte["sistema_origen"],
                               folio=folio, partidas=lineas, catalogo=tipos, minutos=None,
                               vigente=True, completa=True, dividida=False,
                               limites=(10, 15, 25), objetivo=1)
            if r["estado"] == "SIN_VERIFICAR":
                parcial = True
            elif r["estado"] == "FALTA_ANTIGUEDAD":
                avisos.append(dict(
                    dedup_key=("pax_bebidas", str(pk), r["clave"]), advisory_only=True,
                    side_effect=False, unidad=unidad["nombre"], tipo="Servicio",
                    fuente="Comercial_Ventas_Dia_Abiertas_v2", corte=dia.isoformat(),
                    metodo="unidades_por_comensal", confianza="PRELIMINAR",
                    mensaje=(f"Mesa {lineas[0]['mesa']}, folio {folio}: {r['pax']} comensales y "
                             f"{r['bebidas']:g} bebidas registradas ({r['por_pax']:.2f} por persona). "
                             "Verificar tiempo de servicio, personas presentes, cuentas divididas, "
                             "bebidas compartidas y pedidos pendientes antes de intervenir.")))
    return avisos[:5], parcial or len(avisos) > 5
