"""Recepcion, validacion y normalizacion de archivos Toast Data Exports (CSV y Excel).

Esquemas oficiales soportados:
- OrderDetails.csv
- PaymentDetails.csv
- ItemSelectionDetails.csv
- ModifiersSelectionDetails.csv

Garantias:
- Integridad y completitud de paquete (deteccion de archivos faltantes y huerfanos).
- Deteccion de duplicados por hash SHA-256 de contenido.
- Deteccion de cambios de formato / schema drift reutilizando `compute_schema_fingerprint`.
- Codificacion robusta (UTF-8, UTF-8-BOM, CP1252/Latin-1) y soporte XLSX via openpyxl.
- Precision financiera estricta con `Decimal` (sin float para importes).
- Manejo explicito de zonas horarias IANA y calculo de `fecha_operacion` canonica.
- Alerta de vencimiento de exportaciones antes de la ventana de 7 dias de Toast SFTP.
- Conciliacion de modificaciones posteriores, cancelaciones (voids) y devoluciones (refunds).
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from modules.integrations_center.homologation import compute_schema_fingerprint

TOAST_CORE_EXPORT_FILES = (
    "OrderDetails.csv",
    "PaymentDetails.csv",
    "ItemSelectionDetails.csv",
    "ModifiersSelectionDetails.csv",
)

MAX_TOAST_FILE_BYTES = 50 * 1024 * 1024  # 50 MB cota segura por archivo
CENT = Decimal("0.01")

# Definicion canonica de columnas requeridas + alias oficiales conocidos de Toast Web / Data Exports
FILE_SCHEMA_SPECS: Dict[str, Dict[str, Any]] = {
    "OrderDetails": {
        "required": {
            "order_id": ("Order Id", "Order ID", "order_id", "Order GUID", "Order Guid"),
            "order_number": ("Order #", "Order Number", "order_number", "Check #"),
            "opened": ("Opened", "Opened Date", "Opened Date/Time", "Order Date"),
            "amount": ("Amount", "Subtotal", "Sub Total", "Net Sales"),
            "tax": ("Tax", "Tax Amount"),
            "total": ("Total", "Total Amount"),
        },
        "optional": {
            "location": ("Location", "Restaurant", "Location Name", "Location ID", "Restaurant ID"),
            "paid": ("Paid", "Paid Date"),
            "closed": ("Closed", "Closed Date", "Closed Date/Time"),
            "modified": ("Modified Date", "Last Modified", "Updated Date"),
            "discount": ("Discount Amount", "Discount", "Discounts"),
            "tip": ("Tip", "Tip Amount"),
            "gratuity": ("Gratuity", "Service Charge", "Service Charges"),
            "voided": ("Voided", "Void", "Void?"),
            "guests": ("# of Guests", "Number of Guests", "Guests", "Pax", "Guest Count"),
            "dining_option": ("Dining Option", "Service Type", "Order Type"),
            "revenue_center": ("Revenue Center",),
            "order_source": ("Order Source", "Source"),
            "server": ("Server", "Employee", "Server Name"),
            "table": ("Table",),
            "currency": ("Currency", "Currency Code"),
            "order_guid": ("Order GUID", "Order Guid", "GUID"),
            "restaurant_guid": ("Restaurant GUID", "Location GUID"),
        },
    },
    "PaymentDetails": {
        "required": {
            "payment_id": ("Payment Id", "Payment ID", "payment_id", "Payment GUID"),
            "order_id": ("Order Id", "Order ID", "order_id", "Order GUID"),
            "payment_type": ("Type", "Payment Type", "Tender Type"),
            "amount": ("Amount", "Amount Paid"),
            "total": ("Total",),
        },
        "optional": {
            "location": ("Location", "Restaurant", "Location ID"),
            "order_number": ("Order #", "Order Number"),
            "check_id": ("Check Id", "Check ID"),
            "check_number": ("Check #", "Check Number"),
            "paid_date": ("Paid Date", "Order Date", "Payment Date"),
            "card_type": ("Card Type", "Card Brand"),
            "last4": ("Last 4 Card Digits", "Last 4"),
            "tip": ("Tip", "Tip Amount"),
            "gratuity": ("Gratuity",),
            "status": ("Status", "Payment Status"),
            "refund_status": ("Refund Status",),
            "refund_amount": ("Refund Amount", "Refunded Amount"),
            "void_user": ("Void User", "Voided By"),
            "void_date": ("Void Date",),
            "currency": ("Currency",),
        },
    },
    "ItemSelectionDetails": {
        "required": {
            "order_id": ("Order Id", "Order ID", "order_id", "Order GUID"),
            "menu_item": ("Menu Item", "Item Name", "Selection"),
            "qty": ("Qty", "Quantity"),
            "gross_price": ("Gross Price", "Price", "Gross Amount"),
            "net_price": ("Net Price", "Net Amount"),
        },
        "optional": {
            "location": ("Location", "Restaurant", "Location ID"),
            "order_number": ("Order #", "Order Number"),
            "selection_id": ("Item Selection Id", "Selection ID", "Selection Id", "Item Selection GUID"),
            "menu_group": ("Menu Group", "Item Group"),
            "sales_category": ("Sales Category", "Reporting Category"),
            "discount": ("Discount", "Discount Amount", "Discounts"),
            "tax": ("Tax", "Tax Amount"),
            "voided": ("Void?", "Voided", "Void"),
            "void_reason": ("Void Reason",),
            "sent_date": ("Sent Date", "Order Date"),
            "sku": ("SKU", "Item Code"),
            "deferred": ("Deferred",),
        },
    },
    "ModifiersSelectionDetails": {
        "required": {
            "order_id": ("Order Id", "Order ID", "order_id", "Order GUID"),
            "modifier": ("Modifier", "Modifier Option Name", "Option Name"),
            "qty": ("Qty", "Quantity"),
            "net_price": ("Net Price", "Additional Price", "Price"),
        },
        "optional": {
            "location": ("Location", "Restaurant", "Location ID"),
            "order_number": ("Order #", "Order Number"),
            "parent_selection_id": (
                "Parent Menu Selection Item ID",
                "Parent Item Selection ID",
                "Parent Selection Id",
            ),
            "parent_menu_item": ("Parent Menu Selection", "Parent Item"),
            "option_group": ("Option Group Name", "Modifier Group Name", "Option Group"),
            "gross_price": ("Gross Price", "Price"),
            "discount": ("Discount",),
            "voided": ("Void?", "Voided", "Void"),
            "sent_date": ("Sent Date", "Order Date"),
        },
    },
}


class ToastFileValidationError(ValueError):
    """Error estructural o de integridad en archivos Toast."""


class ToastSchemaDriftError(ToastFileValidationError):
    """Indica cambio incompatible de columnas / esquema respecto al contrato oficial."""

    def __init__(self, file_kind: str, missing_fields: Sequence[str], headers: Sequence[str]):
        self.file_kind = file_kind
        self.missing_fields = tuple(missing_fields)
        self.headers = tuple(headers)
        super().__init__(
            f"SCHEMA_DRIFT_DETECTED:{file_kind}:faltan_campos={list(missing_fields)}"
        )


@dataclass(frozen=True)
class ToastFileArtifact:
    file_kind: str
    filename: str
    sha256: str
    size_bytes: int
    encoding: str
    headers: Tuple[str, ...]
    schema_fingerprint: str
    row_count: int
    mime_type: str
    unknown_columns: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ToastNormalizedOrder:
    """Orden Toast normalizada multicanal (CSV/Excel/SFTP o API oficial)."""

    source_channel: str
    export_order_id: Optional[str]
    order_guid: Optional[str]
    order_number: str
    location_name_or_id: str
    restaurant_guid: Optional[str]
    opened_at_utc: datetime
    closed_at_utc: Optional[datetime]
    modified_at_utc: datetime
    fecha_operacion: date
    currency: str
    status: str  # CLOSED, MODIFIED, VOIDED, REFUNDED, PARTIALLY_REFUNDED
    is_voided: bool
    is_refunded: bool
    pax: int
    dining_option: Optional[str]
    revenue_center: Optional[str]
    order_source: Optional[str]
    server_name: Optional[str]
    # Precision estricta Decimal:
    # REGLA CANONICA EDARSAHUB: ventas_total = venta con IVA (sin propina).
    subtotal_sin_iva: Decimal
    descuentos_total: Decimal
    impuestos_total: Decimal
    cargos_servicio_total: Decimal
    ventas_total_con_iva: Decimal
    propinas_total: Decimal
    monto_devuelto_total: Decimal
    total_cobrado_con_propina: Decimal
    items: Tuple[Dict[str, Any], ...] = ()
    modifiers: Tuple[Dict[str, Any], ...] = ()
    payments: Tuple[Dict[str, Any], ...] = ()
    content_hash: str = ""

    def canonical_payload_dict(self) -> Dict[str, Any]:
        return {
            "source_channel": self.source_channel,
            "export_order_id": self.export_order_id,
            "order_guid": self.order_guid,
            "order_number": self.order_number,
            "location": self.location_name_or_id,
            "restaurant_guid": self.restaurant_guid,
            "opened_at_utc": self.opened_at_utc.isoformat(),
            "closed_at_utc": self.closed_at_utc.isoformat() if self.closed_at_utc else None,
            "modified_at_utc": self.modified_at_utc.isoformat(),
            "fecha_operacion": self.fecha_operacion.isoformat(),
            "currency": self.currency,
            "status": self.status,
            "is_voided": self.is_voided,
            "is_refunded": self.is_refunded,
            "pax": self.pax,
            "dining_option": self.dining_option,
            "revenue_center": self.revenue_center,
            "order_source": self.order_source,
            "server_name": self.server_name,
            "subtotal_sin_iva": str(self.subtotal_sin_iva),
            "descuentos_total": str(self.descuentos_total),
            "impuestos_total": str(self.impuestos_total),
            "cargos_servicio_total": str(self.cargos_servicio_total),
            "ventas_total_con_iva": str(self.ventas_total_con_iva),
            "propinas_total": str(self.propinas_total),
            "monto_devuelto_total": str(self.monto_devuelto_total),
            "total_cobrado_con_propina": str(self.total_cobrado_con_propina),
            "items": list(self.items),
            "modifiers": list(self.modifiers),
            "payments": list(self.payments),
        }


@dataclass(frozen=True)
class ToastExportBundle:
    completeness_status: str  # COMPLETE, INCOMPLETE_MISSING_FILES
    missing_files: Tuple[str, ...]
    artifacts: Tuple[ToastFileArtifact, ...]
    bundle_sha256: str
    orders: Tuple[ToastNormalizedOrder, ...]
    warnings: Tuple[str, ...] = ()
    orphan_payments_count: int = 0
    orphan_items_count: int = 0
    orphan_modifiers_count: int = 0
    expiry_assessment: Dict[str, Any] = field(default_factory=dict)


def compute_bytes_sha256(data: bytes) -> str:
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("Se requieren bytes para calcular SHA-256")
    return hashlib.sha256(bytes(data)).hexdigest()


def _detect_file_kind(filename: str) -> str:
    stem = str(filename or "").strip().rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    lower = stem.lower()
    if "orderdetails" in lower or "order_details" in lower:
        return "OrderDetails"
    if "paymentdetails" in lower or "payment_details" in lower:
        return "PaymentDetails"
    if "itemselectiondetails" in lower or "item_selection" in lower:
        return "ItemSelectionDetails"
    if "modifiersselectiondetails" in lower or "modifier" in lower:
        return "ModifiersSelectionDetails"
    raise ToastFileValidationError(f"ARCHIVO_TOAST_NO_RECONOCIDO:{stem}")


def _decode_csv_bytes(raw: bytes) -> Tuple[str, str]:
    if not raw:
        raise ToastFileValidationError("ARCHIVO_VACIO")
    if len(raw) > MAX_TOAST_FILE_BYTES:
        raise ToastFileValidationError("ARCHIVO_EXCEDE_TAMANO_MAXIMO")
    if b"\x00" in raw[:4096]:
        raise ToastFileValidationError("ARCHIVO_BINARIO_CORRUPTO_NO_CSV")

    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(encoding)
            return text, encoding
        except UnicodeDecodeError:
            continue
    raise ToastFileValidationError("CODIFICACION_NO_SOPORTADA")


def _read_xlsx_rows(raw: bytes) -> Tuple[List[str], List[Dict[str, Any]]]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    try:
        ws = wb.active
        rows_iter = ws.iter_rows(values_only=True)
        raw_headers = next(rows_iter, None)
        if not raw_headers:
            raise ToastFileValidationError("ARCHIVO_EXCEL_VACIO")
        headers = [str(h).strip() if h is not None else "" for h in raw_headers]
        while headers and not headers[-1]:
            headers.pop()
        if not headers:
            raise ToastFileValidationError("ARCHIVO_EXCEL_SIN_ENCABEZADOS")
        records: List[Dict[str, Any]] = []
        for values in rows_iter:
            if not values or all(v is None or str(v).strip() == "" for v in values[: len(headers)]):
                continue
            row = {
                headers[i]: ("" if i >= len(values) or values[i] is None else values[i])
                for i in range(len(headers))
                if headers[i]
            }
            records.append(row)
        return headers, records
    finally:
        wb.close()


def _read_csv_rows(raw: bytes) -> Tuple[List[str], List[Dict[str, Any]], str]:
    text, encoding = _decode_csv_bytes(raw)
    stream = io.StringIO(text)
    reader = csv.DictReader(stream)
    if not reader.fieldnames:
        raise ToastFileValidationError("CSV_SIN_ENCABEZADOS")
    headers = [str(h or "").strip() for h in reader.fieldnames if str(h or "").strip()]
    if not headers:
        raise ToastFileValidationError("CSV_SIN_ENCABEZADOS")
    rows: List[Dict[str, Any]] = []
    for raw_row in reader:
        cleaned = {
            str(k).strip(): ("" if v is None else str(v).strip())
            for k, v in raw_row.items()
            if k is not None and str(k).strip()
        }
        if not any(cleaned.values()):
            continue
        rows.append(cleaned)
    return headers, rows, encoding


def _resolve_column_map(file_kind: str, headers: Sequence[str]) -> Tuple[Dict[str, str], Tuple[str, ...]]:
    spec = FILE_SCHEMA_SPECS[file_kind]
    header_lookup = {h.strip().lower(): h.strip() for h in headers}
    col_map: Dict[str, str] = {}
    missing_required: List[str] = []
    known_lower: set[str] = set()

    for canonical, aliases in spec["required"].items():
        for a in aliases:
            known_lower.add(a.lower())
        matched = next((header_lookup[a.lower()] for a in aliases if a.lower() in header_lookup), None)
        if matched is None:
            missing_required.append(canonical)
        else:
            col_map[canonical] = matched

    for canonical, aliases in spec["optional"].items():
        for a in aliases:
            known_lower.add(a.lower())
        matched = next((header_lookup[a.lower()] for a in aliases if a.lower() in header_lookup), None)
        if matched is not None:
            col_map[canonical] = matched

    if missing_required:
        raise ToastSchemaDriftError(file_kind, missing_required, headers)

    unknown = tuple(sorted(h for h in headers if h.strip().lower() not in known_lower))
    return col_map, unknown


def _parse_decimal(value: Any, *, field_name: str, default_zero: bool = True) -> Decimal:
    if value is None or str(value).strip() == "":
        if default_zero:
            return Decimal("0.00")
        raise ToastFileValidationError(f"CAMPO_NUMERICO_VACIO:{field_name}")
    if isinstance(value, Decimal):
        return value.quantize(CENT, rounding=ROUND_HALF_UP)
    if isinstance(value, bool):
        raise ToastFileValidationError(f"TIPO_DECIMAL_INVALIDO:{field_name}")
    if isinstance(value, (int, float)):
        return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)

    raw = str(value).strip()
    negative = False
    if raw.startswith("(") and raw.endswith(")"):
        negative = True
        raw = raw[1:-1].strip()
    raw = raw.replace("$", "").replace(",", "").replace(" ", "")
    if raw in ("", "-", "--"):
        return Decimal("0.00") if default_zero else (_ for _ in ()).throw(
            ToastFileValidationError(f"CAMPO_NUMERICO_VACIO:{field_name}")
        )
    try:
        dec = Decimal(raw)
    except InvalidOperation as exc:
        raise ToastFileValidationError(f"TIPO_DECIMAL_INVALIDO:{field_name}={value!r}") from exc
    if negative:
        dec = -abs(dec)
    return dec.quantize(CENT, rounding=ROUND_HALF_UP)


def _parse_int(value: Any, *, default: int = 0) -> int:
    if value is None or str(value).strip() == "":
        return default
    if isinstance(value, bool):
        raise ToastFileValidationError("TIPO_ENTERO_INVALIDO")
    try:
        dec = Decimal(str(value).strip().replace(",", ""))
        return int(dec)
    except (InvalidOperation, ValueError) as exc:
        raise ToastFileValidationError(f"TIPO_ENTERO_INVALIDO:{value!r}") from exc


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    s = str(value or "").strip().lower()
    return s in {"true", "1", "yes", "si", "sí", "y", "void", "voided"}


def _parse_toast_datetime(value: Any, *, tz: ZoneInfo, field_name: str) -> datetime:
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=tz)
        return dt.astimezone(timezone.utc)
    s = str(value or "").strip()
    if not s:
        raise ToastFileValidationError(f"FECHA_VACIA:{field_name}")

    # ISO-8601 con Z o offset
    try:
        iso_candidate = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(timezone.utc)
    except ValueError:
        pass

    formats = (
        "%m/%d/%y %I:%M %p",
        "%m/%d/%Y %I:%M %p",
        "%m/%d/%Y %I:%M:%S %p",
        "%m/%d/%y %H:%M",
        "%m/%d/%Y %H:%M",
        "%m/%d/%Y %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%m/%d/%Y",
    )
    for fmt in formats:
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=tz)
            return dt.astimezone(timezone.utc)
        except ValueError:
            continue
    raise ToastFileValidationError(f"FORMATO_FECHA_INVALIDO:{field_name}={s!r}")


def _validate_currency(value: Any, default_currency: str) -> str:
    raw = str(value or default_currency or "").strip().upper()
    if len(raw) != 3 or not raw.isalpha():
        raise ToastFileValidationError(f"MONEDA_ISO4217_INVALIDA:{raw!r}")
    return raw


def parse_toast_file_bytes(
    filename: str,
    raw_bytes: bytes,
    *,
    expected_kind: Optional[str] = None,
) -> Tuple[ToastFileArtifact, List[Dict[str, Any]], Dict[str, str]]:
    """Valida, decodifica y calcula firma de esquema + SHA-256 de un archivo CSV o XLSX Toast."""
    file_kind = expected_kind or _detect_file_kind(filename)
    if file_kind not in FILE_SCHEMA_SPECS:
        raise ToastFileValidationError(f"TIPO_ARCHIVO_NO_SOPORTADO:{file_kind}")

    sha256 = compute_bytes_sha256(raw_bytes)
    lower_name = str(filename or "").lower()
    if lower_name.endswith(".xlsx"):
        headers, rows = _read_xlsx_rows(raw_bytes)
        encoding = "xlsx"
        mime_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        headers, rows, encoding = _read_csv_rows(raw_bytes)
        mime_type = "text/csv"

    col_map, unknown_cols = _resolve_column_map(file_kind, headers)
    fingerprint = compute_schema_fingerprint(
        transport_type="TOAST_DATA_EXPORT",
        system_type="TOAST_POS",
        system_version="export_v1",
        resources=[
            {
                "name": file_kind,
                "kind": "CSV_TABLE",
                "fields": [{"name": h, "type": "string", "nullable": True} for h in headers],
            }
        ],
    )
    artifact = ToastFileArtifact(
        file_kind=file_kind,
        filename=str(filename).rsplit("/", 1)[-1].rsplit("\\", 1)[-1],
        sha256=sha256,
        size_bytes=len(raw_bytes),
        encoding=encoding,
        headers=tuple(headers),
        schema_fingerprint=fingerprint,
        row_count=len(rows),
        mime_type=mime_type,
        unknown_columns=unknown_cols,
    )
    return artifact, rows, col_map


def assess_export_expiry_risk(
    business_dates: Iterable[date],
    *,
    reference_now_utc: Optional[datetime] = None,
    retention_days: int = 7,
) -> Dict[str, Any]:
    """Evalua el riesgo de vencimiento frente a la ventana de 7 dias de Toast SFTP."""
    now = reference_now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("reference_now_utc debe incluir zona horaria")
    today_utc = now.astimezone(timezone.utc).date()
    dates = sorted(set(business_dates))
    if not dates:
        return {
            "status": "NO_DATES",
            "retention_days": retention_days,
            "oldest_business_date": None,
            "days_remaining_min": None,
            "action_required": False,
        }
    oldest = dates[0]
    age_days = (today_utc - oldest).days
    days_remaining = retention_days - age_days
    if days_remaining <= 0:
        status = "EXPIRED_IN_SFTP_WINDOW"
        action = True
    elif days_remaining <= 2:
        status = "EXPIRY_RISK_CRITICAL"
        action = True
    else:
        status = "WITHIN_RETENTION_WINDOW"
        action = False
    return {
        "status": status,
        "retention_days": retention_days,
        "oldest_business_date": oldest.isoformat(),
        "newest_business_date": dates[-1].isoformat(),
        "age_days": age_days,
        "days_remaining_min": days_remaining,
        "action_required": action,
    }


def _default_operational_date(dt_utc: datetime, tz: ZoneInfo) -> date:
    """Fallback determinista de fecha operativa cuando el caller no inyecta turnos SQL."""
    local_dt = dt_utc.astimezone(tz)
    # Turno restaurante estandar: cierre 04:00 local (coincide con closeout default Toast)
    if local_dt.hour < 4:
        return (local_dt - timedelta(days=1)).date()
    return local_dt.date()


def parse_toast_export_bundle(
    files: Mapping[str, bytes],
    *,
    unidad_negocio_pk: str,
    timezone_iana: str = "America/Mexico_City",
    default_currency: str = "MXN",
    source_channel: str = "CHANNEL_A_MANUAL_EXPORT",
    require_complete_bundle: bool = False,
    operational_date_resolver: Optional[Callable[[str, datetime], date]] = None,
    reference_now_utc: Optional[datetime] = None,
) -> ToastExportBundle:
    """Procesa y cruza los 4 archivos oficiales Toast en ordenes comerciales canonicas."""
    if not files:
        raise ToastFileValidationError("PAQUETE_ARCHIVOS_VACIO")
    tz = ZoneInfo(timezone_iana)
    default_curr = _validate_currency(default_currency, default_currency)

    parsed_by_kind: Dict[str, Tuple[ToastFileArtifact, List[Dict[str, Any]], Dict[str, str]]] = {}
    warnings: List[str] = []

    for fname, raw in sorted(files.items()):
        artifact, rows, col_map = parse_toast_file_bytes(fname, raw)
        if artifact.file_kind in parsed_by_kind:
            raise ToastFileValidationError(f"ARCHIVO_DUPLICADO_EN_PAQUETE:{artifact.file_kind}")
        parsed_by_kind[artifact.file_kind] = (artifact, rows, col_map)
        if artifact.unknown_columns:
            warnings.append(
                f"COLUMNAS_ADICIONALES_DETECTADAS:{artifact.file_kind}:{','.join(artifact.unknown_columns[:10])}"
            )

    expected_kinds = (
        "OrderDetails",
        "PaymentDetails",
        "ItemSelectionDetails",
        "ModifiersSelectionDetails",
    )
    missing = tuple(f"{k}.csv" for k in expected_kinds if k not in parsed_by_kind)
    if "OrderDetails" not in parsed_by_kind:
        raise ToastFileValidationError("FALTA_ARCHIVO_OBLIGATORIO:OrderDetails.csv")
    if require_complete_bundle and missing:
        raise ToastFileValidationError(f"PAQUETE_INCOMPLETO:{','.join(missing)}")

    completeness = "COMPLETE" if not missing else "INCOMPLETE_MISSING_FILES"
    if missing:
        warnings.append(f"ARCHIVOS_COMPLEMENTARIOS_FALTANTES:{','.join(missing)}")

    # Indexar pagos, items y modificadores por Order Id
    payments_by_order: Dict[str, List[Dict[str, Any]]] = {}
    items_by_order: Dict[str, List[Dict[str, Any]]] = {}
    modifiers_by_order: Dict[str, List[Dict[str, Any]]] = {}

    if "PaymentDetails" in parsed_by_kind:
        _, pay_rows, pay_map = parsed_by_kind["PaymentDetails"]
        for r in pay_rows:
            oid = str(r.get(pay_map["order_id"], "")).strip()
            if not oid:
                continue
            status_val = str(r.get(pay_map.get("status", ""), "") or "PAID").strip().upper()
            refund_status = str(r.get(pay_map.get("refund_status", ""), "") or "").strip().upper()
            refund_amt = _parse_decimal(
                r.get(pay_map.get("refund_amount", ""), 0) if "refund_amount" in pay_map else 0,
                field_name="PaymentDetails.refund_amount",
            )
            amt = _parse_decimal(r.get(pay_map["amount"]), field_name="PaymentDetails.amount")
            tip = _parse_decimal(
                r.get(pay_map.get("tip", ""), 0) if "tip" in pay_map else 0,
                field_name="PaymentDetails.tip",
            )
            grat = _parse_decimal(
                r.get(pay_map.get("gratuity", ""), 0) if "gratuity" in pay_map else 0,
                field_name="PaymentDetails.gratuity",
            )
            total = _parse_decimal(r.get(pay_map["total"]), field_name="PaymentDetails.total")
            void_user = str(r.get(pay_map.get("void_user", ""), "") or "").strip() or None
            payments_by_order.setdefault(oid, []).append(
                {
                    "payment_id": str(r.get(pay_map["payment_id"], "")).strip(),
                    "check_id": str(r.get(pay_map.get("check_id", ""), "") or "").strip() or None,
                    "payment_type": str(r.get(pay_map["payment_type"], "")).strip().upper(),
                    "card_type": str(r.get(pay_map.get("card_type", ""), "") or "").strip() or None,
                    "last4": str(r.get(pay_map.get("last4", ""), "") or "").strip()[-4:] or None,
                    "amount": str(amt),
                    "tip": str(tip),
                    "gratuity": str(grat),
                    "total": str(total),
                    "status": status_val,
                    "refund_status": refund_status or None,
                    "refund_amount": str(refund_amt),
                    "voided": bool(void_user) or status_val in {"VOIDED", "VOID"},
                }
            )

    if "ItemSelectionDetails" in parsed_by_kind:
        _, item_rows, item_map = parsed_by_kind["ItemSelectionDetails"]
        for r in item_rows:
            oid = str(r.get(item_map["order_id"], "")).strip()
            if not oid:
                continue
            qty = _parse_decimal(r.get(item_map["qty"]), field_name="ItemSelectionDetails.qty")
            gross = _parse_decimal(r.get(item_map["gross_price"]), field_name="ItemSelectionDetails.gross_price")
            net = _parse_decimal(r.get(item_map["net_price"]), field_name="ItemSelectionDetails.net_price")
            disc = _parse_decimal(
                r.get(item_map.get("discount", ""), 0) if "discount" in item_map else 0,
                field_name="ItemSelectionDetails.discount",
            )
            tax = _parse_decimal(
                r.get(item_map.get("tax", ""), 0) if "tax" in item_map else 0,
                field_name="ItemSelectionDetails.tax",
            )
            items_by_order.setdefault(oid, []).append(
                {
                    "selection_id": str(r.get(item_map.get("selection_id", ""), "") or "").strip() or None,
                    "menu_item": str(r.get(item_map["menu_item"], "")).strip(),
                    "menu_group": str(r.get(item_map.get("menu_group", ""), "") or "").strip() or None,
                    "sales_category": str(r.get(item_map.get("sales_category", ""), "") or "").strip() or None,
                    "sku": str(r.get(item_map.get("sku", ""), "") or "").strip() or None,
                    "qty": str(qty),
                    "gross_price": str(gross),
                    "discount": str(disc),
                    "net_price": str(net),
                    "tax": str(tax),
                    "voided": _parse_bool(r.get(item_map.get("voided", ""), False)) if "voided" in item_map else False,
                }
            )

    if "ModifiersSelectionDetails" in parsed_by_kind:
        _, mod_rows, mod_map = parsed_by_kind["ModifiersSelectionDetails"]
        for r in mod_rows:
            oid = str(r.get(mod_map["order_id"], "")).strip()
            if not oid:
                continue
            qty = _parse_decimal(r.get(mod_map["qty"]), field_name="ModifiersSelectionDetails.qty")
            net = _parse_decimal(r.get(mod_map["net_price"]), field_name="ModifiersSelectionDetails.net_price")
            gross = _parse_decimal(
                r.get(mod_map.get("gross_price", ""), net) if "gross_price" in mod_map else net,
                field_name="ModifiersSelectionDetails.gross_price",
            )
            modifiers_by_order.setdefault(oid, []).append(
                {
                    "parent_selection_id": str(r.get(mod_map.get("parent_selection_id", ""), "") or "").strip() or None,
                    "parent_menu_item": str(r.get(mod_map.get("parent_menu_item", ""), "") or "").strip() or None,
                    "option_group": str(r.get(mod_map.get("option_group", ""), "") or "").strip() or None,
                    "modifier": str(r.get(mod_map["modifier"], "")).strip(),
                    "qty": str(qty),
                    "gross_price": str(gross),
                    "net_price": str(net),
                    "voided": _parse_bool(r.get(mod_map.get("voided", ""), False)) if "voided" in mod_map else False,
                }
            )

    # Construir ordenes normalizadas
    _, order_rows, order_map = parsed_by_kind["OrderDetails"]
    seen_order_ids: set[str] = set()
    normalized_orders: List[ToastNormalizedOrder] = []

    for r in order_rows:
        order_id = str(r.get(order_map["order_id"], "")).strip()
        if not order_id:
            raise ToastFileValidationError("ORDEN_SIN_ORDER_ID")
        if order_id in seen_order_ids:
            warnings.append(f"ORDEN_DUPLICADA_EN_MISMO_ARCHIVO:{order_id}")
            continue
        seen_order_ids.add(order_id)

        order_number = str(r.get(order_map["order_number"], "")).strip() or order_id
        opened_utc = _parse_toast_datetime(r.get(order_map["opened"]), tz=tz, field_name="OrderDetails.opened")
        closed_raw = r.get(order_map.get("closed", ""), "") if "closed" in order_map else ""
        paid_raw = r.get(order_map.get("paid", ""), "") if "paid" in order_map else ""
        modified_raw = r.get(order_map.get("modified", ""), "") if "modified" in order_map else ""

        closed_utc = (
            _parse_toast_datetime(closed_raw, tz=tz, field_name="OrderDetails.closed")
            if str(closed_raw).strip()
            else (
                _parse_toast_datetime(paid_raw, tz=tz, field_name="OrderDetails.paid")
                if str(paid_raw).strip()
                else None
            )
        )
        modified_utc = (
            _parse_toast_datetime(modified_raw, tz=tz, field_name="OrderDetails.modified")
            if str(modified_raw).strip()
            else (closed_utc or opened_utc)
        )

        # Calcular fecha_operacion canonica
        if operational_date_resolver is not None:
            fecha_op = operational_date_resolver(unidad_negocio_pk, opened_utc)
        else:
            fecha_op = _default_operational_date(opened_utc, tz)

        subtotal = _parse_decimal(r.get(order_map["amount"]), field_name="OrderDetails.amount")
        tax = _parse_decimal(r.get(order_map["tax"]), field_name="OrderDetails.tax")
        discount = _parse_decimal(
            r.get(order_map.get("discount", ""), 0) if "discount" in order_map else 0,
            field_name="OrderDetails.discount",
        )
        tip = _parse_decimal(
            r.get(order_map.get("tip", ""), 0) if "tip" in order_map else 0,
            field_name="OrderDetails.tip",
        )
        gratuity = _parse_decimal(
            r.get(order_map.get("gratuity", ""), 0) if "gratuity" in order_map else 0,
            field_name="OrderDetails.gratuity",
        )
        total_reported = _parse_decimal(r.get(order_map["total"]), field_name="OrderDetails.total")

        order_payments = tuple(payments_by_order.get(order_id, []))
        order_items = tuple(items_by_order.get(order_id, []))
        order_modifiers = tuple(modifiers_by_order.get(order_id, []))

        # Sumar devoluciones desde pagos si existen
        refunded_total = sum(
            (
                _parse_decimal(p["refund_amount"], field_name="payment.refund_amount")
                for p in order_payments
            ),
            Decimal("0.00"),
        )
        has_full_refund = any(
            (p.get("refund_status") in {"FULL", "REFUNDED"} or p.get("status") == "REFUNDED")
            for p in order_payments
        )
        has_partial_refund = any(
            p.get("refund_status") == "PARTIAL" for p in order_payments
        ) or (refunded_total > Decimal("0.00") and not has_full_refund)

        is_voided = _parse_bool(r.get(order_map.get("voided", ""), False)) if "voided" in order_map else False
        is_refunded = has_full_refund or refunded_total > Decimal("0.00")

        # Regla KPI EDARSAHUB: ventas_total = venta con IVA (excluye propina voluntaria).
        # En Toast OrderDetails: Total suele ser Amount + Tax + Tip + Gratuity.
        # Venta comercial con IVA = Amount + Tax + Gratuity (o Total - Tip), ajustada por anulacion/devolucion.
        venta_con_iva_bruta = (subtotal + tax + gratuity).quantize(CENT, rounding=ROUND_HALF_UP)
        if venta_con_iva_bruta == Decimal("0.00") and total_reported > Decimal("0.00"):
            venta_con_iva_bruta = max(Decimal("0.00"), total_reported - tip).quantize(CENT, rounding=ROUND_HALF_UP)

        if is_voided:
            status = "VOIDED"
            venta_efectiva_con_iva = Decimal("0.00")
            tip_efectiva = Decimal("0.00")
            total_cobrado = Decimal("0.00")
        elif has_full_refund or (refunded_total >= venta_con_iva_bruta and refunded_total > Decimal("0.00")):
            status = "REFUNDED"
            venta_efectiva_con_iva = Decimal("0.00")
            tip_efectiva = Decimal("0.00")
            total_cobrado = Decimal("0.00")
        elif has_partial_refund:
            status = "PARTIALLY_REFUNDED"
            venta_efectiva_con_iva = max(Decimal("0.00"), venta_con_iva_bruta - refunded_total).quantize(
                CENT, rounding=ROUND_HALF_UP
            )
            tip_efectiva = tip
            total_cobrado = (venta_efectiva_con_iva + tip_efectiva).quantize(CENT, rounding=ROUND_HALF_UP)
        else:
            status = "CLOSED"
            venta_efectiva_con_iva = venta_con_iva_bruta
            tip_efectiva = tip
            total_cobrado = (venta_efectiva_con_iva + tip_efectiva).quantize(CENT, rounding=ROUND_HALF_UP)

        currency = _validate_currency(
            r.get(order_map.get("currency", ""), default_curr) if "currency" in order_map else default_curr,
            default_curr,
        )
        pax = max(0, _parse_int(r.get(order_map.get("guests", ""), 0) if "guests" in order_map else 0, default=0))
        order_guid = (
            str(r.get(order_map.get("order_guid", ""), "") or "").strip() or None
            if "order_guid" in order_map
            else None
        )
        # Si Order Id ya es un GUID y no hay columna separada, conservarlo como order_guid tambien
        if order_guid is None and len(order_id) == 36 and order_id.count("-") == 4:
            order_guid = order_id.lower()

        restaurant_guid = (
            str(r.get(order_map.get("restaurant_guid", ""), "") or "").strip() or None
            if "restaurant_guid" in order_map
            else None
        )
        location_label = (
            str(r.get(order_map.get("location", ""), "") or "").strip()
            if "location" in order_map
            else ""
        ) or unidad_negocio_pk

        order_obj = ToastNormalizedOrder(
            source_channel=source_channel,
            export_order_id=order_id,
            order_guid=order_guid,
            order_number=order_number,
            location_name_or_id=location_label,
            restaurant_guid=restaurant_guid,
            opened_at_utc=opened_utc,
            closed_at_utc=closed_utc,
            modified_at_utc=modified_utc,
            fecha_operacion=fecha_op,
            currency=currency,
            status=status,
            is_voided=is_voided,
            is_refunded=is_refunded,
            pax=pax,
            dining_option=(
                str(r.get(order_map.get("dining_option", ""), "") or "").strip() or None
                if "dining_option" in order_map
                else None
            ),
            revenue_center=(
                str(r.get(order_map.get("revenue_center", ""), "") or "").strip() or None
                if "revenue_center" in order_map
                else None
            ),
            order_source=(
                str(r.get(order_map.get("order_source", ""), "") or "").strip() or None
                if "order_source" in order_map
                else None
            ),
            server_name=(
                str(r.get(order_map.get("server", ""), "") or "").strip() or None
                if "server" in order_map
                else None
            ),
            subtotal_sin_iva=subtotal,
            descuentos_total=discount,
            impuestos_total=tax,
            cargos_servicio_total=gratuity,
            ventas_total_con_iva=venta_efectiva_con_iva,
            propinas_total=tip_efectiva,
            monto_devuelto_total=refunded_total,
            total_cobrado_con_propina=total_cobrado,
            items=order_items,
            modifiers=order_modifiers,
            payments=order_payments,
        )
        payload_bytes = json.dumps(
            order_obj.canonical_payload_dict(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        content_hash = hashlib.sha256(payload_bytes).hexdigest()
        normalized_orders.append(
            ToastNormalizedOrder(
                **{**order_obj.__dict__, "content_hash": content_hash}
            )
        )

    orphan_payments = sum(len(v) for k, v in payments_by_order.items() if k not in seen_order_ids)
    orphan_items = sum(len(v) for k, v in items_by_order.items() if k not in seen_order_ids)
    orphan_modifiers = sum(len(v) for k, v in modifiers_by_order.items() if k not in seen_order_ids)
    if orphan_payments or orphan_items or orphan_modifiers:
        warnings.append(
            f"REFERENCIAS_HUERFANAS:payments={orphan_payments},items={orphan_items},modifiers={orphan_modifiers}"
        )

    artifacts = tuple(parsed_by_kind[k][0] for k in sorted(parsed_by_kind))
    bundle_digest = hashlib.sha256(
        "|".join(f"{a.file_kind}:{a.sha256}" for a in artifacts).encode("utf-8")
    ).hexdigest()
    expiry = assess_export_expiry_risk(
        (o.fecha_operacion for o in normalized_orders),
        reference_now_utc=reference_now_utc,
    )
    if expiry.get("action_required"):
        warnings.append(f"ALERTA_VENCIMIENTO_EXPORTACION:{expiry['status']}")

    return ToastExportBundle(
        completeness_status=completeness,
        missing_files=missing,
        artifacts=artifacts,
        bundle_sha256=bundle_digest,
        orders=tuple(normalized_orders),
        warnings=tuple(warnings),
        orphan_payments_count=orphan_payments,
        orphan_items_count=orphan_items,
        orphan_modifiers_count=orphan_modifiers,
        expiry_assessment=expiry,
    )
