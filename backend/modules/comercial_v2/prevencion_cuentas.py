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
