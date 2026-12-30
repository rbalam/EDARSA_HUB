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
