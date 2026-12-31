"""Motor autonomo Toast POS inspirado en NetPay, 100% sobre infraestructura canonica EDARSAHUB.

Capacidades integradas:
- Particionamiento automatico de rangos historicos e incrementales (patron NetPay `date_ranges`).
- Checkpoints por bloque con recuperacion automatica ante desconexiones/fallos parciales.
- Reintentos acotados, control de cuotas por conexion y deteccion de archivos duplicados (SHA-256).
- Control de concurrencia por unidad/conexion (lock atomico) + pausa, reanudacion y cancelacion.
- Reutilizacion directa del mismo pipeline para Canal A manual, Canal A SFTP y Canal B API oficial.
- Registro en ledger canonico (`Sync_Control_Ejecuciones` / `Sync_Control_Evidencias`) y salud
  (`Servidores_ConexionEstado`) cuando se inyecta conexion SQL writer autorizada.
- Indicadores claros de frescura de datos y alertas accionables para personal no tecnico.
"""
from __future__ import annotations

import hashlib
import json
import threading
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .channels import (
    TOAST_SFTP_RETENTION_DAYS,
    ToastChannel,
    ToastChannelDecision,
    ToastChannelError,
    ToastChannelPolicy,
    ToastOfficialApiChannelAdapter,
    ToastSftpChannelAdapter,
    select_toast_channel,
)
from .file_processor import (
    CENT,
    ToastExportBundle,
    ToastNormalizedOrder,
    assess_export_expiry_risk,
    parse_toast_export_bundle,
)
from .homologation import (
    ToastHomologationIncident,
    ToastMultichannelHomologator,
)
from .persistence import (
    ToastCommercialReconciliationReport,
    ToastPersistenceResult,
    build_toast_sync_sales_record,
    reconcile_toast_sales_with_kpis,
    upsert_toast_order_atomic,
)


@dataclass(frozen=True)
class ToastDateBlock:
    number: int
    total: int
    date_from: date
    date_to: date


def split_toast_date_range(
    date_from: date,
    date_to: date,
    *,
    max_days_per_block: int = 7,
    max_total_days: int = 366,
) -> List[ToastDateBlock]:
    """Particiona rangos largos en bloques acotados (similar a NetPay date_ranges.py)."""
    if date_to < date_from:
        raise ValueError("date_to no puede ser menor que date_from")
    if max_days_per_block < 1 or max_days_per_block > 28:
        raise ValueError("max_days_per_block debe estar entre 1 y 28")
    total_days = (date_to - date_from).days + 1
    if total_days > max_total_days:
        raise ValueError(f"Rango excede maximo permitido ({max_total_days} dias): {total_days}")

    raw_blocks: List[Tuple[date, date]] = []
    cursor = date_from
    while cursor <= date_to:
        block_end = min(cursor + timedelta(days=max_days_per_block - 1), date_to)
        raw_blocks.append((cursor, block_end))
        cursor = block_end + timedelta(days=1)

    total = len(raw_blocks)
    return [
        ToastDateBlock(number=idx, total=total, date_from=start, date_to=end)
        for idx, (start, end) in enumerate(raw_blocks, start=1)
    ]


class ToastQuotaGuard:
    """Control acotado de cuotas por conexion (en memoria o respaldado por politica)."""

    def __init__(self, *, max_requests_per_window: int = 60, window_seconds: float = 60.0) -> None:
        if max_requests_per_window < 1 or window_seconds <= 0:
            raise ValueError("Parametros de cuota Toast invalidos")
        self.max_requests = int(max_requests_per_window)
        self.window_seconds = float(window_seconds)
        self._lock = threading.Lock()
        self._events: Dict[str, List[float]] = {}

    def consume(self, connection_id: str, *, now_monotonic: Optional[float] = None) -> None:
        import time

        now = float(now_monotonic if now_monotonic is not None else time.monotonic())
        cutoff = now - self.window_seconds
        with self._lock:
            history = [t for t in self._events.get(connection_id, []) if t > cutoff]
            if len(history) >= self.max_requests:
                raise ToastChannelError(
                    f"TOAST_QUOTA_EXCEEDED:conexion={connection_id}:limite={self.max_requests}"
                )
            history.append(now)
            self._events[connection_id] = history


@dataclass(frozen=True)
class ToastFreshnessStatus:
    status: str  # FRESH, STALE, CRITICAL_STALE, NO_DATA
    hours_since_last_success: Optional[float]
    last_success_utc: Optional[str]
    sla_hours: int
    human_summary_es: str


def evaluate_data_freshness(
    last_success_utc: Optional[datetime],
    *,
    now_utc: Optional[datetime] = None,
    fresh_sla_hours: int = 26,
    critical_sla_hours: int = 72,
) -> ToastFreshnessStatus:
    """Calcula indicador de frescura para personal no tecnico y Centro de Control."""
    if last_success_utc is None:
        return ToastFreshnessStatus(
            status="NO_DATA",
            hours_since_last_success=None,
            last_success_utc=None,
            sla_hours=fresh_sla_hours,
            human_summary_es="Todavia no existe una sincronizacion exitosa registrada para esta unidad.",
        )
    now = now_utc or datetime.now(timezone.utc)
    if last_success_utc.tzinfo is None:
        last_success_utc = last_success_utc.replace(tzinfo=timezone.utc)
    elapsed_hours = max(0.0, (now.astimezone(timezone.utc) - last_success_utc.astimezone(timezone.utc)).total_seconds() / 3600.0)
    rounded = round(elapsed_hours, 2)
    if elapsed_hours <= fresh_sla_hours:
        return ToastFreshnessStatus(
            status="FRESH",
            hours_since_last_success=rounded,
            last_success_utc=last_success_utc.astimezone(timezone.utc).isoformat(),
            sla_hours=fresh_sla_hours,
            human_summary_es=f"Datos al dia (ultima carga exitosa hace {rounded:.1f} horas).",
        )
    if elapsed_hours <= critical_sla_hours:
        return ToastFreshnessStatus(
            status="STALE",
            hours_since_last_success=rounded,
            last_success_utc=last_success_utc.astimezone(timezone.utc).isoformat(),
            sla_hours=fresh_sla_hours,
            human_summary_es=f"Datos atrasados ({rounded:.1f} horas sin actualizar). Se recomienda sincronizar.",
        )
    return ToastFreshnessStatus(
        status="CRITICAL_STALE",
        hours_since_last_success=rounded,
        last_success_utc=last_success_utc.astimezone(timezone.utc).isoformat(),
        sla_hours=fresh_sla_hours,
        human_summary_es=(
            f"Atraso critico ({rounded:.1f} horas sin actualizar). "
            "Recuerda que Toast SFTP solo guarda archivos 7 dias."
        ),
    )


