"""Motor canónico de Inteligencia de Productos (Frente B — Worker 14.0 / M6).

Evidencia reutilizada: M6 ``SEM-REQUEST-E459F95911B527C4D51A8F3E`` (CERTIFIED_READ_ONLY).

Lógica pura determinista (sin dependencias SQL ni HTTP):
1. **Top 19**: ranking canónico por ventas con IVA (default ``top_n=19``),
   unidades, participación en ventas y contribución marginal.
2. **Ventas cero con disponibilidad**: cruza catálogo activo disponible contra
   ventas efectivas del periodo, evitando falsos positivos por artículos
   inactivos o no disponibles.
3. **Mix de ventas**: participación por familia, subfamilia y segmento
   (alimentos / bebidas / alcohol / otros).
4. **Rentabilidad con costo de receta vigente**: margen unitario, margen de
   contribución total y porcentaje de costo, separando explícitamente
   ``COSTO_RECETA_VIGENTE`` vs ``SIN_COSTO_RECETA`` (sin inventar costos).
5. **Ingeniería de menú (Kasavana & Smith)**: clasificación en ``ESTRELLA``,
   ``CABALLO_DE_BATALLA``, ``ROMPECABEZAS``, ``PERRO`` y ``SIN_COSTO_EVALUABLE``
   mediante umbrales dinámicos (regla 70% de mix y media ponderada de margen).
6. **Afinidad por ticket (Market Basket)**: pares frecuentes co-ocurrentes con
   ``soporte``, ``confianza`` y ``lift`` reales.

Reglas canónicas EDARSAHUB:
- Venta principal = ``ventas_total`` con IVA.
- Excluye ``cancelado_origen=1``, anticipos financieros y partidas financieras
  de Cava de la venta efectiva de productos.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from itertools import combinations
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

CUADRANTE_ESTRELLA = "ESTRELLA"
CUADRANTE_CABALLO = "CABALLO_DE_BATALLA"
CUADRANTE_ROMPECABEZAS = "ROMPECABEZAS"
CUADRANTE_PERRO = "PERRO"
CUADRANTE_SIN_COSTO = "SIN_COSTO_EVALUABLE"

ESTADO_COSTO_VIGENTE = "COSTO_RECETA_VIGENTE"
ESTADO_SIN_COSTO = "SIN_COSTO_RECETA"

def _flag(value: Any) -> bool:
    """True solo cuando el origen entrega un indicador afirmativo tipado."""
    return value is True or (type(value) is int and value == 1) or (
        isinstance(value, str) and value.strip().lower() in {"true", "1", "si", "sí"}
    )


def _fecha(value: Any) -> Optional[date]:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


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


def _r4(value: float) -> float:
    return round(float(value), 4)


def es_partida_excluida_venta_producto(row: Mapping[str, Any]) -> tuple[bool, Optional[str]]:
    """No excluir por nombre/familia; usar solo movimientos explícitos canónicos."""
    if _flag(row.get("cancelado_origen")) or _flag(row.get("cancelado")):
        return True, "CANCELADO_ORIGEN"
    if _flag(row.get("es_anticipo")):
        return True, "ANTICIPO_FINANCIERO"
    if _flag(row.get("es_cava_financiera")):
        return True, "CAVA_FINANCIERA"
    return False, None


def _producto_key(row: Mapping[str, Any]) -> str:
    pid = str(row.get("producto_id") or row.get("codigo_producto") or "").strip().upper()
    if not pid:
        return ""
    unidad = str(row.get("unidad_codigo") or "").strip().upper()
    origen = str(row.get("origen_sistema") or "").strip().upper()
    return "|".join((origen, unidad, pid)) if unidad else pid


def _ticket_key(row: Mapping[str, Any]) -> str:
    tid = str(row.get("ticket_id") or row.get("numero_ticket") or "").strip()
    if not tid:
        return ""
    unidad = str(row.get("unidad_codigo") or "").strip().upper()
    origen = str(row.get("origen_sistema") or "").strip().upper()
    return "|".join((origen, unidad, tid)) if unidad else tid


def _resolver_costo_unitario(
    key: str, row_costo: Any, costos_receta_map: Mapping[str, Mapping[str, Any]],
    fecha_inicio: date, fecha_fin: date,
) -> tuple[Optional[float], str]:
    """Un costo actual sin periodo certificado NO acredita rentabilidad histórica."""
    info = costos_receta_map.get(key)
    if info is None or not _flag(info.get("fuente_certificada")):
        return None, ESTADO_SIN_COSTO
    desde, hasta = _fecha(info.get("vigente_desde")), _fecha(info.get("vigente_hasta"))
    if desde is None or hasta is None or desde > fecha_inicio or hasta < fecha_fin:
        return None, ESTADO_SIN_COSTO
    costo = _to_float(info.get("costo_unitario"), -1.0)
    return (_r2(costo), ESTADO_COSTO_VIGENTE) if costo >= 0 else (None, ESTADO_SIN_COSTO)


def calcular_inteligencia_productos(
    *,
    fecha_inicio: date,
    fecha_fin: date,
    ventas_producto_rows: Iterable[Mapping[str, Any]],
    catalogo_disponible_rows: Iterable[Mapping[str, Any]] = (),
    costos_receta_rows: Iterable[Mapping[str, Any]] = (),
    ticket_lineas_rows: Iterable[Mapping[str, Any]] = (),
    top_n: int = 19,
    min_soporte_tickets: int = 2,
    min_lift: float = 1.0,
    factor_popularidad_kasavana: float = 0.70,
) -> Dict[str, Any]:
    """Ejecuta el paquete completo de Inteligencia de Productos (Frente B)."""
    if fecha_fin < fecha_inicio:
        raise ValueError("fecha_fin no puede ser menor a fecha_inicio")
    if top_n < 1 or top_n > 200:
        raise ValueError("top_n debe estar entre 1 y 200")
    if not (0.10 <= factor_popularidad_kasavana <= 1.0):
        raise ValueError("factor_popularidad_kasavana debe estar entre 0.10 y 1.0")

    costos_map: Dict[str, Dict[str, Any]] = {}
    for crow in costos_receta_rows:
        k = _producto_key(crow)
        if not k:
            continue
        costos_map[k] = {
            "costo_unitario": crow.get("costo_unitario", crow.get("costo_receta")),
            "fecha_vigencia": crow.get("fecha_vigencia"),
            "receta_id": crow.get("receta_id"),
            "vigente_desde": crow.get("vigente_desde"),
            "vigente_hasta": crow.get("vigente_hasta"),
            "fuente_certificada": crow.get("fuente_certificada"),
        }

    agregados: Dict[str, Dict[str, Any]] = {}
    excluidos = {"CANCELADO_ORIGEN": 0, "ANTICIPO_FINANCIERO": 0, "CAVA_FINANCIERA": 0}
    monto_excluido = 0.0
    lineas_sin_producto_id = 0

    for row in ventas_producto_rows:
        excluida, motivo = es_partida_excluida_venta_producto(row)
        importe = _to_float(row.get("ventas_total", row.get("importe_con_iva", row.get("importe", 0.0))))
        if excluida:
            excluidos[motivo or "CANCELADO_ORIGEN"] = excluidos.get(motivo or "CANCELADO_ORIGEN", 0) + 1
            monto_excluido += importe
            continue

        cantidad = _to_float(row.get("cantidad", row.get("unidades", 0.0)))
        if cantidad <= 0 and importe <= 0:
            continue

        k = _producto_key(row)
        if not k:
            lineas_sin_producto_id += 1
            continue
        acc = agregados.get(k)
        if acc is None:
            acc = {
                "producto_id": k,
                "nombre_producto": str(row.get("nombre_producto") or k).strip(),
                "familia": str(row.get("familia") or "SIN_FAMILIA").strip(),
                "subfamilia": str(row.get("subfamilia") or "SIN_SUBFAMILIA").strip(),
                "categoria": str(row.get("categoria") or row.get("grupo_comercial") or "SIN_CATEGORIA").strip(),
                "es_alcoholico": bool(row.get("es_alcoholico", False)),
                "ventas_total": 0.0,
                "ventas_netas": 0.0,
                "base_fiscal_completa": True,
                "cantidad": 0.0,
                "descuento_total": 0.0,
                "costo_row": row.get("costo_receta", row.get("costo_unitario")),
                "unidades_con_venta": set(),
            }
            agregados[k] = acc
        acc["ventas_total"] += importe
        neto = row.get("ventas_sin_iva")
        if neto is None or neto == "":
            acc["base_fiscal_completa"] = False
        else:
            acc["ventas_netas"] += _to_float(neto)
        acc["cantidad"] += cantidad
        acc["descuento_total"] += _to_float(row.get("descuento", 0.0))
        if row.get("unidad_codigo"):
            acc["unidades_con_venta"].add(str(row["unidad_codigo"]).strip().upper())

    ventas_totales_efectivas = sum(p["ventas_total"] for p in agregados.values())
    fiscal_incompleta = any(not x["base_fiscal_completa"] for x in agregados.values())
    ventas_netas_evaluables = sum(x["ventas_netas"] for x in agregados.values() if x["base_fiscal_completa"])
    unidades_totales_vendidas = sum(p["cantidad"] for p in agregados.values())

    # Enriquecimiento de rentabilidad y preparación para Ingeniería de Menú
    productos_enriquecidos: List[Dict[str, Any]] = []
    evaluables_menu: List[Dict[str, Any]] = []
    costo_total_conocido = 0.0
    ventas_con_costo = 0.0
    margen_contribucion_total = 0.0

    for k, acc in agregados.items():
        ventas = _r2(acc["ventas_total"])
        cant = _r2(acc["cantidad"])
        precio_prom = _r2(ventas / cant) if cant > 0 else 0.0
        participacion_ventas_pct = _r2((ventas / ventas_totales_efectivas) * 100.0) if ventas_totales_efectivas > 0 else 0.0
        mix_unidades_pct = _r2((cant / unidades_totales_vendidas) * 100.0) if unidades_totales_vendidas > 0 else 0.0

        costo_unit, estado_costo = _resolver_costo_unitario(
            k, acc["costo_row"], costos_map, fecha_inicio, fecha_fin
        )
        netas = _r2(acc["ventas_netas"]) if acc["base_fiscal_completa"] else None
        if costo_unit is not None and netas is not None:
            costo_tot = _r2(costo_unit * cant)
            margen_unit = _r2(netas / cant - costo_unit) if cant > 0 else None
            margen_tot = _r2(netas - costo_tot)
            margen_pct = _r2(margen_tot / netas * 100.0) if netas > 0 else None
            food_cost_pct = _r2(costo_tot / netas * 100.0) if netas > 0 else None
            costo_total_conocido += costo_tot
            ventas_con_costo += netas
            margen_contribucion_total += margen_tot
        else:
            costo_tot = margen_unit = margen_tot = margen_pct = food_cost_pct = None

        item = {
            "producto_id": acc["producto_id"],
            "nombre_producto": acc["nombre_producto"],
            "familia": acc["familia"],
            "subfamilia": acc["subfamilia"],
            "categoria": acc["categoria"],
            "es_alcoholico": acc["es_alcoholico"],
            "ventas_total": ventas,
            "cantidad": cant,
            "precio_promedio_con_iva": precio_prom,
            "ventas_sin_iva": netas,
            "estado_margen": "EVALUABLE" if margen_tot is not None else ("SIN_COSTO_TEMPORAL_ACREDITADO" if costo_unit is None else "SIN_BASE_FISCAL_CANONICA"),
            "descuento_total": _r2(acc["descuento_total"]),
            "participacion_ventas_pct": participacion_ventas_pct,
            "mix_unidades_pct": mix_unidades_pct,
            "estado_costo": estado_costo,
            "costo_unitario_receta": costo_unit,
            "costo_total_receta": costo_tot,
            "margen_unitario": margen_unit,
            "margen_contribucion_total": margen_tot,
            "margen_pct": margen_pct,
            "costo_venta_pct": food_cost_pct,
            "cuadrante_menu": CUADRANTE_SIN_COSTO,
            "unidades_con_venta": sorted(acc["unidades_con_venta"]),
        }
        productos_enriquecidos.append(item)
        if margen_tot is not None and cant > 0:
            evaluables_menu.append(item)

    # 1. Top 19 (ordenado determinísticamente por ventas_total desc, cantidad desc, producto_id asc)
    productos_ordenados = sorted(
        productos_enriquecidos,
        key=lambda x: (-x["ventas_total"], -x["cantidad"], x["producto_id"]),
    )
    top_19 = []
    acumulado_top_ventas = 0.0
    for idx, prod in enumerate(productos_ordenados[:top_n], start=1):
        acumulado_top_ventas += prod["ventas_total"]
        top_19.append({**prod, "ranking": idx})

    # 2. Ingeniería de Menú (Kasavana & Smith) exclusivamente sobre productos con costo vigente
    n_eval = len(evaluables_menu)
    cant_eval_total = sum(p["cantidad"] for p in evaluables_menu)
    margen_eval_total = sum(p["margen_contribucion_total"] or 0.0 for p in evaluables_menu)
    umbral_mix_pct = _r2((100.0 / n_eval) * factor_popularidad_kasavana) if n_eval > 0 else 0.0
    umbral_margen_unitario = _r2(margen_eval_total / cant_eval_total) if cant_eval_total > 0 else 0.0

    conteo_cuadrantes = {
        CUADRANTE_ESTRELLA: 0,
        CUADRANTE_CABALLO: 0,
        CUADRANTE_ROMPECABEZAS: 0,
        CUADRANTE_PERRO: 0,
        CUADRANTE_SIN_COSTO: 0,
    }
    for prod in productos_enriquecidos:
        if prod["margen_unitario"] is None or cant_eval_total <= 0:
            prod["cuadrante_menu"] = CUADRANTE_SIN_COSTO
            conteo_cuadrantes[CUADRANTE_SIN_COSTO] += 1
            continue
        mix_eval_pct = (prod["cantidad"] / cant_eval_total) * 100.0
        alta_pop = mix_eval_pct >= umbral_mix_pct
        alta_rent = (prod["margen_unitario"] or 0.0) >= umbral_margen_unitario
        if alta_pop and alta_rent:
            cuad = CUADRANTE_ESTRELLA
        elif alta_pop and not alta_rent:
            cuad = CUADRANTE_CABALLO
        elif not alta_pop and alta_rent:
            cuad = CUADRANTE_ROMPECABEZAS
        else:
            cuad = CUADRANTE_PERRO
        prod["cuadrante_menu"] = cuad
        conteo_cuadrantes[cuad] += 1

    # Actualizar cuadrante en top_19
    cuad_by_id = {p["producto_id"]: p["cuadrante_menu"] for p in productos_enriquecidos}
    for item in top_19:
        item["cuadrante_menu"] = cuad_by_id.get(item["producto_id"], CUADRANTE_SIN_COSTO)

    # 3. Ventas cero con disponibilidad confirmada en catálogo
    vendidos_ids = set(agregados.keys())
    ventas_cero: List[Dict[str, Any]] = []
    inactivos_excluidos = 0
    for cat in catalogo_disponible_rows:
        disponible = _flag(cat.get("disponible", cat.get("activo")))
        if not disponible:
            inactivos_excluidos += 1
            continue
        k = _producto_key(cat)
        if not k or k in vendidos_ids:
            continue
        ventas_cero.append({
            "producto_id": k,
            "nombre_producto": str(cat.get("nombre_producto") or k).strip(),
            "familia": str(cat.get("familia") or "SIN_FAMILIA").strip(),
            "subfamilia": str(cat.get("subfamilia") or "SIN_SUBFAMILIA").strip(),
            "precio_venta_catalogo": _r2(_to_float(cat.get("precio_venta"), 0.0)) if cat.get("precio_venta") is not None else None,
            "disponible_catalogo": True,
            "estado": "DISPONIBLE_SIN_VENTA",
        })
    ventas_cero.sort(key=lambda x: (x["familia"], x["nombre_producto"], x["producto_id"]))

    # 4. Mix de ventas por familia y categoría
    mix_familia_acc: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"ventas_total": 0.0, "cantidad": 0.0, "productos": 0})
    mix_categoria_acc: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"ventas_total": 0.0, "cantidad": 0.0, "productos": 0})
    ventas_alcohol = 0.0
    ventas_no_alcohol = 0.0
    for prod in productos_enriquecidos:
        fam = mix_familia_acc[prod["familia"]]
        fam["ventas_total"] += prod["ventas_total"]
        fam["cantidad"] += prod["cantidad"]
        fam["productos"] += 1

        cat = mix_categoria_acc[prod["categoria"]]
        cat["ventas_total"] += prod["ventas_total"]
        cat["cantidad"] += prod["cantidad"]
        cat["productos"] += 1

        if prod["es_alcoholico"]:
            ventas_alcohol += prod["ventas_total"]
        else:
            ventas_no_alcohol += prod["ventas_total"]

    mix_por_familia = sorted(
        [
            {
                "familia": fam,
                "ventas_total": _r2(v["ventas_total"]),
                "cantidad": _r2(v["cantidad"]),
                "productos_activos": v["productos"],
                "participacion_ventas_pct": _r2((v["ventas_total"] / ventas_totales_efectivas) * 100.0)
                if ventas_totales_efectivas > 0
                else 0.0,
            }
            for fam, v in mix_familia_acc.items()
        ],
        key=lambda x: (-x["ventas_total"], x["familia"]),
    )
    mix_por_categoria = sorted(
        [
            {
                "categoria": cat,
                "ventas_total": _r2(v["ventas_total"]),
                "cantidad": _r2(v["cantidad"]),
                "productos_activos": v["productos"],
                "participacion_ventas_pct": _r2((v["ventas_total"] / ventas_totales_efectivas) * 100.0)
                if ventas_totales_efectivas > 0
                else 0.0,
            }
            for cat, v in mix_categoria_acc.items()
        ],
        key=lambda x: (-x["ventas_total"], x["categoria"]),
    )

    # 5. Afinidad por ticket (Market Basket: soporte, confianza, lift)
    tickets_basket: Dict[str, set[str]] = defaultdict(set)
    nombres_por_id: Dict[str, str] = {p["producto_id"]: p["nombre_producto"] for p in productos_enriquecidos}
    for trow in ticket_lineas_rows:
        excluida, _ = es_partida_excluida_venta_producto(trow)
        if excluida:
            continue
        tid = _ticket_key(trow)
        pid = _producto_key(trow)
        if not tid or not pid:
            continue
        tickets_basket[tid].add(pid)
        if pid not in nombres_por_id and trow.get("nombre_producto"):
            nombres_por_id[pid] = str(trow["nombre_producto"]).strip()

    total_tickets_basket = len(tickets_basket)
    freq_item: Dict[str, int] = defaultdict(int)
    freq_pair: Dict[tuple[str, str], int] = defaultdict(int)
    for items in tickets_basket.values():
        sorted_items = sorted(items)
        for p in sorted_items:
            freq_item[p] += 1
        for a, b in combinations(sorted_items, 2):
            freq_pair[(a, b)] += 1

    pares_afinidad: List[Dict[str, Any]] = []
    if total_tickets_basket > 0:
        for (a, b), count_ab in freq_pair.items():
            if count_ab < max(1, min_soporte_tickets):
                continue
            soporte = count_ab / total_tickets_basket
            p_a = freq_item[a] / total_tickets_basket
            p_b = freq_item[b] / total_tickets_basket
            conf_ab = count_ab / freq_item[a] if freq_item[a] > 0 else 0.0
            conf_ba = count_ab / freq_item[b] if freq_item[b] > 0 else 0.0
            lift = soporte / (p_a * p_b) if (p_a * p_b) > 0 else 0.0
            if lift < min_lift:
                continue
            pares_afinidad.append({
                "producto_a_id": a,
                "producto_a_nombre": nombres_por_id.get(a, a),
                "producto_b_id": b,
                "producto_b_nombre": nombres_por_id.get(b, b),
                "tickets_conjuntos": count_ab,
                "soporte": _r4(soporte),
                "confianza_a_hacia_b": _r4(conf_ab),
                "confianza_b_hacia_a": _r4(conf_ba),
                "lift": _r4(lift),
            })
    pares_afinidad.sort(key=lambda x: (-x["lift"], -x["tickets_conjuntos"], x["producto_a_id"], x["producto_b_id"]))

    cobertura_costo_pct = (_r2(ventas_con_costo / ventas_netas_evaluables * 100.0) if ventas_netas_evaluables > 0 and not fiscal_incompleta else None)
    margen_global_evaluable_pct = _r2((margen_contribucion_total / ventas_con_costo) * 100.0) if ventas_con_costo > 0 else None

    return {
        "schema": "edarsahub.comercial.inteligencia-productos.frente-b.v1",
        "evidencia_base": "SEM-REQUEST-E459F95911B527C4D51A8F3E",
        "periodo": {
            "fecha_inicio": fecha_inicio.isoformat(),
            "fecha_fin": fecha_fin.isoformat(),
        },
        "resumen": {
            "ventas_efectivas_con_iva": _r2(ventas_totales_efectivas),
            "unidades_vendidas": _r2(unidades_totales_vendidas),
            "productos_con_venta": len(productos_enriquecidos),
            "productos_ventas_cero_disponibles": len(ventas_cero),
            "productos_inactivos_excluidos_cero": inactivos_excluidos,
            "concentracion_top_n_pct": _r2((acumulado_top_ventas / ventas_totales_efectivas) * 100.0)
            if ventas_totales_efectivas > 0
            else 0.0,
            "top_n": top_n,
            "exclusiones_no_venta": excluidos,
            "monto_excluido_no_venta": _r2(monto_excluido),
            "lineas_sin_producto_id": lineas_sin_producto_id,
            "conciliacion_financiera": "PENDIENTE_VALIDACION_ORIGEN",
        },
        "top_19": top_19,
        "ventas_cero": ventas_cero,
        "mix": {
            "por_familia": mix_por_familia,
            "por_categoria": mix_por_categoria,
            "alcohol_vs_no_alcohol": {
                "ventas_alcohol": _r2(ventas_alcohol),
                "ventas_no_alcohol": _r2(ventas_no_alcohol),
                "participacion_alcohol_pct": _r2((ventas_alcohol / ventas_totales_efectivas) * 100.0)
                if ventas_totales_efectivas > 0
                else 0.0,
            },
        },
        "rentabilidad": {
            "ventas_con_costo_receta": _r2(ventas_con_costo),
            "costo_receta_total": _r2(costo_total_conocido),
            "margen_contribucion_total": _r2(margen_contribucion_total),
            "margen_promedio_evaluable_pct": margen_global_evaluable_pct,
            "cobertura_costo_ventas_pct": cobertura_costo_pct,
            "productos_con_costo_vigente": n_eval,
            "productos_sin_costo_receta": len(productos_enriquecidos) - n_eval,
            "rentabilidad_completa": not fiscal_incompleta and n_eval == len(productos_enriquecidos),
        },
        "ingenieria_menu": {
            "metodologia": "KASAVANA_SMITH",
            "factor_popularidad": factor_popularidad_kasavana,
            "umbral_mix_pct": umbral_mix_pct,
            "umbral_margen_unitario": umbral_margen_unitario,
            "conteo_cuadrantes": conteo_cuadrantes,
            "productos": productos_ordenados,
        },
        "afinidad": {
            "tickets_evaluados": total_tickets_basket,
            "min_soporte_tickets": min_soporte_tickets,
            "min_lift": min_lift,
            "pares": pares_afinidad[:50],
        },
    }
