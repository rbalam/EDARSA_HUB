"""Motor de Homologación POS (Macrolote C) y KPIs de Control Operativo (Macrolote B).

Lógica pura determinista (sin dependencias SQL ni HTTP):
- Unifica ``SOFTRESTAURANT``, ``MPRO`` y ``TOAST_POS`` en un único contrato
  canónico ``EventoControlOperativo`` para los 7 KPIs operativos:
  1. ``cortesias``
  2. ``descuentos`` (excluyendo cortesías 100% — cero doble conteo)
  3. ``cancelaciones_productos``
  4. ``cancelaciones_cuentas``
  5. ``reaperturas``
  6. ``devoluciones``
  7. ``modificaciones_precio``
- Trazabilidad completa por ticket, usuario operador, autorizador (sin inventar
  usuarios cuando el POS fuente no lo captura), sucursal/unidad, motivo e
  impacto económico en MXN.
- Matriz de cobertura explícita por motor POS (``SOFTRESTAURANT``, ``MPRO``,
  ``TOAST_POS``).
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

KPI_CODES = (
    "cortesias",
    "descuentos",
    "cancelaciones_productos",
    "cancelaciones_cuentas",
    "reaperturas",
    "devoluciones",
    "modificaciones_precio",
)

KPI_LABELS = {
    "cortesias": "Cortesías",
    "descuentos": "Descuentos",
    "cancelaciones_productos": "Cancelaciones de Productos",
    "cancelaciones_cuentas": "Cancelaciones de Cuentas",
    "reaperturas": "Reaperturas / Reimpresiones",
    "devoluciones": "Devoluciones",
    "modificaciones_precio": "Modificaciones de Precio",
}

_CORTESIA_RE = re.compile(r"(cortes[ií]a|100\s*%|comp\b|invitaci[oó]n)", re.IGNORECASE)
_DEVOLUCION_RE = re.compile(r"(devol|refund|nota\s*de\s*cr[eé]dito|bonif)", re.IGNORECASE)
_PRECIO_MOD_RE = re.compile(r"(cambio\s*precio|modif.*precio|precio\s*manual|override)", re.IGNORECASE)


def _r2(val: Any) -> float:
    try:
        return round(float(val or 0.0), 2)
    except (TypeError, ValueError):
        return 0.0


def _clean_text(val: Any) -> str:
    return str(val or "").strip()


def normalizar_sistema_origen(raw: Any) -> str:
    txt = _clean_text(raw).upper()
    if "TOAST" in txt:
        return "TOAST_POS"
    if "MPRO" in txt or "MANAGEMENT" in txt:
        return "MPRO"
    if "SOFT" in txt or "SR" == txt:
        return "SOFTRESTAURANT"
    return txt or "DESCONOCIDO"


def _motivo_o_default(*candidatos: Any) -> str:
    for c in candidatos:
        t = _clean_text(c)
        if t:
            return t
    return "SIN_MOTIVO_CAPTURADO"


def _autorizador_o_default(*candidatos: Any) -> str:
    for c in candidatos:
        t = _clean_text(c)
        if t:
            return t
    return "NO_DISPONIBLE_EN_FUENTE"


def _operador_o_default(*candidatos: Any) -> str:
    for c in candidatos:
        t = _clean_text(c)
        if t:
            return t
    return "NO_DISPONIBLE_EN_FUENTE"


def _es_cortesia_fila(row: Mapping[str, Any]) -> bool:
    if bool(row.get("cancelado_origen")):
        return False
    desc_pct = _r2(row.get("descuento_pct"))
    bruto = _r2(row.get("importe_bruto"))
    neto = _r2(row.get("importe_neto"))
    tipo_desc = _clean_text(row.get("tipo_descuento_descripcion"))
    if desc_pct >= 99.9:
        return True
    if bruto > 0 and neto <= 0.01 and (_r2(row.get("descuento")) > 0 or bool(_CORTESIA_RE.search(tipo_desc))):
        return True
    if bruto > 0 and neto == 0 and desc_pct == 0 and _r2(row.get("descuento")) == 0:
        return True
    if tipo_desc and _CORTESIA_RE.search(tipo_desc) and (neto <= 0.01 or desc_pct >= 99.0):
        return True
    return False


def homologar_filas_detalle_pos(
    rows: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    """Homologa filas de ``dbo.Comercial_Inteligencia_VentasDetalleProducto`` (SoftRestaurant y MPRO)."""
    # Agrupar por ticket para distinguir cancelación de cuenta vs cancelación de producto
    ticket_stats: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for row in rows:
        cod = _clean_text(row.get("unidad_negocio_id") or row.get("unidad_codigo")).upper()
        fecha = _clean_text(row.get("fecha_operacion"))[:10]
        ticket = _clean_text(row.get("numero_ticket") or row.get("id_transaccion"))
        tkey = (cod, fecha, ticket)
        st = ticket_stats.setdefault(
            tkey,
            {
                "total_rows": 0,
                "canceled_rows": 0,
                "has_ticket_baja": False,
                "impresiones_max": 0,
                "reapertura_emitted": False,
                "cancel_cuenta_emitted": False,
                "cancel_cuenta_monto": 0.0,
                "sample_row": row,
            },
        )
        st["total_rows"] += 1
        is_cancel = bool(row.get("cancelado_origen")) or _clean_text(row.get("estado_origen")).upper() in {
            "CA",
            "CANCELADO",
            "VOID",
            "VOIDED",
        }
        if is_cancel:
            st["canceled_rows"] += 1
            st["cancel_cuenta_monto"] = _r2(
                st["cancel_cuenta_monto"] + max(abs(_r2(row.get("importe_bruto"))), abs(_r2(row.get("importe_neto"))))
            )
        if _clean_text(row.get("ticket_oper_baja")) or _clean_text(row.get("ticket_fecha_baja")):
            st["has_ticket_baja"] = True
        try:
            imp = int(row.get("ticket_impresiones") or 0)
        except (TypeError, ValueError):
            imp = 0
        if imp > st["impresiones_max"]:
            st["impresiones_max"] = imp

    eventos: List[Dict[str, Any]] = []
    idx = 0

    for row in rows:
        idx += 1
        sistema = normalizar_sistema_origen(row.get("sistema_origen"))
        cod = _clean_text(row.get("unidad_negocio_id") or row.get("unidad_codigo")).upper()
        nombre_u = _clean_text(row.get("unidad_negocio_nombre")) or cod
        sucursal_id = _clean_text(row.get("sucursal_id"))
        fecha_op = _clean_text(row.get("fecha_operacion"))[:10]
        fecha_hora = _clean_text(row.get("fecha_hora") or row.get("ticket_fecha") or fecha_op)
        ticket = _clean_text(row.get("numero_ticket") or row.get("id_transaccion"))
        id_tx = _clean_text(row.get("id_transaccion"))
        folio = _clean_text(row.get("folio_origen") or ticket)
        producto = _clean_text(row.get("producto_nombre") or row.get("producto_codigo_fuente")) or "Cuenta completa"
        cantidad = _r2(row.get("cantidad"))
        precio_u = _r2(row.get("precio_unitario"))
        bruto = _r2(row.get("importe_bruto"))
        neto = _r2(row.get("importe_neto"))
        descuento = _r2(row.get("descuento"))
        estado_origen = _clean_text(row.get("estado_origen")).upper()
        tkey = (cod, fecha_op, ticket)
        st = ticket_stats[tkey]

        operador = _operador_o_default(row.get("vendedor_nombre"), row.get("vendedor_id"))
        base_common = {
            "sistema_origen": sistema,
            "unidad_negocio_codigo": cod,
            "unidad_negocio_nombre": nombre_u,
            "sucursal_id": sucursal_id,
            "fecha_operacion": fecha_op,
            "fecha_hora": fecha_hora,
            "numero_ticket": ticket,
            "id_transaccion": id_tx,
            "folio_origen": folio,
            "usuario_operador": operador,
            "estado_origen": estado_origen,
            "fuente_tabla": "dbo.Comercial_Inteligencia_VentasDetalleProducto",
        }

        is_cancel = bool(row.get("cancelado_origen")) or estado_origen in {"CA", "CANCELADO", "VOID", "VOIDED"}
        cuenta_completamente_cancelada = is_cancel and (
            st["has_ticket_baja"] or (st["canceled_rows"] == st["total_rows"] and st["total_rows"] > 0)
        )

        # 1. Cancelación de cuenta vs Cancelación de producto
        if cuenta_completamente_cancelada:
            if not st["cancel_cuenta_emitted"]:
                st["cancel_cuenta_emitted"] = True
                monto_cuenta = max(abs(_r2(row.get("ticket_total"))), st["cancel_cuenta_monto"])
                eventos.append({
                    **base_common,
                    "evento_id": f"{sistema}-CANC-CTA-{cod}-{ticket}-{idx}",
                    "tipo_kpi": "cancelaciones_cuentas",
                    "subtipo_fuente": "TICKET_CANCELADO",
                    "producto_nombre": f"Cuenta completa ({st['canceled_rows']} partidas)",
                    "cantidad": float(st["canceled_rows"]),
                    "usuario_autorizador": _autorizador_o_default(
                        row.get("ticket_oper_baja"),
                        row.get("partida_oper_baja"),
                        row.get("ticket_oper_ult_modif"),
                    ),
                    "motivo": _motivo_o_default(
                        row.get("partida_comentario_cancelacion"),
                        row.get("ticket_comentario"),
                    ),
                    "impacto_economico": _r2(monto_cuenta),
                })
        elif is_cancel:
            monto_prod = max(abs(bruto), abs(neto), abs(_r2(cantidad * precio_u)))
            eventos.append({
                **base_common,
                "evento_id": f"{sistema}-CANC-PROD-{cod}-{ticket}-{idx}",
                "tipo_kpi": "cancelaciones_productos",
                "subtipo_fuente": "PARTIDA_CANCELADA",
                "producto_nombre": producto,
                "cantidad": abs(cantidad) or 1.0,
                "usuario_autorizador": _autorizador_o_default(
                    row.get("partida_oper_baja"),
                    row.get("ticket_oper_baja"),
                    row.get("ticket_oper_ult_modif"),
                ),
                "motivo": _motivo_o_default(
                    row.get("partida_comentario_cancelacion"),
                    row.get("partida_comentario"),
                    row.get("ticket_comentario"),
                ),
                "impacto_economico": _r2(monto_prod),
            })

        # 2. Cortesías (100%) vs Descuentos (excluyentes — cero doble conteo)
        if not is_cancel:
            if _es_cortesia_fila(row):
                impacto_cort = max(abs(descuento), abs(bruto), abs(_r2(cantidad * precio_u)))
                eventos.append({
                    **base_common,
                    "evento_id": f"{sistema}-CORT-{cod}-{ticket}-{idx}",
                    "tipo_kpi": "cortesias",
                    "subtipo_fuente": "CORTESIA_100_PCT",
                    "producto_nombre": producto,
                    "cantidad": abs(cantidad) or 1.0,
                    "usuario_autorizador": _autorizador_o_default(
                        row.get("ticket_oper_ult_modif"),
                        row.get("partida_oper_baja"),
                    ),
                    "motivo": _motivo_o_default(
                        row.get("tipo_descuento_descripcion"),
                        row.get("partida_comentario_descuento"),
                        row.get("ticket_comentario_descuento"),
                        row.get("partida_comentario"),
                    ),
                    "impacto_economico": _r2(impacto_cort),
                })
            elif descuento > 0 or _r2(row.get("descuento_pct")) > 0:
                impacto_desc = descuento if descuento > 0 else _r2(abs(bruto) - abs(neto))
                if impacto_desc > 0:
                    eventos.append({
                        **base_common,
                        "evento_id": f"{sistema}-DESC-{cod}-{ticket}-{idx}",
                        "tipo_kpi": "descuentos",
                        "subtipo_fuente": "DESCUENTO_PARTIDA",
                        "producto_nombre": producto,
                        "cantidad": abs(cantidad) or 1.0,
                        "usuario_autorizador": _autorizador_o_default(
                            row.get("ticket_oper_ult_modif"),
                        ),
                        "motivo": _motivo_o_default(
                            row.get("tipo_descuento_descripcion"),
                            row.get("partida_comentario_descuento"),
                            row.get("ticket_comentario_descuento"),
                        ),
                        "impacto_economico": _r2(impacto_desc),
                    })

        # 3. Devoluciones (cantidades o importes negativos no cancelados o estado devolución)
        if not is_cancel and (cantidad < 0 or neto < 0 or bool(_DEVOLUCION_RE.search(estado_origen))):
            impacto_dev = max(abs(neto), abs(bruto), abs(_r2(cantidad * precio_u)))
            eventos.append({
                **base_common,
                "evento_id": f"{sistema}-DEV-{cod}-{ticket}-{idx}",
                "tipo_kpi": "devoluciones",
                "subtipo_fuente": "DEVOLUCION_PARTIDA",
                "producto_nombre": producto,
                "cantidad": abs(cantidad) or 1.0,
                "usuario_autorizador": _autorizador_o_default(
                    row.get("ticket_oper_ult_modif"),
                    row.get("partida_oper_baja"),
                ),
                "motivo": _motivo_o_default(
                    row.get("partida_comentario"),
                    row.get("ticket_comentario"),
                    estado_origen,
                ),
                "impacto_economico": _r2(impacto_dev),
            })

        # 4. Modificaciones de precio (diferencia vs precio_lista o discrepancia bruto vs cant*precio_u > $0.05)
        if not is_cancel and cantidad > 0:
            precio_ref = _r2(row.get("precio_lista"))
            esperado = _r2(cantidad * precio_ref) if precio_ref > 0 else _r2(cantidad * precio_u)
            diff_precio = _r2(esperado - bruto) if precio_ref > 0 else _r2(abs(esperado - bruto))
            comentario_p = _clean_text(row.get("partida_comentario"))
            es_mod_precio = (
                (precio_ref > 0 and abs(precio_ref - precio_u) > 0.05)
                or (precio_u > 0 and bruto > 0 and abs(_r2(cantidad * precio_u) - bruto) > 0.05 and descuento == 0)
                or bool(_PRECIO_MOD_RE.search(comentario_p))
            )
            if es_mod_precio:
                eventos.append({
                    **base_common,
                    "evento_id": f"{sistema}-PREC-{cod}-{ticket}-{idx}",
                    "tipo_kpi": "modificaciones_precio",
                    "subtipo_fuente": "PRECIO_MODIFICADO_DETALLE",
                    "producto_nombre": producto,
                    "cantidad": cantidad,
                    "usuario_autorizador": _autorizador_o_default(row.get("ticket_oper_ult_modif")),
                    "motivo": _motivo_o_default(
                        comentario_p,
                        row.get("ticket_comentario"),
                        "VARIACION_PRECIO_UNITARIO_VS_BRUTO",
                    ),
                    "impacto_economico": _r2(abs(diff_precio)),
                })

        # 5. Reaperturas / Reimpresiones (1 evento por ticket)
        if not st["reapertura_emitted"]:
            impresiones = st["impresiones_max"]
            oper_mod = _clean_text(row.get("ticket_oper_ult_modif"))
            cierre_ts = _clean_text(row.get("ticket_fecha_cierre"))
            if impresiones > 1:
                st["reapertura_emitted"] = True
                eventos.append({
                    **base_common,
                    "evento_id": f"{sistema}-REAP-{cod}-{ticket}",
                    "tipo_kpi": "reaperturas",
                    "subtipo_fuente": "REIMPRESION_CUENTA",
                    "producto_nombre": f"Ticket #{ticket} ({impresiones} impresiones)",
                    "cantidad": float(impresiones - 1),
                    "usuario_autorizador": _autorizador_o_default(oper_mod),
                    "motivo": _motivo_o_default(
                        row.get("ticket_comentario"),
                        f"Cuenta impresa {impresiones} veces",
                    ),
                    "impacto_economico": _r2(abs(_r2(row.get("ticket_total"))) or abs(neto)),
                })
            elif oper_mod and cierre_ts and not is_cancel and sistema == "MPRO":
                st["reapertura_emitted"] = True
                eventos.append({
                    **base_common,
                    "evento_id": f"{sistema}-REAP-MOD-{cod}-{ticket}",
                    "tipo_kpi": "reaperturas",
                    "subtipo_fuente": "MODIFICACION_POST_CIERRE",
                    "producto_nombre": f"Ticket #{ticket} modificado post-cierre",
                    "cantidad": 1.0,
                    "usuario_autorizador": oper_mod,
                    "motivo": _motivo_o_default(row.get("ticket_comentario"), "MODIFICACION_POST_CIERRE"),
                    "impacto_economico": _r2(abs(_r2(row.get("ticket_total"))) or abs(neto)),
                })

    return eventos


def homologar_ordenes_toast_sync_sales(
    rows: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    """Homologa órdenes de ``dbo.Sync_Sales`` (Toast POS) al contrato canónico."""
    eventos: List[Dict[str, Any]] = []
    for idx, row in enumerate(rows, start=1):
        cod = _clean_text(row.get("UnidadNegocio") or row.get("branch")).upper()
        nombre_u = _clean_text(row.get("unidad_negocio_nombre")) or cod
        ticket = _clean_text(row.get("NumeroTicket") or row.get("IdTransaccion") or row.get("id"))
        id_tx = _clean_text(row.get("IdTransaccion") or row.get("id"))
        fecha_hora = _clean_text(row.get("FechaHora") or row.get("created_at"))
        fecha_op = fecha_hora[:10]
        status = _clean_text(row.get("status")).upper()
        total = _r2(row.get("MontoTotal") if row.get("MontoTotal") is not None else row.get("total"))

        raw_items = row.get("items")
        parsed: Any = None
        if isinstance(raw_items, str) and raw_items.strip():
            try:
                parsed = json.loads(raw_items)
            except ValueError:
                parsed = None
        elif isinstance(raw_items, (dict, list)):
            parsed = raw_items

        meta = parsed if isinstance(parsed, dict) else {}
        items_list = meta.get("items") if isinstance(meta.get("items"), list) else (parsed if isinstance(parsed, list) else [])
        operador = _operador_o_default(meta.get("server_name"), row.get("server_name"))
        autorizador = _autorizador_o_default(meta.get("approved_by"), meta.get("manager_name"))

        base = {
            "sistema_origen": "TOAST_POS",
            "unidad_negocio_codigo": cod,
            "unidad_negocio_nombre": nombre_u,
            "sucursal_id": _clean_text(row.get("branch")),
            "fecha_operacion": fecha_op,
            "fecha_hora": fecha_hora,
            "numero_ticket": ticket,
            "id_transaccion": id_tx,
            "folio_origen": ticket,
            "usuario_operador": operador,
            "estado_origen": status,
            "fuente_tabla": "dbo.Sync_Sales",
        }

        if status == "VOIDED" or bool(meta.get("is_voided")):
            eventos.append({
                **base,
                "evento_id": f"TOAST-CANC-CTA-{cod}-{ticket}-{idx}",
                "tipo_kpi": "cancelaciones_cuentas",
                "subtipo_fuente": "TOAST_VOIDED_ORDER",
                "producto_nombre": "Orden Toast anulada",
                "cantidad": float(len(items_list) or 1),
                "usuario_autorizador": autorizador,
                "motivo": _motivo_o_default(meta.get("void_reason"), "TOAST_VOIDED"),
                "impacto_economico": max(abs(total), abs(_r2(meta.get("ventas_total_con_iva")))),
            })

        monto_dev = _r2(meta.get("monto_devuelto_total"))
        if status in {"REFUNDED", "PARTIALLY_REFUNDED"} or bool(meta.get("is_refunded")) or monto_dev > 0:
            eventos.append({
                **base,
                "evento_id": f"TOAST-DEV-{cod}-{ticket}-{idx}",
                "tipo_kpi": "devoluciones",
                "subtipo_fuente": f"TOAST_{status or 'REFUNDED'}",
                "producto_nombre": "Devolución orden Toast",
                "cantidad": 1.0,
                "usuario_autorizador": autorizador,
                "motivo": _motivo_o_default(meta.get("refund_reason"), status or "REFUNDED"),
                "impacto_economico": monto_dev if monto_dev > 0 else abs(total),
            })

        if status == "MODIFIED":
            eventos.append({
                **base,
                "evento_id": f"TOAST-REAP-{cod}-{ticket}-{idx}",
                "tipo_kpi": "reaperturas",
                "subtipo_fuente": "TOAST_MODIFIED",
                "producto_nombre": f"Orden Toast #{ticket} modificada",
                "cantidad": 1.0,
                "usuario_autorizador": autorizador,
                "motivo": _motivo_o_default(meta.get("modify_reason"), "TOAST_ORDER_MODIFIED"),
                "impacto_economico": abs(total),
            })

        desc_total = _r2(meta.get("descuentos_total"))
        cortesia_detectada_en_items = False
        for i_idx, it in enumerate(items_list, start=1):
            if not isinstance(it, Mapping):
                continue
            it_name = _clean_text(it.get("name") or it.get("producto_nombre") or f"Item {i_idx}")
            it_qty = abs(_r2(it.get("quantity") or it.get("cantidad") or 1.0))
            it_bruto = _r2(it.get("gross_amount") or it.get("importe_bruto") or it.get("price"))
            it_desc = _r2(it.get("discount_amount") or it.get("descuento"))
            it_orig_price = _r2(it.get("original_price") or it.get("precio_lista"))
            it_unit_price = _r2(it.get("unit_price") or it.get("precio_unitario"))
            if bool(it.get("is_voided")):
                eventos.append({
                    **base,
                    "evento_id": f"TOAST-CANC-PROD-{cod}-{ticket}-{idx}-{i_idx}",
                    "tipo_kpi": "cancelaciones_productos",
                    "subtipo_fuente": "TOAST_VOIDED_ITEM",
                    "producto_nombre": it_name,
                    "cantidad": it_qty,
                    "usuario_autorizador": _autorizador_o_default(it.get("voided_by"), autorizador),
                    "motivo": _motivo_o_default(it.get("void_reason"), "TOAST_VOIDED_ITEM"),
                    "impacto_economico": max(abs(it_bruto), abs(_r2(it_qty * it_unit_price))),
                })
            elif bool(it.get("is_comp")) or (it_bruto > 0 and it_desc >= it_bruto - 0.01):
                cortesia_detectada_en_items = True
                eventos.append({
                    **base,
                    "evento_id": f"TOAST-CORT-{cod}-{ticket}-{idx}-{i_idx}",
                    "tipo_kpi": "cortesias",
                    "subtipo_fuente": "TOAST_COMP_ITEM",
                    "producto_nombre": it_name,
                    "cantidad": it_qty,
                    "usuario_autorizador": _autorizador_o_default(it.get("approved_by"), autorizador),
                    "motivo": _motivo_o_default(it.get("discount_reason"), "TOAST_COMP"),
                    "impacto_economico": max(abs(it_desc), abs(it_bruto)),
                })
            if it_orig_price > 0 and it_unit_price > 0 and abs(it_orig_price - it_unit_price) > 0.05:
                eventos.append({
                    **base,
                    "evento_id": f"TOAST-PREC-{cod}-{ticket}-{idx}-{i_idx}",
                    "tipo_kpi": "modificaciones_precio",
                    "subtipo_fuente": "TOAST_PRICE_OVERRIDE",
                    "producto_nombre": it_name,
                    "cantidad": it_qty,
                    "usuario_autorizador": _autorizador_o_default(it.get("approved_by"), autorizador),
                    "motivo": _motivo_o_default(it.get("price_change_reason"), "TOAST_PRICE_OVERRIDE"),
                    "impacto_economico": _r2(abs(it_orig_price - it_unit_price) * it_qty),
                })

        if desc_total > 0 and not cortesia_detectada_en_items and status != "VOIDED":
            eventos.append({
                **base,
                "evento_id": f"TOAST-DESC-{cod}-{ticket}-{idx}",
                "tipo_kpi": "descuentos",
                "subtipo_fuente": "TOAST_ORDER_DISCOUNT",
                "producto_nombre": "Descuento orden Toast",
                "cantidad": 1.0,
                "usuario_autorizador": autorizador,
                "motivo": _motivo_o_default(meta.get("discount_reason"), "TOAST_DISCOUNT"),
                "impacto_economico": desc_total,
            })

    return eventos


def construir_matriz_homologacion_fuentes() -> List[Dict[str, Any]]:
    """Matriz transparente de cobertura de homologación POS (Macrolote C)."""
    return [
        {
            "sistema_origen": "SOFTRESTAURANT",
            "tabla_canonica": "dbo.Comercial_Inteligencia_VentasDetalleProducto",
            "cobertura_kpis": {
                "cortesias": "NATIVO_DETALLE",
                "descuentos": "NATIVO_COMPLETO",
                "cancelaciones_productos": "PARCIAL_DESDE_DETALLE",
                "cancelaciones_cuentas": "PARCIAL_DESDE_DETALLE",
                "reaperturas": "NATIVO_REIMPRESIONES",
                "devoluciones": "PARCIAL_DESDE_DETALLE",
                "modificaciones_precio": "PARCIAL_DESDE_DETALLE",
            },
            "notas": "Sincronización canónica actual incluye descuentos, cortesías 100%, tipo_descuento y ticket_impresiones; cancelaciones SR requieren incluir ch.cancelado=1 en ETL futuro para cobertura total.",
        },
        {
            "sistema_origen": "MPRO",
            "tabla_canonica": "dbo.Comercial_Inteligencia_VentasDetalleProducto",
            "cobertura_kpis": {
                "cortesias": "NATIVO_DETALLE",
                "descuentos": "NATIVO_COMPLETO",
                "cancelaciones_productos": "NATIVO_COMPLETO",
                "cancelaciones_cuentas": "NATIVO_COMPLETO",
                "reaperturas": "PARCIAL_POST_CIERRE",
                "devoluciones": "PARCIAL_DESDE_DETALLE",
                "modificaciones_precio": "PARCIAL_DESDE_DETALLE",
            },
            "notas": "Incluye estado_origen='CA', cancelado_origen, partida_comentario_cancelacion, partida_oper_baja, ticket_oper_baja y ticket_oper_ult_modif con aislamiento por sucursal en servidor compartido.",
        },
        {
            "sistema_origen": "TOAST_POS",
            "tabla_canonica": "dbo.Sync_Sales",
            "cobertura_kpis": {
                "cortesias": "LISTO_SYNC_SALES",
                "descuentos": "LISTO_SYNC_SALES",
                "cancelaciones_productos": "LISTO_SYNC_SALES",
                "cancelaciones_cuentas": "LISTO_SYNC_SALES",
                "reaperturas": "LISTO_SYNC_SALES",
                "devoluciones": "LISTO_SYNC_SALES",
                "modificaciones_precio": "LISTO_SYNC_SALES",
            },
            "notas": "Consume contrato canónico de ToastUniversalRobot en dbo.Sync_Sales (VOIDED, REFUNDED, PARTIALLY_REFUNDED, MODIFIED, descuentos_total, monto_devuelto_total e items JSON).",
        },
    ]


def construir_resumen_control_operativo(
    *,
    eventos: Sequence[Mapping[str, Any]],
    ventas_por_unidad: Mapping[str, float],
    unidades_catalogo: Sequence[Mapping[str, Any]],
    fecha_inicio: str,
    fecha_fin: str,
) -> Dict[str, Any]:
    """Consolida los 7 KPIs operativos, impacto económico, rankings y trazabilidad."""
    kpis: Dict[str, Dict[str, Any]] = {
        code: {
            "codigo": code,
            "etiqueta": KPI_LABELS[code],
            "eventos_count": 0,
            "impacto_economico": 0.0,
            "porcentaje_sobre_ventas": None,
        }
        for code in KPI_CODES
    }

    ventas_totales = _r2(sum(float(v or 0.0) for v in ventas_por_unidad.values()))
    por_unidad_map: Dict[str, Dict[str, Any]] = {}
    for u in unidades_catalogo:
        cod = _clean_text(u.get("codigo")).upper()
        por_unidad_map[cod] = {
            "unidad_negocio_pk": _clean_text(u.get("unidad_negocio_pk") or u.get("id")),
            "unidad_codigo": cod,
            "unidad_nombre": _clean_text(u.get("nombre")) or cod,
            "sistema_origen": normalizar_sistema_origen(u.get("sistema_origen")),
            "ventas_total": _r2(ventas_por_unidad.get(cod, 0.0)),
            "eventos_total": 0,
            "impacto_economico_total": 0.0,
            "impacto_sobre_ventas_pct": None,
            "kpis": {code: {"eventos_count": 0, "impacto_economico": 0.0} for code in KPI_CODES},
        }

    por_sistema_map: Dict[str, Dict[str, Any]] = {}
    usuarios_map: Dict[str, Dict[str, Any]] = {}
    motivos_map: Dict[str, Dict[str, Any]] = {}

    impacto_total = 0.0
    for ev in eventos:
        tipo = _clean_text(ev.get("tipo_kpi"))
        if tipo not in kpis:
            continue
        imp = _r2(ev.get("impacto_economico"))
        cod = _clean_text(ev.get("unidad_negocio_codigo")).upper()
        sis = normalizar_sistema_origen(ev.get("sistema_origen"))
        usr = _clean_text(ev.get("usuario_operador")) or "NO_DISPONIBLE_EN_FUENTE"
        mot = _clean_text(ev.get("motivo")) or "SIN_MOTIVO_CAPTURADO"

        kpis[tipo]["eventos_count"] += 1
        kpis[tipo]["impacto_economico"] = _r2(kpis[tipo]["impacto_economico"] + imp)
        impacto_total = _r2(impacto_total + imp)

        if cod in por_unidad_map:
            pu = por_unidad_map[cod]
            pu["eventos_total"] += 1
            pu["impacto_economico_total"] = _r2(pu["impacto_economico_total"] + imp)
            pu["kpis"][tipo]["eventos_count"] += 1
            pu["kpis"][tipo]["impacto_economico"] = _r2(pu["kpis"][tipo]["impacto_economico"] + imp)

        ps = por_sistema_map.setdefault(
            sis,
            {"sistema_origen": sis, "eventos_total": 0, "impacto_economico_total": 0.0},
        )
        ps["eventos_total"] += 1
        ps["impacto_economico_total"] = _r2(ps["impacto_economico_total"] + imp)

        ur = usuarios_map.setdefault(
            usr,
            {"usuario": usr, "eventos_count": 0, "impacto_economico": 0.0},
        )
        ur["eventos_count"] += 1
        ur["impacto_economico"] = _r2(ur["impacto_economico"] + imp)

        mr = motivos_map.setdefault(
            mot,
            {"motivo": mot, "eventos_count": 0, "impacto_economico": 0.0},
        )
        mr["eventos_count"] += 1
        mr["impacto_economico"] = _r2(mr["impacto_economico"] + imp)

    for code in KPI_CODES:
        if ventas_totales > 0:
            kpis[code]["porcentaje_sobre_ventas"] = round(
                (kpis[code]["impacto_economico"] / ventas_totales) * 100.0, 2
            )

    for pu in por_unidad_map.values():
        if pu["ventas_total"] > 0:
            pu["impacto_sobre_ventas_pct"] = round(
                (pu["impacto_economico_total"] / pu["ventas_total"]) * 100.0, 2
            )

    impacto_sobre_ventas_pct = (
        round((impacto_total / ventas_totales) * 100.0, 2) if ventas_totales > 0 else None
    )

    top_usuarios = sorted(
        usuarios_map.values(),
        key=lambda x: (-x["impacto_economico"], -x["eventos_count"], x["usuario"]),
    )[:10]
    top_motivos = sorted(
        motivos_map.values(),
        key=lambda x: (-x["impacto_economico"], -x["eventos_count"], x["motivo"]),
    )[:10]

    return {
        "periodo": {"fecha_inicio": fecha_inicio, "fecha_fin": fecha_fin},
        "totales": {
            "eventos_total": len(eventos),
            "impacto_economico_total": impacto_total,
            "ventas_total_periodo": ventas_totales,
            "impacto_sobre_ventas_pct": impacto_sobre_ventas_pct,
        },
        "kpis": list(kpis.values()),
        "kpis_por_codigo": kpis,
        "por_unidad": sorted(por_unidad_map.values(), key=lambda x: x["unidad_codigo"]),
        "por_sistema_origen": sorted(por_sistema_map.values(), key=lambda x: x["sistema_origen"]),
        "top_usuarios": top_usuarios,
        "top_motivos": top_motivos,
        "matriz_homologacion_fuentes": construir_matriz_homologacion_fuentes(),
    }