@dataclass
class ToastExecutionCheckpoint:
    sync_run_id: str
    connection_id: str
    unidad_codigo: str
    channel: str
    date_from: date
    date_to: date
    completed_blocks: List[int] = field(default_factory=list)
    failed_block: Optional[int] = None
    last_completed_date: Optional[date] = None
    status: str = "RUNNING"  # RUNNING, PAUSED, CANCELLED, COMPLETED, FAILED, PARTIAL
    pause_requested: bool = False
    cancel_requested: bool = False
    attempts: int = 0
    updated_at_utc: str = ""

    def to_json(self) -> str:
        return json.dumps(
            {
                "sync_run_id": self.sync_run_id,
                "connection_id": self.connection_id,
                "unidad_codigo": self.unidad_codigo,
                "channel": self.channel,
                "date_from": self.date_from.isoformat(),
                "date_to": self.date_to.isoformat(),
                "completed_blocks": list(self.completed_blocks),
                "failed_block": self.failed_block,
                "last_completed_date": self.last_completed_date.isoformat() if self.last_completed_date else None,
                "status": self.status,
                "pause_requested": self.pause_requested,
                "cancel_requested": self.cancel_requested,
                "attempts": self.attempts,
                "updated_at_utc": self.updated_at_utc,
            },
            ensure_ascii=False,
            sort_keys=True,
        )


@dataclass(frozen=True)
class ToastRobotConfig:
    policy: ToastChannelPolicy
    unidad_codigo: str
    timezone_iana: str = "America/Mexico_City"
    default_currency: str = "MXN"
    max_days_per_block: int = 7
    max_retries_per_block: int = 2
    fresh_sla_hours: int = 26


@dataclass(frozen=True)
class ToastRobotRunResult:
    sync_run_id: str
    ok: bool
    status: str  # COMPLETED, DRY_RUN_OK, DUPLICATE_SKIPPED, PAUSED, CANCELLED, PARTIAL, FAILED
    channel_decision: ToastChannelDecision
    records_processed: int
    records_inserted: int
    records_updated: int
    records_unchanged: int
    records_blocked_homologation: int
    records_errored: int
    bundle_hashes: Tuple[str, ...] = ()
    warnings: Tuple[str, ...] = ()
    alerts: Tuple[Dict[str, Any], ...] = ()
    incidents: Tuple[ToastHomologationIncident, ...] = ()
    checkpoint: Optional[ToastExecutionCheckpoint] = None
    reconciliation: Optional[ToastCommercialReconciliationReport] = None
    persisted_records_preview: Tuple[Dict[str, Any], ...] = ()
    error_code: Optional[str] = None
    error_message: Optional[str] = None


