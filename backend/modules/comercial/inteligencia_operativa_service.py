"""Motor canónico de Inteligencia Operativa Comercial (Frente C — Worker 14.0 / M4).

Evidencia reutilizada: M4 ``SEM-REQUEST-1ED6779569779E03735030A0`` (CERTIFIED_READ_ONLY).

Lógica pura determinista (sin dependencias SQL ni HTTP):
1. **Meseros**: ranking y desempeño por mesero (ventas con IVA, tickets, PAX,
   cheque promedio, consumo por persona, propinas, incidencias atribuidas).
2. **Venta sugestiva**: mide tasa de aceptación directa cuando existen eventos
   registrados de recomendación (``MEDICION_DIRECTA``), o tasa de adopción en
   categorías de upsell configuradas (``PROXY_OPERATIVO``), o ``DATO_AUSENTE``
   cuando el POS no aporta la señal (sin inventar datos).
3. **Rotación de mesas y permanencia**: ciclos por mesa y sección, tiempo
   promedio apertura->cierre cuando existen timestamps reales (``MEDICION_DIRECTA``)
   o ``DATO_AUSENTE`` si faltan marcas de tiempo.
4. **Ocupación y RevPASH**: ocupación de asientos y Revenue Per Available Seat
   Hour (``ventas_total / (asientos_instalados * horas_operacion)``), requiriendo
   capacidad instalada real (fail-closed -> ``DATO_AUSENTE`` si no está definida).
5. **Productividad**: venta y tickets por hora efectivamente trabajada
   (``MEDICION_DIRECTA`` con asistencia RH ``hora_entrada``/``hora_salida``,
   ``PROXY_OPERATIVO`` por turno POS, o ``DATO_AUSENTE``).
6. **Control de incidencias operativas**: consolida cortesías, descuentos,
   cancelaciones, reaperturas, devoluciones y modificaciones de precio por
   mesero y sucursal reutilizando el catálogo de eventos de Control Operativo POS.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

CALIDAD_DIRECTA = "MEDICION_DIRECTA"
CALIDAD_PROXY = "PROXY_OPERATIVO"
CALIDAD_AUSENTE = "DATO_AUSENTE"

_CATEGORIAS_UPSELL_DEFAULT = frozenset({
    "postres",
    "vinos",
    "cocteleria",
    "coctelería",
    "digestivos",
    "entradas",
    "guarniciones",
    "acompanamientos",
    "acompañamientos",
})


def _to_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _norm(value: Any) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _r2(value: float) -> float:
    return round(float(value), 2)


def _parse_dt(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    s = str(value).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def _mesero_key(row: Mapping[str, Any]) -> str:
    for k in ("mesero_id", "mesero_codigo", "id_mesero", "vendedor_id", "usuario_codigo"):
        v = str(row.get(k) or "").strip()
        if v:
            return v.upper()
    nom = str(row.get("mesero_nombre") or row.get("vendedor") or "").strip()
    return nom.upper() if nom else "SIN_MESERO_ASIGNADO"


def _mesero_nombre(row: Mapping[str, Any], fallback_key: str) -> str:
    for k in ("mesero_nombre", "vendedor_nombre", "vendedor", "usuario_nombre"):
        v = str(row.get(k) or "").strip()
        if v:
            return v
    return fallback_key


def calcular_inteligencia_operativa(
    *,
    fecha_inicio: date,
    fecha_fin: date,
    tickets_mesero_rows: Iterable[Mapping[str, Any]],
    recomendaciones_rows: Iterable[Mapping[str, Any]] = (),
    lineas_upsell_rows: Iterable[Mapping[str, Any]] = (),
    mesas_rows: Iterable[Mapping[str, Any]] = (),
    capacidad_instalada_rows: Iterable[Mapping[str, Any]] = (),
    asistencia_rh_rows: Iterable[Mapping[str, Any]] = (),
    incidencias_rows: Iterable[Mapping[str, Any]] = (),
    categorias_upsell: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Construye el diagnóstico integral de Inteligencia Operativa (Frente C / M4)."""
    if fecha_fin < fecha_inicio:
        raise ValueError("fecha_fin no puede ser menor a fecha_inicio")

    cats_upsell = (
        frozenset(_norm(c) for c in categorias_upsell if _norm(c))
        if categorias_upsell
        else _CATEGORIAS_UPSELL_DEFAULT
    )

    # 1. Desempeño por mesero (ventas con IVA, tickets, PAX, propinas)
    meseros_acc: Dict[str, Dict[str, Any]] = {}
    ventas_totales_piso = 0.0
    tickets_totales_piso = 0
    pax_totales_piso = 0
    propinas_totales_piso = 0.0

    for row in tickets_mesero_rows:
        if _to_int(row.get("cancelado_origen"), 0) == 1 or row.get("cancelado") is True:
            continue
        mkey = _mesero_key(row)
        acc = meseros_acc.get(mkey)
        if acc is None:
            acc = {
                "mesero_id": mkey,
                "mesero_nombre": _mesero_nombre(row, mkey),
                "unidades": set(),
                "ventas_total": 0.0,
                "tickets_total": 0,
                "pax_total": 0,
                "propinas_total": 0.0,
                "horas_trabajadas_rh": 0.0,
                "horas_turno_pos": 0.0,
                "recomendaciones_registradas": 0,
                "recomendaciones_aceptadas": 0,
                "tickets_con_upsell": set(),
                "incidencias_conteo": 0,
                "incidencias_monto": 0.0,
            }
            meseros_acc[mkey] = acc

        v = _to_float(row.get("ventas_total", row.get("total", 0.0)))
        t = _to_int(row.get("tickets_total", 1), 1)
        p = _to_int(row.get("pax_total", row.get("comensales", 0)), 0)
        pr = _to_float(row.get("propinas_total", row.get("propina", 0.0)))
        acc["ventas_total"] += v
        acc["tickets_total"] += t
        acc["pax_total"] += p
        acc["propinas_total"] += pr
        if row.get("horas_turno_pos") is not None:
            acc["horas_turno_pos"] += max(0.0, _to_float(row.get("horas_turno_pos"), 0.0))
        if row.get("unidad_codigo"):
            acc["unidades"].add(str(row["unidad_codigo"]).strip().upper())

        ventas_totales_piso += v
        tickets_totales_piso += t
        pax_totales_piso += p
        propinas_totales_piso += pr

    # 2. Asistencia RH efectiva (hora_entrada / hora_salida o horas_trabajadas)
    rh_registros_validos = 0
    for rrow in asistencia_rh_rows:
        mkey = _mesero_key(rrow)
        horas = _to_float(rrow.get("horas_trabajadas"), -1.0)
        if horas < 0.0:
            he = _parse_dt(rrow.get("hora_entrada"))
            hs = _parse_dt(rrow.get("hora_salida"))
            if he and hs and hs > he:
                horas = (hs - he).total_seconds() / 3600.0
        if horas > 0.0:
            rh_registros_validos += 1
            if mkey not in meseros_acc:
                meseros_acc[mkey] = {
                    "mesero_id": mkey,
                    "mesero_nombre": _mesero_nombre(rrow, mkey),
                    "unidades": set(),
                    "ventas_total": 0.0,
                    "tickets_total": 0,
                    "pax_total": 0,
                    "propinas_total": 0.0,
                    "horas_trabajadas_rh": 0.0,
                    "horas_turno_pos": 0.0,
                    "recomendaciones_registradas": 0,
                    "recomendaciones_aceptadas": 0,
                    "tickets_con_upsell": set(),
                    "incidencias_conteo": 0,
                    "incidencias_monto": 0.0,
                }
            meseros_acc[mkey]["horas_trabajadas_rh"] += horas

    # 3. Venta sugestiva: directa (recomendaciones) vs proxy (adopción categorías upsell)
    recs_totales = 0
    recs_aceptadas = 0
    for rec in recomendaciones_rows:
        mkey = _mesero_key(rec)
        reg = max(1, _to_int(rec.get("recomendaciones_registradas", 1), 1))
        acep = _to_int(rec.get("recomendaciones_aceptadas", 1 if rec.get("sugerencia_aceptada") else 0), 0)
        acep = max(0, min(reg, acep))
        recs_totales += reg
        recs_aceptadas += acep
        if mkey in meseros_acc:
            meseros_acc[mkey]["recomendaciones_registradas"] += reg
            meseros_acc[mkey]["recomendaciones_aceptadas"] += acep

    tickets_upsell_global: set[str] = set()
    tickets_lineas_total: set[str] = set()
    for lrow in lineas_upsell_rows:
        if _to_int(lrow.get("cancelado_origen"), 0) == 1:
            continue
        tid = str(lrow.get("ticket_id") or lrow.get("numero_ticket") or "").strip()
        if not tid:
            continue
        tickets_lineas_total.add(tid)
        fam = _norm(lrow.get("familia") or lrow.get("categoria"))
        sub = _norm(lrow.get("subfamilia"))
        if fam in cats_upsell or sub in cats_upsell:
            tickets_upsell_global.add(tid)
            mkey = _mesero_key(lrow)
            if mkey in meseros_acc:
                meseros_acc[mkey]["tickets_con_upsell"].add(tid)

    if recs_totales > 0:
        calidad_sugestiva = CALIDAD_DIRECTA
        tasa_sugestiva_pct: Optional[float] = _r2((recs_aceptadas / recs_totales) * 100.0)
        nota_sugestiva = "Medición directa desde recomendaciones registradas y aceptadas."
    elif tickets_lineas_total:
        calidad_sugestiva = CALIDAD_PROXY
        tasa_sugestiva_pct = _r2((len(tickets_upsell_global) / len(tickets_lineas_total)) * 100.0)
        nota_sugestiva = (
            "Proxy operativo: % de tickets con líneas de categorías upsell "
            "(el POS origen no registra recomendaciones rechazadas)."
        )
    else:
        calidad_sugestiva = CALIDAD_AUSENTE
        tasa_sugestiva_pct = None
        nota_sugestiva = "Dato ausente: sin eventos de recomendación ni líneas de ticket para estimar venta sugestiva."

    # 4. Control de incidencias operativas por mesero y tipo
    incidencias_por_tipo: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"conteo": 0, "impacto_economico": 0.0})
    incidencias_totales_conteo = 0
    incidencias_totales_monto = 0.0
    for irow in incidencias_rows:
        tipo = str(irow.get("tipo_incidencia") or irow.get("kpi_code") or "INCIDENCIA_OPERATIVA").strip().upper()
        monto = abs(_to_float(irow.get("impacto_economico", irow.get("monto", 0.0))))
        incidencias_por_tipo[tipo]["conteo"] += 1
        incidencias_por_tipo[tipo]["impacto_economico"] += monto
        incidencias_totales_conteo += 1
        incidencias_totales_monto += monto
        mkey = _mesero_key(irow)
        if mkey in meseros_acc:
            meseros_acc[mkey]["incidencias_conteo"] += 1
            meseros_acc[mkey]["incidencias_monto"] += monto

    # 5. Rotación de mesas, estancia, ocupación y RevPASH
    secciones_acc: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"seccion": "", "mesas_unicas": set(), "ciclos_mesa": 0, "pax_total": 0, "ventas_total": 0.0, "estancias_min": []}
    )
    mesas_unicas_global: set[str] = set()
    ciclos_totales_mesa = 0
    estancias_min_global: List[float] = []
    for mrow in mesas_rows:
        sec = str(mrow.get("seccion_id") or mrow.get("seccion") or "GENERAL").strip().upper()
        mid = str(mrow.get("mesa_id") or mrow.get("mesa_codigo") or mrow.get("mesa") or "").strip().upper()
        if not mid:
            continue
        sec_acc = secciones_acc[sec]
        sec_acc["seccion"] = sec
        sec_acc["mesas_unicas"].add(mid)
        mesas_unicas_global.add(f"{sec}:{mid}")
        ciclos = max(1, _to_int(mrow.get("ciclos", 1), 1))
        sec_acc["ciclos_mesa"] += ciclos
        ciclos_totales_mesa += ciclos
        sec_acc["pax_total"] += _to_int(mrow.get("comensales", mrow.get("pax", 0)), 0)
        sec_acc["ventas_total"] += _to_float(mrow.get("ventas_total", mrow.get("total", 0.0)))

        ap = _parse_dt(mrow.get("apertura_mesa"))
        ci = _parse_dt(mrow.get("cierre_mesa"))
        if ap and ci and ci > ap:
            mins = (ci - ap).total_seconds() / 60.0
            if 1.0 <= mins <= 720.0:
                sec_acc["estancias_min"].append(mins)
                estancias_min_global.append(mins)

    asientos_instalados_total = 0
    mesas_instaladas_total = 0
    horas_servicio_totales = 0.0
    asientos_hora_totales = 0.0
    for cap in capacidad_instalada_rows:
        asientos = max(0, _to_int(cap.get("asientos_instalados", cap.get("capacidad_asientos", 0)), 0))
        mesas_inst = max(0, _to_int(cap.get("mesas_instaladas", cap.get("capacidad_mesas", 0)), 0))
        horas = max(0.0, _to_float(cap.get("horas_servicio_periodo", cap.get("horas_operacion", 0.0)), 0.0))
        asientos_instalados_total += asientos
        mesas_instaladas_total += mesas_inst
        horas_servicio_totales += horas
        if asientos > 0 and horas > 0:
            asientos_hora_totales += asientos * horas

    base_mesas = mesas_instaladas_total if mesas_instaladas_total > 0 else len(mesas_unicas_global)
    if ciclos_totales_mesa > 0 and base_mesas > 0:
        rotacion_mesas: Optional[float] = _r2(ciclos_totales_mesa / base_mesas)
        calidad_rotacion = CALIDAD_DIRECTA if mesas_instaladas_total > 0 else CALIDAD_PROXY
    else:
        rotacion_mesas = None
        calidad_rotacion = CALIDAD_AUSENTE

    if estancias_min_global:
        estancia_prom_min: Optional[float] = _r2(sum(estancias_min_global) / len(estancias_min_global))
        calidad_estancia = CALIDAD_DIRECTA
    else:
        estancia_prom_min = None
        calidad_estancia = CALIDAD_AUSENTE

    if asientos_hora_totales > 0:
        revpash: Optional[float] = _r2(ventas_totales_piso / asientos_hora_totales)
        ocupacion_pct: Optional[float] = _r2(min(100.0, (pax_totales_piso / asientos_hora_totales) * 100.0)) if pax_totales_piso > 0 else 0.0
        calidad_revpash = CALIDAD_DIRECTA
    else:
        revpash = None
        ocupacion_pct = None
        calidad_revpash = CALIDAD_AUSENTE

    # 6. Consolidar lista de meseros y productividad
    horas_rh_global = sum(m["horas_trabajadas_rh"] for m in meseros_acc.values())
    horas_pos_global = sum(m["horas_turno_pos"] for m in meseros_acc.values())
    if horas_rh_global > 0:
        calidad_productividad = CALIDAD_DIRECTA
        horas_base_global = horas_rh_global
        venta_por_hora_global: Optional[float] = _r2(ventas_totales_piso / horas_rh_global)
        tickets_por_hora_global: Optional[float] = _r2(tickets_totales_piso / horas_rh_global)
    elif horas_pos_global > 0:
        calidad_productividad = CALIDAD_PROXY
        horas_base_global = horas_pos_global
        venta_por_hora_global = _r2(ventas_totales_piso / horas_pos_global)
        tickets_por_hora_global = _r2(tickets_totales_piso / horas_pos_global)
    else:
        calidad_productividad = CALIDAD_AUSENTE
        horas_base_global = 0.0
        venta_por_hora_global = None
        tickets_por_hora_global = None

    ranking_meseros: List[Dict[str, Any]] = []
    for m in meseros_acc.values():
        v = _r2(m["ventas_total"])
        t = m["tickets_total"]
        p = m["pax_total"]
        pr = _r2(m["propinas_total"])
        horas_m = m["horas_trabajadas_rh"] if m["horas_trabajadas_rh"] > 0 else m["horas_turno_pos"]
        cal_horas_m = (
            CALIDAD_DIRECTA
            if m["horas_trabajadas_rh"] > 0
            else (CALIDAD_PROXY if m["horas_turno_pos"] > 0 else CALIDAD_AUSENTE)
        )
        tasa_sug_m: Optional[float] = None
        if m["recomendaciones_registradas"] > 0:
            tasa_sug_m = _r2((m["recomendaciones_aceptadas"] / m["recomendaciones_registradas"]) * 100.0)
        elif t > 0 and m["tickets_con_upsell"]:
            tasa_sug_m = _r2((len(m["tickets_con_upsell"]) / t) * 100.0)

        ranking_meseros.append({
            "mesero_id": m["mesero_id"],
            "mesero_nombre": m["mesero_nombre"],
            "unidades": sorted(m["unidades"]),
            "ventas_total": v,
            "tickets_total": t,
            "pax_total": p,
            "cheque_promedio": _r2(v / t) if t > 0 else 0.0,
            "consumo_por_persona": _r2(v / p) if p > 0 else 0.0,
            "propinas_total": pr,
            "tasa_propina_pct": _r2((pr / v) * 100.0) if v > 0 else 0.0,
            "horas_trabajadas": _r2(horas_m) if horas_m > 0 else None,
            "calidad_horas": cal_horas_m,
            "venta_por_hora": _r2(v / horas_m) if horas_m > 0 else None,
            "tickets_por_hora": _r2(t / horas_m) if horas_m > 0 else None,
            "tasa_venta_sugestiva_pct": tasa_sug_m,
            "incidencias_conteo": m["incidencias_conteo"],
            "incidencias_monto": _r2(m["incidencias_monto"]),
            "incidencias_pct_venta": _r2((m["incidencias_monto"] / v) * 100.0) if v > 0 else 0.0,
        })
    ranking_meseros.sort(key=lambda x: (-x["ventas_total"], -x["tickets_total"], x["mesero_id"]))

    por_seccion = sorted(
        [
            {
                "seccion": s["seccion"],
                "mesas_activas": len(s["mesas_unicas"]),
                "ciclos_mesa": s["ciclos_mesa"],
                "rotacion_mesas": _r2(s["ciclos_mesa"] / len(s["mesas_unicas"])) if s["mesas_unicas"] else 0.0,
                "pax_total": s["pax_total"],
                "ventas_total": _r2(s["ventas_total"]),
                "estancia_promedio_min": _r2(sum(s["estancias_min"]) / len(s["estancias_min"]))
                if s["estancias_min"]
                else None,
            }
            for s in secciones_acc.values()
        ],
        key=lambda x: (-x["ventas_total"], x["seccion"]),
    )

    return {
        "schema": "edarsahub.comercial.inteligencia-operativa.frente-c.v1",
        "evidencia_base": "SEM-REQUEST-1ED6779569779E03735030A0",
        "periodo": {
            "fecha_inicio": fecha_inicio.isoformat(),
            "fecha_fin": fecha_fin.isoformat(),
        },
        "calidad_medicion": {
            "meseros_ventas": CALIDAD_DIRECTA if tickets_totales_piso > 0 else CALIDAD_AUSENTE,
            "venta_sugestiva": calidad_sugestiva,
            "rotacion_mesas": calidad_rotacion,
            "estancia_promedio": calidad_estancia,
            "ocupacion_revpash": calidad_revpash,
            "productividad_horas": calidad_productividad,
            "control_incidencias": CALIDAD_DIRECTA if incidencias_totales_conteo > 0 else CALIDAD_AUSENTE,
        },
        "resumen_operativo": {
            "ventas_total_con_iva": _r2(ventas_totales_piso),
            "tickets_total": tickets_totales_piso,
            "pax_total": pax_totales_piso,
            "cheque_promedio": _r2(ventas_totales_piso / tickets_totales_piso) if tickets_totales_piso > 0 else 0.0,
            "consumo_por_persona": _r2(ventas_totales_piso / pax_totales_piso) if pax_totales_piso > 0 else 0.0,
            "propinas_total": _r2(propinas_totales_piso),
            "meseros_activos": len(ranking_meseros),
        },
        "meseros": ranking_meseros,
        "venta_sugestiva": {
            "calidad": calidad_sugestiva,
            "tasa_pct": tasa_sugestiva_pct,
            "recomendaciones_registradas": recs_totales,
            "recomendaciones_aceptadas": recs_aceptadas,
            "tickets_con_upsell_proxy": len(tickets_upsell_global),
            "tickets_evaluados_proxy": len(tickets_lineas_total),
            "nota": nota_sugestiva,
        },
        "rotacion_y_ocupacion": {
            "calidad_rotacion": calidad_rotacion,
            "calidad_estancia": calidad_estancia,
            "calidad_revpash": calidad_revpash,
            "mesas_instaladas": mesas_instaladas_total,
            "mesas_observadas": len(mesas_unicas_global),
            "ciclos_mesa_total": ciclos_totales_mesa,
            "rotacion_mesas": rotacion_mesas,
            "estancia_promedio_min": estancia_prom_min,
            "asientos_instalados": asientos_instalados_total,
            "horas_servicio_periodo": _r2(horas_servicio_totales),
            "ocupacion_pct": ocupacion_pct,
            "revpash": revpash,
            "por_seccion": por_seccion,
        },
        "productividad": {
            "calidad": calidad_productividad,
            "horas_base_total": _r2(horas_base_global) if horas_base_global > 0 else None,
            "horas_rh_registradas": _r2(horas_rh_global),
            "horas_pos_registradas": _r2(horas_pos_global),
            "venta_por_hora": venta_por_hora_global,
            "tickets_por_hora": tickets_por_hora_global,
            "registros_asistencia_rh": rh_registros_validos,
        },
        "control_incidencias": {
            "total_incidencias": incidencias_totales_conteo,
            "impacto_economico_total": _r2(incidencias_totales_monto),
            "pct_sobre_ventas": _r2((incidencias_totales_monto / ventas_totales_piso) * 100.0)
            if ventas_totales_piso > 0
            else 0.0,
            "por_tipo": {
                k: {"conteo": v["conteo"], "impacto_economico": _r2(v["impacto_economico"])}
                for k, v in sorted(incidencias_por_tipo.items())
            },
        },
    }
