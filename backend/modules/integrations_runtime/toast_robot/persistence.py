"""Persistencia canonica sobre dbo.Sync_Sales y conciliacion comercial read-only.

Cumple estrictamente los hallazgos certificados (SEM-REQUEST-25AA08D36DC000A07DBD3EE7)
y las reglas de COMERCIAL_ANALYTICS:
- No crea tablas paralelas.
- No extiende `pilot_backfill_sync_sales.load_to_sync_sales` (NOLOCK / time.time() / insert-only).
- Utiliza columnas fisicas verificadas de `dbo.Sync_Sales`:
  `id`, `branch`, `customer_id`, `items`, `total`, `currency`, `status`,
  `created_at`, `last_modified`, `sync_hash`, `IdTransaccion`, `UnidadNegocio`,
  `MontoTotal`, `Pax`, `NumeroTicket`, `FechaHora`, `TipoServicioID`, `TipoServicio`.
- Aplica UPSERT atomico concurrente con `WITH (UPDLOCK, HOLDLOCK)` y guardia
  monotona de `last_modified` + idempotencia por `sync_hash`.
- Respeta reglas KPI canonicas EDARSAHUB:
  * Ventas = `ventas_total` con IVA (nunca subtotal sin IVA como venta principal).
  * `cheque_promedio = ventas_total / tickets_total`.
  * `consumo_persona = ventas_total / pax_total`.
- La conciliacion contra `dbo.Comercial_KPIs_Diarios_v2` es estrictamente READ_ONLY
  (no sobrescribe KPIs).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .file_processor import CENT, ToastNormalizedOrder

# Mapeo canonico de tipos de servicio Toast -> IDs cortos compatibles nvarchar(20)
DINING_OPTION_CODE_MAP = {
    "DINE IN": "DINE_IN",
    "DINE-IN": "DINE_IN",
    "COMEDOR": "DINE_IN",
    "TAKE OUT": "TAKEOUT",
    "TAKEOUT": "TAKEOUT",
    "PARA LLEVAR": "TAKEOUT",
    "DELIVERY": "DELIVERY",
    "DOMICILIO": "DELIVERY",
    "BAR": "BAR",
    "CURBSIDE": "CURBSIDE",
    "CATERING": "CATERING",
}


def _utc_naive(dt: datetime) -> datetime:
    if not isinstance(dt, datetime) or dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Timestamp con zona horaria requerido")
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _service_type_pair(dining_option: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    raw = str(dining_option or "").strip()
    if not raw:
        return None, None
    code = DINING_OPTION_CODE_MAP.get(raw.upper(), raw.upper().replace(" ", "_")[:20])
    return code[:20], raw[:120]


def build_toast_sync_sales_record(
    order: ToastNormalizedOrder,
    *,
    canonical_sale_id: str,
    empresa_id: int,
    unidad_negocio_pk: str,
    unidad_codigo: str,
    conexion_id: str,
    branch_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Construye el registro exacto compatible con las 18 columnas fisicas de dbo.Sync_Sales."""
    if not canonical_sale_id or len(canonical_sale_id) > 64:
        raise ValueError("canonical_sale_id invalido para dbo.Sync_Sales.id varchar(64)")
    unit_code = str(unidad_codigo or "").strip().upper()
    if not unit_code or len(unit_code) > 100:
        raise ValueError("unidad_codigo invalido")
    if len(order.currency) != 3:
        raise ValueError("currency ISO-4217 obligatorio de 3 caracteres")

    tipo_serv_id, tipo_serv_nombre = _service_type_pair(order.dining_option)
    id_transaccion = (order.order_guid or order.export_order_id or canonical_sale_id)[:64]
    numero_ticket = (order.order_number or id_transaccion)[:64]
    branch_val = (str(branch_name or order.location_name_or_id or unit_code).strip())[:100]

    items_envelope = {
        "schema": "edarsahub.toast.sync_sales.v1",
        "source_system": "TOAST_POS",
        "source_channel": order.source_channel,
        "empresa_id": int(empresa_id),
        "unidad_negocio_pk": str(unidad_negocio_pk),
        "conexion_id": str(conexion_id),
        "fecha_operacion": order.fecha_operacion.isoformat(),
        "export_order_id": order.export_order_id,
        "order_guid": order.order_guid,
        "restaurant_guid": order.restaurant_guid,
        "revenue_center": order.revenue_center,
        "order_source": order.order_source,
        "server_name": order.server_name,
        "is_voided": order.is_voided,
        "is_refunded": order.is_refunded,
        "monetary": {
            "currency": order.currency,
            "subtotal_sin_iva": str(order.subtotal_sin_iva),
            "descuentos_total": str(order.descuentos_total),
            "impuestos_total": str(order.impuestos_total),
            "cargos_servicio_total": str(order.cargos_servicio_total),
            "ventas_total_con_iva": str(order.ventas_total_con_iva),
            "propinas_total": str(order.propinas_total),
            "monto_devuelto_total": str(order.monto_devuelto_total),
            "total_cobrado_con_propina": str(order.total_cobrado_con_propina),
        },
        "items": list(order.items),
        "modifiers": list(order.modifiers),
        "payments": list(order.payments),
    }

    return {
        "id": canonical_sale_id,
        "branch": branch_val,
        "customer_id": None,
        "items": json.dumps(items_envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        "total": order.ventas_total_con_iva.quantize(CENT, rounding=ROUND_HALF_UP),
        "currency": order.currency,
        "status": order.status[:32],
        "created_at": _utc_naive(order.opened_at_utc),
        "last_modified": _utc_naive(order.modified_at_utc),
        "sync_hash": order.content_hash[:64],
        "IdTransaccion": id_transaccion,
        "UnidadNegocio": unit_code,
        "MontoTotal": order.ventas_total_con_iva.quantize(CENT, rounding=ROUND_HALF_UP),
        "Pax": int(max(0, order.pax)),
        "NumeroTicket": numero_ticket,
        "FechaHora": _utc_naive(order.opened_at_utc),
        "TipoServicioID": tipo_serv_id,
        "TipoServicio": tipo_serv_nombre,
    }


@dataclass(frozen=True)
class ToastPersistenceResult:
    canonical_sale_id: str
    action: str  # INSERTED, UPDATED, UNCHANGED, SKIPPED_STALE_REVISION


def upsert_toast_order_atomic(
    cursor,
    record: Mapping[str, Any],
    *,
    force_reprocess: bool = False,
) -> ToastPersistenceResult:
    """Ejecuta UPSERT idempotente y concurrente sobre dbo.Sync_Sales.

    El caller controla la transaccion (commit/rollback).
    Usa `WITH (UPDLOCK, HOLDLOCK)` sobre la PK `id` para evitar condiciones de
    carrera entre ejecuciones concurrentes.
    Rechaza sobrescritura si la revision entrante es mas antigua (`last_modified`)
    salvo `force_reprocess=True`.
    """
    sale_id = str(record["id"])
    cursor.execute(
        """
        SELECT id, sync_hash, last_modified, status, UnidadNegocio
        FROM dbo.Sync_Sales WITH (UPDLOCK, HOLDLOCK)
        WHERE id = %s
        """,
        (sale_id,),
    )
    existing = cursor.fetchone()

    if existing is None:
        cursor.execute(
            """
            INSERT INTO dbo.Sync_Sales (
                id, branch, customer_id, items, total, currency, status,
                created_at, last_modified, sync_hash, IdTransaccion,
                UnidadNegocio, MontoTotal, Pax, NumeroTicket, FechaHora,
                TipoServicioID, TipoServicio
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s, %s,
                %s, %s
            )
            """,
            (
                sale_id,
                record["branch"],
                record["customer_id"],
                record["items"],
                record["total"],
                record["currency"],
                record["status"],
                record["created_at"],
                record["last_modified"],
                record["sync_hash"],
                record["IdTransaccion"],
                record["UnidadNegocio"],
                record["MontoTotal"],
                record["Pax"],
                record["NumeroTicket"],
                record["FechaHora"],
                record["TipoServicioID"],
                record["TipoServicio"],
            ),
        )
        return ToastPersistenceResult(canonical_sale_id=sale_id, action="INSERTED")

    if isinstance(existing, Mapping):
        prev_hash = existing.get("sync_hash")
        prev_mod = existing.get("last_modified")
        prev_unit = existing.get("UnidadNegocio")
    else:
        prev_hash = existing[1]
        prev_mod = existing[2]
        prev_unit = existing[4]

    # Defensa de aislamiento: nunca reasignar una venta a otra unidad
    if prev_unit and str(prev_unit).strip().upper() != str(record["UnidadNegocio"]).strip().upper():
        raise ValueError(
            f"CONFLICTO_AISLAMIENTO_SYNC_SALES: id={sale_id} pertenece a {prev_unit}"
        )

    incoming_hash = str(record["sync_hash"])
    incoming_mod = record["last_modified"]

    if prev_hash == incoming_hash and not force_reprocess:
        return ToastPersistenceResult(canonical_sale_id=sale_id, action="UNCHANGED")

    if (
        prev_mod is not None
        and incoming_mod is not None
        and incoming_mod < prev_mod
        and not force_reprocess
    ):
        return ToastPersistenceResult(
            canonical_sale_id=sale_id,
            action="SKIPPED_STALE_REVISION",
        )

    cursor.execute(
        """
        UPDATE dbo.Sync_Sales
        SET branch = %s,
            items = %s,
            total = %s,
            currency = %s,
            status = %s,
            last_modified = %s,
            sync_hash = %s,
            IdTransaccion = %s,
            MontoTotal = %s,
            Pax = %s,
            NumeroTicket = %s,
            FechaHora = %s,
            TipoServicioID = %s,
            TipoServicio = %s
        WHERE id = %s
        """,
        (
            record["branch"],
            record["items"],
            record["total"],
            record["currency"],
            record["status"],
            record["last_modified"],
            record["sync_hash"],
            record["IdTransaccion"],
            record["MontoTotal"],
            record["Pax"],
            record["NumeroTicket"],
            record["FechaHora"],
            record["TipoServicioID"],
            record["TipoServicio"],
            sale_id,
        ),
    )
    return ToastPersistenceResult(canonical_sale_id=sale_id, action="UPDATED")


class ToastSyncSalesMapper:
    """Fachada liviana para mapear lotes de ordenes normalizadas a registros dbo.Sync_Sales."""

    @staticmethod
    def map_order(
        order: ToastNormalizedOrder,
        *,
        canonical_sale_id: str,
        empresa_id: int,
        unidad_negocio_pk: str,
        unidad_codigo: str,
        conexion_id: str,
        branch_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        return build_toast_sync_sales_record(
            order,
            canonical_sale_id=canonical_sale_id,
            empresa_id=empresa_id,
            unidad_negocio_pk=unidad_negocio_pk,
            unidad_codigo=unidad_codigo,
            conexion_id=conexion_id,
            branch_name=branch_name,
        )


@dataclass(frozen=True)
class ToastDailySalesAggregate:
    fecha_operacion: date
    currency: str
    ordenes_totales: int
    ordenes_activas: int
    ordenes_canceladas: int
    ordenes_devueltas: int
    pax_total: int
    subtotal_sin_iva: Decimal
    descuentos_total: Decimal
    impuestos_total: Decimal
    ventas_total_con_iva: Decimal
    propinas_total: Decimal
    monto_devuelto_total: Decimal
    cheque_promedio: Decimal
    consumo_por_persona: Decimal
    formas_pago: Dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ToastCommercialReconciliationRow:
    fecha_operacion: date
    currency: str
    toast_ventas_total: Decimal
    kpi_ventas_total: Optional[Decimal]
    diferencia_ventas: Optional[Decimal]
    toast_tickets_total: int
    kpi_tickets_total: Optional[int]
    toast_pax_total: int
    kpi_pax_total: Optional[int]
    toast_cheque_promedio: Decimal
    toast_consumo_persona: Decimal
    estado: str  # MATCH, DIFFERENCE, KPI_NOT_FOUND


@dataclass(frozen=True)
class ToastCommercialReconciliationReport:
    unidad_codigo: str
    read_only_kpi_check: bool
    kpi_table_modified: bool
    daily_aggregates: Tuple[ToastDailySalesAggregate, ...]
    comparisons: Tuple[ToastCommercialReconciliationRow, ...]
    total_toast_ventas_con_iva: Decimal
    total_diferencia_absoluta: Decimal
    reconciled: bool


def aggregate_toast_orders_daily(
    orders: Iterable[ToastNormalizedOrder],
) -> Tuple[ToastDailySalesAggregate, ...]:
    """Calcula agregados comerciales diarios con precision Decimal y reglas KPI canonicas."""
    buckets: Dict[Tuple[date, str], List[ToastNormalizedOrder]] = {}
    for order in orders:
        buckets.setdefault((order.fecha_operacion, order.currency), []).append(order)

    results: List[ToastDailySalesAggregate] = []
    for (op_date, curr), group in sorted(buckets.items()):
        activas = [o for o in group if o.status not in {"VOIDED", "REFUNDED"}]
        canceladas = sum(1 for o in group if o.status == "VOIDED")
        devueltas = sum(1 for o in group if o.status in {"REFUNDED", "PARTIALLY_REFUNDED"})
        tickets_total = len(activas)
        pax_total = sum(o.pax for o in activas)

        ventas_total = sum((o.ventas_total_con_iva for o in group), Decimal("0.00")).quantize(
            CENT, rounding=ROUND_HALF_UP
        )
        subtotal_acc = Decimal("0.00")
        impuestos_acc = Decimal("0.00")
        for o in activas:
            gross_base = (o.subtotal_sin_iva + o.impuestos_total)
            if o.status == "PARTIALLY_REFUNDED" and gross_base > Decimal("0.00"):
                ratio = max(Decimal("0.00"), min(Decimal("1.00"), o.ventas_total_con_iva / gross_base))
                adj_sub = (o.subtotal_sin_iva * ratio).quantize(CENT, rounding=ROUND_HALF_UP)
                adj_tax = (o.ventas_total_con_iva - adj_sub).quantize(CENT, rounding=ROUND_HALF_UP)
                subtotal_acc += adj_sub
                impuestos_acc += adj_tax
            else:
                subtotal_acc += o.subtotal_sin_iva
                impuestos_acc += o.impuestos_total
        subtotal = subtotal_acc.quantize(CENT, rounding=ROUND_HALF_UP)
        descuentos = sum((o.descuentos_total for o in activas), Decimal("0.00")).quantize(
            CENT, rounding=ROUND_HALF_UP
        )
        impuestos = impuestos_acc.quantize(CENT, rounding=ROUND_HALF_UP)
        propinas = sum((o.propinas_total for o in group), Decimal("0.00")).quantize(
            CENT, rounding=ROUND_HALF_UP
        )
        devuelto = sum((o.monto_devuelto_total for o in group), Decimal("0.00")).quantize(
            CENT, rounding=ROUND_HALF_UP
        )

        cheque_prom = (
            (ventas_total / Decimal(tickets_total)).quantize(CENT, rounding=ROUND_HALF_UP)
            if tickets_total > 0
            else Decimal("0.00")
        )
        consumo_pax = (
            (ventas_total / Decimal(pax_total)).quantize(CENT, rounding=ROUND_HALF_UP)
            if pax_total > 0
            else Decimal("0.00")
        )

        pagos_por_tipo: Dict[str, Decimal] = {}
        for o in group:
            for p in o.payments:
                if p.get("voided"):
                    continue
                ptype = str(p.get("payment_type") or "OTRO").upper()
                amt = Decimal(str(p.get("amount") or "0.00"))
                pagos_por_tipo[ptype] = (pagos_por_tipo.get(ptype, Decimal("0.00")) + amt).quantize(
                    CENT, rounding=ROUND_HALF_UP
                )

        results.append(
            ToastDailySalesAggregate(
                fecha_operacion=op_date,
                currency=curr,
                ordenes_totales=len(group),
                ordenes_activas=tickets_total,
                ordenes_canceladas=canceladas,
                ordenes_devueltas=devueltas,
                pax_total=pax_total,
                subtotal_sin_iva=subtotal,
                descuentos_total=descuentos,
                impuestos_total=impuestos,
                ventas_total_con_iva=ventas_total,
                propinas_total=propinas,
                monto_devuelto_total=devuelto,
                cheque_promedio=cheque_prom,
                consumo_por_persona=consumo_pax,
                formas_pago={k: str(v) for k, v in sorted(pagos_por_tipo.items())},
            )
        )
    return tuple(results)


def reconcile_toast_sales_with_kpis(
    *,
    unidad_codigo: str,
    orders: Iterable[ToastNormalizedOrder],
    kpi_rows: Sequence[Mapping[str, Any]] = (),
    tolerance: Decimal = Decimal("0.01"),
) -> ToastCommercialReconciliationReport:
    """Concilia ventas Toast contra filas read-only de dbo.Comercial_KPIs_Diarios_v2.

    NUNCA modifica dbo.Comercial_KPIs_Diarios_v2.
    """
    aggregates = aggregate_toast_orders_daily(orders)
    kpi_by_date: Dict[date, Mapping[str, Any]] = {}
    for row in kpi_rows:
        fop = row.get("fecha_operacion")
        if isinstance(fop, str):
            fop = date.fromisoformat(fop[:10])
        elif isinstance(fop, datetime):
            fop = fop.date()
        if isinstance(fop, date):
            kpi_by_date[fop] = row

    comparisons: List[ToastCommercialReconciliationRow] = []
    total_abs_diff = Decimal("0.00")
    all_matched = True

    for agg in aggregates:
        kpi = kpi_by_date.get(agg.fecha_operacion)
        if kpi is None:
            all_matched = False
            comparisons.append(
                ToastCommercialReconciliationRow(
                    fecha_operacion=agg.fecha_operacion,
                    currency=agg.currency,
                    toast_ventas_total=agg.ventas_total_con_iva,
                    kpi_ventas_total=None,
                    diferencia_ventas=None,
                    toast_tickets_total=agg.ordenes_activas,
                    kpi_tickets_total=None,
                    toast_pax_total=agg.pax_total,
                    kpi_pax_total=None,
                    toast_cheque_promedio=agg.cheque_promedio,
                    toast_consumo_persona=agg.consumo_por_persona,
                    estado="KPI_NOT_FOUND",
                )
            )
            continue

        kpi_ventas = Decimal(str(kpi.get("ventas_total") or "0.00")).quantize(
            CENT, rounding=ROUND_HALF_UP
        )
        diff = (agg.ventas_total_con_iva - kpi_ventas).quantize(CENT, rounding=ROUND_HALF_UP)
        total_abs_diff += abs(diff)
        estado = "MATCH" if abs(diff) <= tolerance else "DIFFERENCE"
        if estado != "MATCH":
            all_matched = False

        comparisons.append(
            ToastCommercialReconciliationRow(
                fecha_operacion=agg.fecha_operacion,
                currency=agg.currency,
                toast_ventas_total=agg.ventas_total_con_iva,
                kpi_ventas_total=kpi_ventas,
                diferencia_ventas=diff,
                toast_tickets_total=agg.ordenes_activas,
                kpi_tickets_total=int(kpi.get("tickets_total") or 0),
                toast_pax_total=agg.pax_total,
                kpi_pax_total=int(kpi.get("pax_total") or 0),
                toast_cheque_promedio=agg.cheque_promedio,
                toast_consumo_persona=agg.consumo_por_persona,
                estado=estado,
            )
        )

    total_toast = sum((a.ventas_total_con_iva for a in aggregates), Decimal("0.00")).quantize(
        CENT, rounding=ROUND_HALF_UP
    )
    return ToastCommercialReconciliationReport(
        unidad_codigo=str(unidad_codigo).strip().upper(),
        read_only_kpi_check=True,
        kpi_table_modified=False,
        daily_aggregates=aggregates,
        comparisons=tuple(comparisons),
        total_toast_ventas_con_iva=total_toast,
        total_diferencia_absoluta=total_abs_diff.quantize(CENT, rounding=ROUND_HALF_UP),
        reconciled=all_matched and len(aggregates) > 0,
    )