def normalize_toast_api_order(
    raw_order: Mapping[str, Any],
    *,
    unidad_negocio_pk: str,
    timezone_iana: str = "America/Mexico_City",
    default_currency: str = "MXN",
    operational_date_resolver: Optional[Callable[[str, datetime], date]] = None,
) -> ToastNormalizedOrder:
    """Convierte un JSON oficial de `/orders/v2/ordersBulk` al mismo contrato ToastNormalizedOrder."""
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(timezone_iana)
    order_guid = str(raw_order.get("guid") or "").strip().lower()
    if not order_guid:
        raise ValueError("Orden API Toast sin guid")
    # displayNumber es Order #, NO el Order Id numerico de exportacion.
    export_id = str(raw_order.get("externalId") or "").strip() or None

    opened_raw = raw_order.get("openedDate") or raw_order.get("createdDate")
    if not opened_raw:
        raise ValueError("Orden API Toast sin openedDate")
    opened_utc = datetime.fromisoformat(str(opened_raw).replace("Z", "+00:00")).astimezone(timezone.utc)
    closed_raw = raw_order.get("closedDate") or raw_order.get("paidDate")
    closed_utc = (
        datetime.fromisoformat(str(closed_raw).replace("Z", "+00:00")).astimezone(timezone.utc)
        if closed_raw
        else None
    )
    mod_raw = raw_order.get("modifiedDate") or closed_raw or opened_raw
    modified_utc = datetime.fromisoformat(str(mod_raw).replace("Z", "+00:00")).astimezone(timezone.utc)

    if operational_date_resolver is not None:
        fecha_op = operational_date_resolver(unidad_negocio_pk, opened_utc)
    else:
        local_dt = opened_utc.astimezone(tz)
        fecha_op = (local_dt - timedelta(days=1)).date() if local_dt.hour < 4 else local_dt.date()

    checks = raw_order.get("checks") or []
    first_check = checks[0] if checks and isinstance(checks[0], Mapping) else {}
    order_number = str(
        raw_order.get("displayNumber")
        or first_check.get("displayNumber")
        or order_guid[:12]
    ).strip()

    subtotal = Decimal("0.00")
    tax = Decimal("0.00")
    discount = Decimal("0.00")
    tip = Decimal("0.00")
    gratuity = Decimal("0.00")
    refunded = Decimal("0.00")
    items_out: List[Dict[str, Any]] = []
    mods_out: List[Dict[str, Any]] = []
    payments_out: List[Dict[str, Any]] = []

    for chk in checks:
        if not isinstance(chk, Mapping):
            continue
        subtotal += Decimal(str(chk.get("amount") or "0.00"))
        tax += Decimal(str(chk.get("taxAmount") or "0.00"))
        for disc in chk.get("appliedDiscounts") or []:
            if isinstance(disc, Mapping):
                discount += abs(Decimal(str(disc.get("discountAmount") or "0.00")))
        for sc in chk.get("appliedServiceCharges") or []:
            if isinstance(sc, Mapping):
                gratuity += Decimal(str(sc.get("chargeAmount") or "0.00"))
        for sel in chk.get("selections") or []:
            if not isinstance(sel, Mapping):
                continue
            sel_id = str(sel.get("guid") or "")
            items_out.append(
                {
                    "selection_id": sel_id or None,
                    "menu_item": str(sel.get("displayName") or ""),
                    "menu_group": None,
                    "sales_category": str((sel.get("salesCategory") or {}).get("guid") or "") or None,
                    "sku": str(sel.get("sku") or "") or None,
                    "qty": str(Decimal(str(sel.get("quantity") or "1")).quantize(CENT)),
                    "gross_price": str(Decimal(str(sel.get("preDiscountPrice") or sel.get("price") or "0")).quantize(CENT)),
                    "discount": "0.00",
                    "net_price": str(Decimal(str(sel.get("price") or "0")).quantize(CENT)),
                    "tax": str(Decimal(str(sel.get("tax") or "0")).quantize(CENT)),
                    "voided": bool(sel.get("voided")),
                }
            )
            for mod in sel.get("modifiers") or []:
                if not isinstance(mod, Mapping):
                    continue
                mods_out.append(
                    {
                        "parent_selection_id": sel_id or None,
                        "parent_menu_item": str(sel.get("displayName") or ""),
                        "option_group": None,
                        "modifier": str(mod.get("displayName") or ""),
                        "qty": str(Decimal(str(mod.get("quantity") or "1")).quantize(CENT)),
                        "gross_price": str(Decimal(str(mod.get("price") or "0")).quantize(CENT)),
                        "net_price": str(Decimal(str(mod.get("price") or "0")).quantize(CENT)),
                        "voided": bool(mod.get("voided")),
                    }
                )
        for pay in chk.get("payments") or []:
            if not isinstance(pay, Mapping):
                continue
            p_tip = Decimal(str(pay.get("tipAmount") or "0.00"))
            p_amt = Decimal(str(pay.get("amount") or "0.00"))
            p_ref = Decimal(str((pay.get("refund") or {}).get("refundAmount") or "0.00"))
            tip += p_tip
            refunded += p_ref
            payments_out.append(
                {
                    "payment_id": str(pay.get("guid") or ""),
                    "check_id": str(chk.get("guid") or "") or None,
                    "payment_type": str(pay.get("type") or "OTHER").upper(),
                    "card_type": str(pay.get("cardType") or "") or None,
                    "last4": str(pay.get("last4Digits") or "")[-4:] or None,
                    "amount": str(p_amt.quantize(CENT)),
                    "tip": str(p_tip.quantize(CENT)),
                    "gratuity": "0.00",
                    "total": str((p_amt + p_tip).quantize(CENT)),
                    "status": str(pay.get("paymentStatus") or "CAPTURED").upper(),
                    "refund_status": str(pay.get("refundStatus") or "") or None,
                    "refund_amount": str(p_ref.quantize(CENT)),
                    "voided": bool(pay.get("voidInfo")),
                }
            )

    is_voided = bool(raw_order.get("voided")) or bool(raw_order.get("deleted"))
    venta_bruta = (subtotal + tax + gratuity).quantize(CENT, rounding=ROUND_HALF_UP)
    is_refunded = refunded > Decimal("0.00")
    if is_voided:
        status = "VOIDED"
        venta_efectiva = Decimal("0.00")
        tip_efectiva = Decimal("0.00")
    elif refunded >= venta_bruta and refunded > Decimal("0.00"):
        status = "REFUNDED"
        venta_efectiva = Decimal("0.00")
        tip_efectiva = Decimal("0.00")
    elif refunded > Decimal("0.00"):
        status = "PARTIALLY_REFUNDED"
        venta_efectiva = max(Decimal("0.00"), venta_bruta - refunded).quantize(CENT, rounding=ROUND_HALF_UP)
        tip_efectiva = tip.quantize(CENT, rounding=ROUND_HALF_UP)
    else:
        status = "CLOSED"
        venta_efectiva = venta_bruta
        tip_efectiva = tip.quantize(CENT, rounding=ROUND_HALF_UP)

    order_obj = ToastNormalizedOrder(
        source_channel=ToastChannel.OFFICIAL_API.value,
        export_order_id=export_id,
        order_guid=order_guid,
        order_number=order_number,
        location_name_or_id=str(raw_order.get("restaurantName") or unidad_negocio_pk),
        restaurant_guid=str(raw_order.get("restaurantGuid") or "").strip().lower() or None,
        opened_at_utc=opened_utc,
        closed_at_utc=closed_utc,
        modified_at_utc=modified_utc,
        fecha_operacion=fecha_op,
        currency=str(raw_order.get("currency") or default_currency).strip().upper(),
        status=status,
        is_voided=is_voided,
        is_refunded=is_refunded,
        pax=int(raw_order.get("numberOfGuests") or 0),
        dining_option=str((raw_order.get("diningOption") or {}).get("name") or "") or None,
        revenue_center=str((raw_order.get("revenueCenter") or {}).get("name") or "") or None,
        order_source=str(raw_order.get("source") or "API") or None,
        server_name=None,
        subtotal_sin_iva=subtotal.quantize(CENT, rounding=ROUND_HALF_UP),
        descuentos_total=discount.quantize(CENT, rounding=ROUND_HALF_UP),
        impuestos_total=tax.quantize(CENT, rounding=ROUND_HALF_UP),
        cargos_servicio_total=gratuity.quantize(CENT, rounding=ROUND_HALF_UP),
        ventas_total_con_iva=venta_efectiva,
        propinas_total=tip_efectiva,
        monto_devuelto_total=refunded.quantize(CENT, rounding=ROUND_HALF_UP),
        total_cobrado_con_propina=(venta_efectiva + tip_efectiva).quantize(CENT, rounding=ROUND_HALF_UP),
        items=tuple(items_out),
        modifiers=tuple(mods_out),
        payments=tuple(payments_out),
    )
    payload_bytes = json.dumps(
        order_obj.canonical_payload_dict(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return ToastNormalizedOrder(
        **{**order_obj.__dict__, "content_hash": hashlib.sha256(payload_bytes).hexdigest()}
    )


class ToastUniversalRobot:
    """Orquestador autonomo Toast POS (multicanal, SQL-first, idempotente y recuperable)."""

    def __init__(
        self,
        config: ToastRobotConfig,
        *,
        homologator: Optional[ToastMultichannelHomologator] = None,
        quota_guard: Optional[ToastQuotaGuard] = None,
        sftp_adapter: Optional[ToastSftpChannelAdapter] = None,
        api_adapter: Optional[ToastOfficialApiChannelAdapter] = None,
        sql_cursor_factory: Optional[Callable[[], Any]] = None,
        health_persister: Optional[Callable[..., None]] = None,
        alert_emitter: Optional[Callable[[Dict[str, Any]], None]] = None,
        operational_date_resolver: Optional[Callable[[str, datetime], date]] = None,
        clock_utc: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.config = config
        self.homologator = homologator or ToastMultichannelHomologator()
        self.quota_guard = quota_guard or ToastQuotaGuard()
        self.sftp_adapter = sftp_adapter
        self.api_adapter = api_adapter
        self._sql_cursor_factory = sql_cursor_factory
        self._health_persister = health_persister
        self._alert_emitter = alert_emitter
        self._operational_date_resolver = operational_date_resolver
        self._clock_utc = clock_utc

        # Estado de ejecucion y control de concurrencia por unidad/conexion
        self._run_lock = threading.Lock()
        self._processed_bundle_hashes: set[str] = set()
        self._checkpoints: Dict[str, ToastExecutionCheckpoint] = {}
        self._last_success_utc: Optional[datetime] = None
        self._last_error_code: Optional[str] = None
        self._last_error_message: Optional[str] = None
        self._in_memory_sales_store: Dict[str, Dict[str, Any]] = {}
        self._in_memory_orders_store: Dict[str, ToastNormalizedOrder] = {}

    def select_channel(self) -> ToastChannelDecision:
        return select_toast_channel(self.config.policy)

    def pause_run(self, sync_run_id: str) -> ToastExecutionCheckpoint:
        cp = self._checkpoints.get(sync_run_id)
        if cp is None:
            raise KeyError(f"Ejecucion Toast no encontrada: {sync_run_id}")
        cp.pause_requested = True
        cp.status = "PAUSED"
        cp.updated_at_utc = self._clock_utc().isoformat()
        return cp

    def resume_run(self, sync_run_id: str) -> ToastExecutionCheckpoint:
        cp = self._checkpoints.get(sync_run_id)
        if cp is None:
            raise KeyError(f"Ejecucion Toast no encontrada: {sync_run_id}")
        if cp.cancel_requested:
            raise ToastChannelError("NO_SE_PUEDE_REANUDAR_EJECUCION_CANCELADA")
        cp.pause_requested = False
        cp.status = "RUNNING"
        cp.updated_at_utc = self._clock_utc().isoformat()
        return cp

    def cancel_run(self, sync_run_id: str) -> ToastExecutionCheckpoint:
        cp = self._checkpoints.get(sync_run_id)
        if cp is None:
            raise KeyError(f"Ejecucion Toast no encontrada: {sync_run_id}")
        cp.cancel_requested = True
        cp.status = "CANCELLED"
        cp.updated_at_utc = self._clock_utc().isoformat()
        return cp

    def get_checkpoint(self, sync_run_id: str) -> Optional[ToastExecutionCheckpoint]:
        return self._checkpoints.get(sync_run_id)

    def get_status(self) -> Dict[str, Any]:
        decision = self.select_channel()
        freshness = evaluate_data_freshness(
            self._last_success_utc,
            now_utc=self._clock_utc(),
            fresh_sla_hours=self.config.fresh_sla_hours,
        )
        return {
            "connection_id": self.config.policy.connection_id,
            "empresa_id": self.config.policy.empresa_id,
            "unidad_negocio_pk": self.config.policy.unidad_negocio_pk,
            "unidad_codigo": self.config.unidad_codigo,
            "environment": self.config.policy.environment,
            "connection_state": (
                "CONNECTED"
                if self._last_success_utc and not self._last_error_code
                else ("ERROR" if self._last_error_code else "CONFIGURED_IDLE")
            ),
            "selected_channel": decision.selected_channel.value,
            "zero_cost_guaranteed": decision.zero_cost_guaranteed,
            "requires_commercial_confirmation": decision.requires_commercial_confirmation,
            "channel_reason_code": decision.reason_code,
            "channel_reason_human_es": decision.reason_human_es,
            "blocked_channels": dict(decision.blocked_channels),
            "sftp_retention_days": TOAST_SFTP_RETENTION_DAYS,
            "last_success_utc": self._last_success_utc.isoformat() if self._last_success_utc else None,
            "last_error_code": self._last_error_code,
            "last_error_message": self._last_error_message,
            "freshness": {
                "status": freshness.status,
                "hours_since_last_success": freshness.hours_since_last_success,
                "sla_hours": freshness.sla_hours,
                "human_summary_es": freshness.human_summary_es,
            },
            "pending_homologation_incidents": len(self.homologator.incidents),
            "processed_bundles_count": len(self._processed_bundle_hashes),
            "active_checkpoints": {
                rid: json.loads(cp.to_json()) for rid, cp in self._checkpoints.items()
            },
        }

    def _emit_alert(self, alerts_bucket: List[Dict[str, Any]], *, code: str, severity: str, message_es: str, details: Optional[Dict[str, Any]] = None) -> None:
        alert = {
            "code": code,
            "severity": severity,
            "connection_id": self.config.policy.connection_id,
            "unidad_codigo": self.config.unidad_codigo,
            "message_es": message_es,
            "details": details or {},
            "timestamp_utc": self._clock_utc().isoformat(),
        }
        alerts_bucket.append(alert)
        if self._alert_emitter is not None:
            self._alert_emitter(alert)

    def _persist_orders_batch(
        self,
        orders: Sequence[ToastNormalizedOrder],
        *,
        dry_run: bool,
        reprocess_authorized: bool,
        kpi_rows_for_reconciliation: Sequence[Mapping[str, Any]] = (),
    ) -> Tuple[int, int, int, int, List[ToastHomologationIncident], List[Dict[str, Any]], ToastCommercialReconciliationReport]:
        inserted = 0
        updated = 0
        unchanged = 0
        blocked = 0
        new_incidents: List[ToastHomologationIncident] = []
        preview_records: List[Dict[str, Any]] = []
        accepted_orders: List[ToastNormalizedOrder] = []

        cursor = None
        conn = None
        if not dry_run and self._sql_cursor_factory is not None:
            conn_or_cur = self._sql_cursor_factory()
            if hasattr(conn_or_cur, "cursor") and callable(conn_or_cur.cursor):
                conn = conn_or_cur
                cursor = conn.cursor()
            else:
                cursor = conn_or_cur

        try:
            for order in orders:
                decision = self.homologator.resolve_order(
                    order,
                    empresa_id=self.config.policy.empresa_id,
                    unidad_negocio_pk=self.config.policy.unidad_negocio_pk,
                    conexion_id=self.config.policy.connection_id,
                )
                if not decision.accepted or not decision.canonical_sale_id:
                    blocked += 1
                    if decision.incident is not None:
                        new_incidents.append(decision.incident)
                    continue

                sale_id = decision.canonical_sale_id
                accepted_orders.append(order)
                record = build_toast_sync_sales_record(
                    order,
                    canonical_sale_id=sale_id,
                    empresa_id=self.config.policy.empresa_id,
                    unidad_negocio_pk=self.config.policy.unidad_negocio_pk,
                    unidad_codigo=self.config.unidad_codigo,
                    conexion_id=self.config.policy.connection_id,
                )
                if len(preview_records) < 25:
                    preview_records.append(
                        {
                            "id": record["id"],
                            "IdTransaccion": record["IdTransaccion"],
                            "NumeroTicket": record["NumeroTicket"],
                            "UnidadNegocio": record["UnidadNegocio"],
                            "total": str(record["total"]),
                            "currency": record["currency"],
                            "status": record["status"],
                            "Pax": record["Pax"],
                            "fecha_operacion": order.fecha_operacion.isoformat(),
                            "match_basis": decision.match_basis,
                        }
                    )

                if dry_run:
                    continue

                if cursor is not None:
                    res: ToastPersistenceResult = upsert_toast_order_atomic(
                        cursor,
                        record,
                        force_reprocess=reprocess_authorized,
                    )
                    if res.action == "INSERTED":
                        inserted += 1
                    elif res.action == "UPDATED":
                        updated += 1
                    else:
                        unchanged += 1
                else:
                    # Almacenamiento determinista en memoria para pruebas sinteticas sin SQL writer vivo
                    prev = self._in_memory_sales_store.get(sale_id)
                    if prev is None:
                        self._in_memory_sales_store[sale_id] = record
                        self._in_memory_orders_store[sale_id] = order
                        inserted += 1
                    elif prev["sync_hash"] == record["sync_hash"] and not reprocess_authorized:
                        unchanged += 1
                    elif (
                        prev["last_modified"] is not None
                        and record["last_modified"] < prev["last_modified"]
                        and not reprocess_authorized
                    ):
                        unchanged += 1
                    else:
                        self._in_memory_sales_store[sale_id] = record
                        self._in_memory_orders_store[sale_id] = order
                        updated += 1

            if conn is not None:
                conn.commit()
        except Exception:
            if conn is not None:
                conn.rollback()
            raise
        finally:
            if conn is not None and hasattr(conn, "close"):
                conn.close()

        reconciliation = reconcile_toast_sales_with_kpis(
            unidad_codigo=self.config.unidad_codigo,
            orders=accepted_orders,
            kpi_rows=kpi_rows_for_reconciliation,
        )
        return inserted, updated, unchanged, blocked, new_incidents, preview_records, reconciliation

    def import_manual_bundle(
        self,
        files: Mapping[str, bytes],
        *,
        dry_run: bool = False,
        require_complete_bundle: bool = False,
        reprocess_authorized: bool = False,
        kpi_rows_for_reconciliation: Sequence[Mapping[str, Any]] = (),
        sync_run_id: Optional[str] = None,
    ) -> ToastRobotRunResult:
        """Procesa un paquete manual CSV/Excel (Canal A costo cero) por el pipeline canonico."""
        if not self._run_lock.acquire(blocking=False):
            raise ToastChannelError("TOAST_CONCURRENT_EXECUTION_IN_PROGRESS")

        run_id = sync_run_id or f"TST-MAN-{uuid.uuid4().hex[:12].upper()}"
        decision = self.select_channel()
        alerts: List[Dict[str, Any]] = []
        try:
            bundle: ToastExportBundle = parse_toast_export_bundle(
                files,
                unidad_negocio_pk=self.config.policy.unidad_negocio_pk,
                timezone_iana=self.config.timezone_iana,
                default_currency=self.config.default_currency,
                source_channel=ToastChannel.MANUAL_EXPORT.value,
                require_complete_bundle=require_complete_bundle,
                operational_date_resolver=self._operational_date_resolver,
                reference_now_utc=self._clock_utc(),
            )

            if bundle.bundle_sha256 in self._processed_bundle_hashes and not reprocess_authorized and not dry_run:
                self._emit_alert(
                    alerts,
                    code="DUPLICATE_BUNDLE_SKIPPED",
                    severity="INFO",
                    message_es=(
                        "Estos archivos ya fueron importados previamente (mismo SHA-256). "
                        "Se omitieron para evitar duplicados; usa reprocesamiento autorizado si necesitas recargarlos."
                    ),
                    details={"bundle_sha256": bundle.bundle_sha256},
                )
                return ToastRobotRunResult(
                    sync_run_id=run_id,
                    ok=True,
                    status="DUPLICATE_SKIPPED",
                    channel_decision=decision,
                    records_processed=len(bundle.orders),
                    records_inserted=0,
                    records_updated=0,
                    records_unchanged=len(bundle.orders),
                    records_blocked_homologation=0,
                    records_errored=0,
                    bundle_hashes=(bundle.bundle_sha256,),
                    warnings=bundle.warnings + ("ARCHIVO_DUPLICADO_OMITIDO",),
                    alerts=tuple(alerts),
                )

            if bundle.expiry_assessment.get("action_required"):
                self._emit_alert(
                    alerts,
                    code="TOAST_EXPORT_EXPIRY_RISK",
                    severity="WARNING",
                    message_es=(
                        f"Atencion: los archivos corresponden a fechas proximas o fuera de la ventana de "
                        f"{TOAST_SFTP_RETENTION_DAYS} dias de retencion de Toast ({bundle.expiry_assessment.get('status')})."
                    ),
                    details=bundle.expiry_assessment,
                )

            inserted, updated, unchanged, blocked, incidents, preview, reconciliation = (
                self._persist_orders_batch(
                    bundle.orders,
                    dry_run=dry_run,
                    reprocess_authorized=reprocess_authorized,
                    kpi_rows_for_reconciliation=kpi_rows_for_reconciliation,
                )
            )
            if blocked > 0:
                self._emit_alert(
                    alerts,
                    code="HOMOLOGATION_INCIDENTS_DETECTED",
                    severity="WARNING",
                    message_es=(
                        f"Se detuvieron {blocked} orden(es) por ambiguedad o conflicto de homologacion "
                        "para proteger la integridad comercial."
                    ),
                    details={"blocked_count": blocked},
                )

            if not dry_run:
                self._processed_bundle_hashes.add(bundle.bundle_sha256)
                self._last_success_utc = self._clock_utc()
                self._last_error_code = None
                self._last_error_message = None
                if self._health_persister is not None:
                    self._health_persister(
                        self.config.policy.connection_id,
                        success=True,
                        latency_ms=0,
                        checked_at_utc=self._last_success_utc,
                    )

            status = "DRY_RUN_OK" if dry_run else ("PARTIAL" if blocked > 0 else "COMPLETED")
            return ToastRobotRunResult(
                sync_run_id=run_id,
                ok=True,
                status=status,
                channel_decision=decision,
                records_processed=len(bundle.orders),
                records_inserted=inserted,
                records_updated=updated,
                records_unchanged=unchanged,
                records_blocked_homologation=blocked,
                records_errored=0,
                bundle_hashes=(bundle.bundle_sha256,),
                warnings=bundle.warnings,
                alerts=tuple(alerts),
                incidents=tuple(incidents),
                reconciliation=reconciliation,
                persisted_records_preview=tuple(preview),
            )
        except Exception as exc:
            self._last_error_code = type(exc).__name__
            self._last_error_message = str(exc)[:500]
            self._emit_alert(
                alerts,
                code="TOAST_IMPORT_ERROR",
                severity="ERROR",
                message_es=f"No se pudieron procesar los archivos Toast: {exc}",
            )
            if self._health_persister is not None and not dry_run:
                self._health_persister(
                    self.config.policy.connection_id,
                    success=False,
                    error_code=self._last_error_code,
                    error_message=self._last_error_message,
                    checked_at_utc=self._clock_utc(),
                )
            return ToastRobotRunResult(
                sync_run_id=run_id,
                ok=False,
                status="FAILED",
                channel_decision=decision,
                records_processed=0,
                records_inserted=0,
                records_updated=0,
                records_unchanged=0,
                records_blocked_homologation=0,
                records_errored=1,
                alerts=tuple(alerts),
                error_code=self._last_error_code,
                error_message=self._last_error_message,
            )
        finally:
            self._run_lock.release()

    def run_sync(
        self,
        *,
        date_from: date,
        date_to: date,
        dry_run: bool = False,
        reprocess_authorized: bool = False,
        resume_from_run_id: Optional[str] = None,
        kpi_rows_for_reconciliation: Sequence[Mapping[str, Any]] = (),
    ) -> ToastRobotRunResult:
        """Ejecuta sincronizacion incremental o historica con checkpoints y recuperacion."""
        if not self._run_lock.acquire(blocking=False):
            raise ToastChannelError("TOAST_CONCURRENT_EXECUTION_IN_PROGRESS")

        decision = self.select_channel()
        blocks = split_toast_date_range(
            date_from,
            date_to,
            max_days_per_block=self.config.max_days_per_block,
        )

        if resume_from_run_id and resume_from_run_id in self._checkpoints:
            checkpoint = self._checkpoints[resume_from_run_id]
            run_id = resume_from_run_id
            if checkpoint.cancel_requested:
                self._run_lock.release()
                return ToastRobotRunResult(
                    sync_run_id=run_id,
                    ok=False,
                    status="CANCELLED",
                    channel_decision=decision,
                    records_processed=0,
                    records_inserted=0,
                    records_updated=0,
                    records_unchanged=0,
                    records_blocked_homologation=0,
                    records_errored=0,
                    checkpoint=checkpoint,
                )
            checkpoint.pause_requested = False
            checkpoint.status = "RUNNING"
        else:
            run_id = f"TST-SYNC-{uuid.uuid4().hex[:12].upper()}"
            checkpoint = ToastExecutionCheckpoint(
                sync_run_id=run_id,
                connection_id=self.config.policy.connection_id,
                unidad_codigo=self.config.unidad_codigo,
                channel=decision.selected_channel.value,
                date_from=date_from,
                date_to=date_to,
                updated_at_utc=self._clock_utc().isoformat(),
            )
            self._checkpoints[run_id] = checkpoint

        alerts: List[Dict[str, Any]] = []
        warnings: List[str] = []
        bundle_hashes: List[str] = []
        all_incidents: List[ToastHomologationIncident] = []
        all_preview: List[Dict[str, Any]] = []
        all_accepted_orders: List[ToastNormalizedOrder] = []

        total_processed = 0
        total_inserted = 0
        total_updated = 0
        total_unchanged = 0
        total_blocked = 0

        try:
            if decision.selected_channel == ToastChannel.MANUAL_EXPORT:
                checkpoint.status = "PAUSED"
                checkpoint.updated_at_utc = self._clock_utc().isoformat()
                return ToastRobotRunResult(
                    sync_run_id=run_id,
                    ok=True,
                    status="AWAITING_MANUAL_EXPORT",
                    channel_decision=decision,
                    records_processed=0,
                    records_inserted=0,
                    records_updated=0,
                    records_unchanged=0,
                    records_blocked_homologation=0,
                    records_errored=0,
                    warnings=("CANAL_A_MANUAL_ACTIVO_SUBIR_ARCHIVOS_CSV_EXCEL",),
                    checkpoint=checkpoint,
                )

            for block in blocks:
                if block.number in checkpoint.completed_blocks:
                    continue
                if checkpoint.cancel_requested:
                    checkpoint.status = "CANCELLED"
                    checkpoint.updated_at_utc = self._clock_utc().isoformat()
                    return ToastRobotRunResult(
                        sync_run_id=run_id,
                        ok=False,
                        status="CANCELLED",
                        channel_decision=decision,
                        records_processed=total_processed,
                        records_inserted=total_inserted,
                        records_updated=total_updated,
                        records_unchanged=total_unchanged,
                        records_blocked_homologation=total_blocked,
                        records_errored=0,
                        bundle_hashes=tuple(bundle_hashes),
                        warnings=tuple(warnings),
                        alerts=tuple(alerts),
                        incidents=tuple(all_incidents),
                        checkpoint=checkpoint,
                    )
                if checkpoint.pause_requested:
                    checkpoint.status = "PAUSED"
                    checkpoint.updated_at_utc = self._clock_utc().isoformat()
                    return ToastRobotRunResult(
                        sync_run_id=run_id,
                        ok=True,
                        status="PAUSED",
                        channel_decision=decision,
                        records_processed=total_processed,
                        records_inserted=total_inserted,
                        records_updated=total_updated,
                        records_unchanged=total_unchanged,
                        records_blocked_homologation=total_blocked,
                        records_errored=0,
                        bundle_hashes=tuple(bundle_hashes),
                        warnings=tuple(warnings),
                        alerts=tuple(alerts),
                        incidents=tuple(all_incidents),
                        checkpoint=checkpoint,
                    )

                block_orders: List[ToastNormalizedOrder] = []
                last_exc: Optional[Exception] = None
                for attempt in range(1, self.config.max_retries_per_block + 2):
                    checkpoint.attempts += 1
                    try:
                        self.quota_guard.consume(self.config.policy.connection_id)
                        if decision.selected_channel == ToastChannel.SFTP_EXPORT:
                            if self.sftp_adapter is None:
                                raise ToastChannelError("SFTP_ADAPTER_NO_INYECTADO")
                            cursor_day = block.date_from
                            while cursor_day <= block.date_to:
                                files_map = self.sftp_adapter.fetch_business_day_files(
                                    cursor_day.strftime("%Y%m%d")
                                )
                                if files_map:
                                    b = parse_toast_export_bundle(
                                        files_map,
                                        unidad_negocio_pk=self.config.policy.unidad_negocio_pk,
                                        timezone_iana=self.config.timezone_iana,
                                        default_currency=self.config.default_currency,
                                        source_channel=ToastChannel.SFTP_EXPORT.value,
                                        operational_date_resolver=self._operational_date_resolver,
                                        reference_now_utc=self._clock_utc(),
                                    )
                                    bundle_hashes.append(b.bundle_sha256)
                                    warnings.extend(b.warnings)
                                    block_orders.extend(b.orders)
                                cursor_day += timedelta(days=1)
                        elif decision.selected_channel == ToastChannel.OFFICIAL_API:
                            if self.api_adapter is None:
                                raise ToastChannelError("API_ADAPTER_NO_INYECTADO")
                            start_dt = datetime(
                                block.date_from.year,
                                block.date_from.month,
                                block.date_from.day,
                                tzinfo=timezone.utc,
                            )
                            end_date_excl = block.date_to + timedelta(days=1)
                            end_dt = datetime(
                                end_date_excl.year,
                                end_date_excl.month,
                                end_date_excl.day,
                                tzinfo=timezone.utc,
                            )
                            raw_orders = self.api_adapter.fetch_orders_window(
                                start=start_dt,
                                end=end_dt,
                                max_window=timedelta(days=self.config.max_days_per_block),
                            )
                            for raw in raw_orders:
                                block_orders.append(
                                    normalize_toast_api_order(
                                        raw,
                                        unidad_negocio_pk=self.config.policy.unidad_negocio_pk,
                                        timezone_iana=self.config.timezone_iana,
                                        default_currency=self.config.default_currency,
                                        operational_date_resolver=self._operational_date_resolver,
                                    )
                                )
                        else:
                            raise ToastChannelError(
                                f"CANAL_NO_IMPLEMENTADO:{decision.selected_channel.value}"
                            )
                        last_exc = None
                        break
                    except Exception as exc:
                        last_exc = exc
                        block_orders = []
                        if attempt > self.config.max_retries_per_block:
                            break

                if last_exc is not None:
                    checkpoint.failed_block = block.number
                    checkpoint.status = "FAILED"
                    checkpoint.updated_at_utc = self._clock_utc().isoformat()
                    self._last_error_code = type(last_exc).__name__
                    self._last_error_message = str(last_exc)[:500]
                    self._emit_alert(
                        alerts,
                        code="TOAST_SYNC_BLOCK_FAILED",
                        severity="ERROR",
                        message_es=(
                            f"Fallo el bloque {block.number}/{block.total} "
                            f"({block.date_from}..{block.date_to}): {last_exc}. "
                            "Se guardo checkpoint para reanudar sin duplicar bloques completados."
                        ),
                        details={"block": block.number, "sync_run_id": run_id},
                    )
                    if self._health_persister is not None and not dry_run:
                        self._health_persister(
                            self.config.policy.connection_id,
                            success=False,
                            error_code=self._last_error_code,
                            error_message=self._last_error_message,
                            checked_at_utc=self._clock_utc(),
                        )
                    return ToastRobotRunResult(
                        sync_run_id=run_id,
                        ok=False,
                        status="FAILED",
                        channel_decision=decision,
                        records_processed=total_processed,
                        records_inserted=total_inserted,
                        records_updated=total_updated,
                        records_unchanged=total_unchanged,
                        records_blocked_homologation=total_blocked,
                        records_errored=1,
                        bundle_hashes=tuple(bundle_hashes),
                        warnings=tuple(warnings),
                        alerts=tuple(alerts),
                        incidents=tuple(all_incidents),
                        checkpoint=checkpoint,
                        error_code=self._last_error_code,
                        error_message=self._last_error_message,
                    )

                ins, upd, unch, blk, incs, prev, _ = self._persist_orders_batch(
                    block_orders,
                    dry_run=dry_run,
                    reprocess_authorized=reprocess_authorized,
                )
                total_processed += len(block_orders)
                total_inserted += ins
                total_updated += upd
                total_unchanged += unch
                total_blocked += blk
                all_incidents.extend(incs)
                all_preview.extend(prev[: max(0, 25 - len(all_preview))])
                all_accepted_orders.extend(block_orders)

                checkpoint.completed_blocks.append(block.number)
                checkpoint.failed_block = None
                checkpoint.last_completed_date = block.date_to
                checkpoint.updated_at_utc = self._clock_utc().isoformat()

            reconciliation = reconcile_toast_sales_with_kpis(
                unidad_codigo=self.config.unidad_codigo,
                orders=all_accepted_orders,
                kpi_rows=kpi_rows_for_reconciliation,
            )

            checkpoint.status = "COMPLETED"
            checkpoint.updated_at_utc = self._clock_utc().isoformat()
            if not dry_run:
                self._last_success_utc = self._clock_utc()
                self._last_error_code = None
                self._last_error_message = None
                if self._health_persister is not None:
                    self._health_persister(
                        self.config.policy.connection_id,
                        success=True,
                        latency_ms=0,
                        checked_at_utc=self._last_success_utc,
                    )

            final_status = "DRY_RUN_OK" if dry_run else ("PARTIAL" if total_blocked > 0 else "COMPLETED")
            return ToastRobotRunResult(
                sync_run_id=run_id,
                ok=True,
                status=final_status,
                channel_decision=decision,
                records_processed=total_processed,
                records_inserted=total_inserted,
                records_updated=total_updated,
                records_unchanged=total_unchanged,
                records_blocked_homologation=total_blocked,
                records_errored=0,
                bundle_hashes=tuple(bundle_hashes),
                warnings=tuple(warnings),
                alerts=tuple(alerts),
                incidents=tuple(all_incidents),
                checkpoint=checkpoint,
                reconciliation=reconciliation,
                persisted_records_preview=tuple(all_preview),
            )
        finally:
            self._run_lock.release()
