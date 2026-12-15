"""Suite integral de certificacion tecnica y funcional del Robot Universal Toast POS.

Cubre los 16 frentes de prueba requeridos (datos 100% sinteticos, cero llamadas LIVE,
cero escrituras en Produccion, cero tablas paralelas):
1. Importacion completa 4 CSV + Excel (.xlsx)
2. Archivos incompletos y referencias huerfanas
3. Duplicados (archivo SHA-256 y orden repetida)
4. Reprocesamiento autorizado vs denegado
5. Fallos de conexion, reintentos acotados, politica fail-closed de canales A/B/C y cuota
6. Recuperacion automatica con checkpoints tras fallo a mitad de backfill
7. Concurrencia (lock exclusivo + UPSERT atomico UPDLOCK/HOLDLOCK)
8. Cambios de esquema / schema drift + HomologationProfile fingerprint
9. Cancelaciones (voids), devoluciones totales/parciales y modificaciones posteriores (revision monotona)
10. Homologacion multicanal (ID numerico CSV <-> GUID API sin duplicar + incidencia ante ambiguedad)
11. Aislamiento multiempresa / unidad de negocio
12. RBAC en endpoints REST y ausencia de fuga de secretos
13. Reconciliacion comercial (ventas_total con IVA, cheque_promedio, consumo_persona, KPI read-only)
14. Regresion de integracion (Scheduler, Centro de Control, NetPay, MPro/SR, paquetes SQL)
15. Experiencia de usuario no tecnica (frescura, alerta 7 dias SFTP, dry-run)
16. Rendimiento y estabilidad (1,200 ordenes sinteticas)
"""
from __future__ import annotations

import base64
import io
import json
import threading
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook

from modules.integrations_center.homologation import (
    HomologationProfile,
    HomologationStatus,
    compatibility_status,
)
from modules.integrations_runtime.rest_transport import RestHTTPError
from modules.integrations_runtime.toast_auth import ToastAuthentication, ToastCredentialIdentity
from modules.integrations_runtime.toast_robot.channels import (
    TOAST_OFFICIAL_MCP_AVAILABLE,
    FailClosedToastMcpStub,
    ToastChannel,
    ToastChannelError,
    ToastChannelPolicy,
    ToastOfficialApiChannelAdapter,
    ToastSftpChannelAdapter,
    select_toast_channel,
)
from modules.integrations_runtime.toast_robot.file_processor import (
    ToastFileValidationError,
    ToastSchemaDriftError,
    assess_export_expiry_risk,
    parse_toast_export_bundle,
)
from modules.integrations_runtime.toast_robot.homologation import (
    ToastMultichannelHomologator,
)
from modules.integrations_runtime.toast_robot.persistence import (
    build_toast_sync_sales_record,
    reconcile_toast_sales_with_kpis,
    upsert_toast_order_atomic,
)
from modules.integrations_runtime.toast_robot.robot import (
    ToastQuotaGuard,
    ToastRobotConfig,
    ToastUniversalRobot,
    evaluate_data_freshness,
    normalize_toast_api_order,
    split_toast_date_range,
)
from modules.integrations_runtime.toast_robot.routes import (
    _ROBOT_REGISTRY,
    router as toast_router,
)

CONN_ID_A = "11111111-1111-4111-8111-111111111111"
UNIT_PK_A = "22222222-2222-4222-8222-222222222222"
CONN_ID_B = "33333333-3333-4333-8333-333333333333"
UNIT_PK_B = "44444444-4444-4444-8444-444444444444"
RESTAURANT_GUID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
ORDER_GUID_1 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
ORDER_GUID_2 = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"


def _make_sample_csv_bundle(
    *,
    order_id: str = "90001001",
    order_number: str = "101",
    opened: str = "2026-12-08 19:30:00",
    modified: str = "2026-12-08 20:15:00",
    amount: str = "1000.00",
    tax: str = "160.00",
    tip: str = "150.00",
    total: str = "1310.00",
    voided: str = "false",
    guests: str = "4",
    refund_status: str = "",
    refund_amount: str = "0.00",
    extra_orders_csv: str = "",
) -> Dict[str, bytes]:
    orders_csv = (
        "Location,Order Id,Order #,Opened,Closed,Modified Date,Dining Option,Revenue Center,"
        "Order Source,Server,# of Guests,Amount,Discount Amount,Tax,Tip,Gratuity,Total,Voided,Currency\n"
        f"TOAST_DEMO,{order_id},{order_number},{opened},{modified},{modified},Dine In,Salon,"
        f"In Store,Mesero 1,{guests},{amount},50.00,{tax},{tip},0.00,{total},{voided},MXN\n"
        + extra_orders_csv
    ).encode("utf-8")

    payments_csv = (
        "Location,Payment Id,Order Id,Order #,Check Id,Paid Date,Type,Card Type,Last 4 Card Digits,"
        "Amount,Tip,Gratuity,Total,Status,Refund Status,Refund Amount,Void User\n"
        f"TOAST_DEMO,PAY-1,{order_id},{order_number},CHK-1,{modified},CREDIT,VISA,4242,"
        f"{Decimal(amount) + Decimal(tax)},{tip},0.00,{total},CAPTURED,{refund_status},{refund_amount},\n"
    ).encode("utf-8")

    items_csv = (
        "Location,Order Id,Order #,Item Selection Id,Menu Item,Menu Group,Sales Category,SKU,"
        "Qty,Gross Price,Discount,Net Price,Tax,Void?\n"
        f"TOAST_DEMO,{order_id},{order_number},SEL-1,Rib Eye 400g,Cortes,Alimentos,SKU-001,"
        f"2,1050.00,50.00,{amount},{tax},false\n"
    ).encode("utf-8")

    modifiers_csv = (
        "Location,Order Id,Order #,Parent Menu Selection Item ID,Parent Menu Selection,"
        "Option Group Name,Modifier,Qty,Gross Price,Net Price,Void?\n"
        f"TOAST_DEMO,{order_id},{order_number},SEL-1,Rib Eye 400g,Termino,Termino Medio,2,0.00,0.00,false\n"
    ).encode("utf-8")

    return {
        "OrderDetails.csv": orders_csv,
        "PaymentDetails.csv": payments_csv,
        "ItemSelectionDetails.csv": items_csv,
        "ModifiersSelectionDetails.csv": modifiers_csv,
    }


def _make_robot(
    *,
    preferred_channel: ToastChannel = ToastChannel.MANUAL_EXPORT,
    sftp_enabled: bool = False,
    sftp_verified: bool = False,
    paid_api_enabled: bool = False,
    paid_api_authorized: bool = False,
    sftp_adapter=None,
    api_adapter=None,
    sql_cursor_factory=None,
    homologator=None,
    quota_guard=None,
    clock_utc=None,
) -> ToastUniversalRobot:
    policy = ToastChannelPolicy(
        connection_id=CONN_ID_A,
        empresa_id=1,
        unidad_negocio_pk=UNIT_PK_A,
        environment="DEVELOPMENT",
        preferred_channel=preferred_channel,
        sftp_enabled=sftp_enabled,
        sftp_commercial_terms_verified=sftp_verified,
        paid_api_enabled=paid_api_enabled,
        paid_api_authorized=paid_api_authorized,
    )
    return ToastUniversalRobot(
        ToastRobotConfig(
            policy=policy,
            unidad_codigo="TOAST_DEMO",
            timezone_iana="America/Mexico_City",
            default_currency="MXN",
            max_days_per_block=2,
            max_retries_per_block=1,
        ),
        homologator=homologator,
        quota_guard=quota_guard,
        sftp_adapter=sftp_adapter,
        api_adapter=api_adapter,
        sql_cursor_factory=sql_cursor_factory,
        clock_utc=clock_utc or (lambda: datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)),
    )


# ---------------------------------------------------------------------------
# 1. Importacion completa (4 CSV + Excel .xlsx)
# ---------------------------------------------------------------------------
def test_01_complete_4_csv_and_excel_import():
    robot = _make_robot()
    bundle_files = _make_sample_csv_bundle()
    res = robot.import_manual_bundle(bundle_files, require_complete_bundle=True)
    assert res.ok is True
    assert res.status == "COMPLETED"
    assert res.records_processed == 1
    assert res.records_inserted == 1
    assert res.channel_decision.selected_channel == ToastChannel.MANUAL_EXPORT
    assert res.channel_decision.zero_cost_guaranteed is True

    # Verificar regla KPI: ventas_total_con_iva = 1000 + 160 = 1160.00 (excluye propina 150)
    saved = next(iter(robot._in_memory_sales_store.values()))
    assert saved["total"] == Decimal("1160.00")
    assert saved["MontoTotal"] == Decimal("1160.00")
    assert saved["currency"] == "MXN"
    assert saved["Pax"] == 4
    envelope = json.loads(saved["items"])
    assert len(envelope["items"]) == 1
    assert len(envelope["modifiers"]) == 1
    assert len(envelope["payments"]) == 1
    assert envelope["monetary"]["propinas_total"] == "150.00"

    # Excel (.xlsx) para OrderDetails
    wb = Workbook()
    ws = wb.active
    ws.append(["Location", "Order Id", "Order #", "Opened", "Amount", "Tax", "Tip", "Total", "# of Guests", "Currency"])
    ws.append(["TOAST_DEMO", "90002002", "202", "2026-12-09 14:00:00", 500, 80, 60, 640, 2, "MXN"])
    buf = io.BytesIO()
    wb.save(buf)
    xlsx_res = robot.import_manual_bundle({"OrderDetails.xlsx": buf.getvalue()})
    assert xlsx_res.ok is True
    assert xlsx_res.records_inserted == 1


# ---------------------------------------------------------------------------
# 2. Archivos incompletos y huerfanos
# ---------------------------------------------------------------------------
def test_02_incomplete_bundle_and_orphans():
    files = _make_sample_csv_bundle()
    del files["ModifiersSelectionDetails.csv"]
    # Con require_complete_bundle=True debe fallar cerrado
    with pytest.raises(ToastFileValidationError, match="PAQUETE_INCOMPLETO"):
        parse_toast_export_bundle(
            files,
            unidad_negocio_pk=UNIT_PK_A,
            require_complete_bundle=True,
        )

    # Con require_complete_bundle=False advierte faltantes y cuenta huerfanos
    files["PaymentDetails.csv"] += (
        b"TOAST_DEMO,PAY-ORPHAN,99999999,999,CHK-9,2026-12-08 20:15:00,CASH,,,100.00,0.00,0.00,100.00,CAPTURED,,0.00,\n"
    )
    bundle = parse_toast_export_bundle(files, unidad_negocio_pk=UNIT_PK_A, require_complete_bundle=False)
    assert bundle.completeness_status == "INCOMPLETE_MISSING_FILES"
    assert "ModifiersSelectionDetails.csv" in bundle.missing_files
    assert bundle.orphan_payments_count == 1
    assert any("REFERENCIAS_HUERFANAS" in w for w in bundle.warnings)


# ---------------------------------------------------------------------------
# 3 & 4. Duplicados y Reprocesamiento autorizado
# ---------------------------------------------------------------------------
def test_03_04_duplicate_bundle_and_authorized_reprocess():
    robot = _make_robot()
    files = _make_sample_csv_bundle()

    first = robot.import_manual_bundle(files)
    assert first.status == "COMPLETED"
    assert first.records_inserted == 1

    # Segundo intento sin autorizacion de reproceso -> DUPLICATE_SKIPPED
    second = robot.import_manual_bundle(files, reprocess_authorized=False)
    assert second.ok is True
    assert second.status == "DUPLICATE_SKIPPED"
    assert second.records_inserted == 0
    assert second.records_updated == 0

    # Con autorizacion explicita de reproceso -> procesa y actualiza
    third = robot.import_manual_bundle(files, reprocess_authorized=True)
    assert third.ok is True
    assert third.status == "COMPLETED"
    assert third.records_updated == 1


# ---------------------------------------------------------------------------
# 5. Politica multicanal fail-closed, fallos de conexion, reintentos y cuota
# ---------------------------------------------------------------------------
def test_05_channel_policy_failures_retries_and_quota():
    # SFTP sin confirmacion comercial -> nunca se activa automaticamente, cae a Manual costo cero
    pol_unverified_sftp = ToastChannelPolicy(
        connection_id=CONN_ID_A,
        empresa_id=1,
        unidad_negocio_pk=UNIT_PK_A,
        preferred_channel=ToastChannel.SFTP_EXPORT,
        sftp_enabled=True,
        sftp_commercial_terms_verified=False,
    )
    dec_sftp = select_toast_channel(pol_unverified_sftp)
    assert dec_sftp.selected_channel == ToastChannel.MANUAL_EXPORT
    assert dec_sftp.zero_cost_guaranteed is True
    assert dec_sftp.requires_commercial_confirmation is True
    assert dec_sftp.blocked_channels[ToastChannel.SFTP_EXPORT.value] == "SFTP_COMMERCIAL_TERMS_UNVERIFIED"

    # API oficial sin autorizacion de conector de pago -> fail-closed
    pol_unauth_api = ToastChannelPolicy(
        connection_id=CONN_ID_A,
        empresa_id=1,
        unidad_negocio_pk=UNIT_PK_A,
        preferred_channel=ToastChannel.OFFICIAL_API,
        paid_api_enabled=True,
        paid_api_authorized=False,
        allow_manual_contingency=False,
    )
    with pytest.raises(ToastChannelError, match="PAID_CONNECTOR_AUTHORIZATION_REQUIRED"):
        select_toast_channel(pol_unauth_api)

    # Canal C MCP: no existe servidor MCP oficial de Toast a 2026 -> fail-closed
    assert TOAST_OFFICIAL_MCP_AVAILABLE is False
    mcp_stub = FailClosedToastMcpStub()
    assert mcp_stub.is_official_mcp_available() is False
    with pytest.raises(ToastChannelError, match="NO_OFFICIAL_TOAST_MCP_SERVER"):
        mcp_stub.fetch_orders(
            restaurant_identifier=RESTAURANT_GUID,
            start_utc=datetime(2026, 12, 8, tzinfo=timezone.utc),
            end_utc=datetime(2026, 12, 9, tzinfo=timezone.utc),
        )

    # Canal B API oficial autorizado: reutiliza toast_auth + toast_orders_pagination + rest_retry
    # Simula 1 fallo transitorio 503 y exito en el reintento 2
    pol_api_ok = ToastChannelPolicy(
        connection_id=CONN_ID_A,
        empresa_id=1,
        unidad_negocio_pk=UNIT_PK_A,
        preferred_channel=ToastChannel.OFFICIAL_API,
        paid_api_enabled=True,
        paid_api_authorized=True,
    )
    attempts = {"get": 0}
    sample_api_order = {
        "guid": ORDER_GUID_1,
        "displayNumber": "101",
        "openedDate": "2026-12-08T19:30:00.000Z",
        "modifiedDate": "2026-12-08T20:15:00.000Z",
        "restaurantGuid": RESTAURANT_GUID,
        "numberOfGuests": 4,
        "checks": [
            {
                "guid": "chk-1",
                "amount": 1000.0,
                "taxAmount": 160.0,
                "selections": [{"guid": "sel-1", "displayName": "Rib Eye", "quantity": 2, "price": 1000.0, "tax": 160.0}],
                "payments": [{"guid": "pay-1", "type": "CREDIT", "amount": 1160.0, "tipAmount": 150.0, "paymentStatus": "CAPTURED"}],
            }
        ],
    }

    def fake_auth(*_a, **_kw):
        return ToastAuthentication(access_token="tok_valid_123", expires_in=3600, scope="orders:read")

    def fake_get(*_a, **_kw):
        attempts["get"] += 1
        if attempts["get"] == 1:
            raise RestHTTPError(503, retry_after_seconds=0.01)
        return json.dumps([sample_api_order]).encode("utf-8"), ()

    t_val = [100.0]

    def fake_clock():
        t_val[0] += 0.05
        return t_val[0]

    adapter = ToastOfficialApiChannelAdapter(
        policy=pol_api_ok,
        origin="https://ws-api.toasttab.com",
        restaurant_guid=RESTAURANT_GUID,
        credential_resolver=lambda: (
            "cid_test",
            "csec_test",
            ToastCredentialIdentity(CONN_ID_A, "DEVELOPMENT", "cred-1", "v1"),
        ),
        auth_fn=fake_auth,
        get_response_fn=fake_get,
        monotonic_fn=fake_clock,
        sleep_fn=lambda _s: None,
    )
    orders = adapter.fetch_orders_window(
        start=datetime(2026, 12, 8, 0, 0, tzinfo=timezone.utc),
        end=datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc),
    )
    assert len(orders) == 1
    assert attempts["get"] == 2

    # Control de cuotas
    quota = ToastQuotaGuard(max_requests_per_window=2, window_seconds=60.0)
    quota.consume(CONN_ID_A, now_monotonic=10.0)
    quota.consume(CONN_ID_A, now_monotonic=11.0)
    with pytest.raises(ToastChannelError, match="TOAST_QUOTA_EXCEEDED"):
        quota.consume(CONN_ID_A, now_monotonic=12.0)


# ---------------------------------------------------------------------------
# 6. Recuperacion automatica con checkpoints tras fallo parcial
# ---------------------------------------------------------------------------
def test_06_checkpoint_recovery_after_mid_backfill_disconnect():
    class FlakySftpTransport:
        def __init__(self) -> None:
            self.fail_day = "20261207"
            self.calls: List[str] = []

        def list_files(self, remote_dir: str):
            self.calls.append(remote_dir)
            if self.fail_day and remote_dir.endswith(self.fail_day):
                raise ConnectionError("SFTP_DISCONNECTED")
            return ["OrderDetails.csv", "PaymentDetails.csv", "ItemSelectionDetails.csv", "ModifiersSelectionDetails.csv"]

        def read_file(self, remote_path: str) -> bytes:
            day = remote_path.split("/")[-2]
            fname = remote_path.split("/")[-1]
            iso_day = f"{day[:4]}-{day[4:6]}-{day[6:8]}"
            bundle = _make_sample_csv_bundle(
                order_id=f"ORD-{day}",
                order_number=day[-2:],
                opened=f"{iso_day} 15:00:00",
                modified=f"{iso_day} 16:00:00",
            )
            return bundle[fname]

    transport = FlakySftpTransport()
    pol = ToastChannelPolicy(
        connection_id=CONN_ID_A,
        empresa_id=1,
        unidad_negocio_pk=UNIT_PK_A,
        preferred_channel=ToastChannel.SFTP_EXPORT,
        sftp_enabled=True,
        sftp_commercial_terms_verified=True,
    )
    sftp = ToastSftpChannelAdapter(policy=pol, transport=transport, remote_location_folder="loc-1")
    robot = _make_robot(
        preferred_channel=ToastChannel.SFTP_EXPORT,
        sftp_enabled=True,
        sftp_verified=True,
        sftp_adapter=sftp,
    )

    # Rango de 4 dias con max_days_per_block=2 -> Bloque 1 (05..06) OK, Bloque 2 (07..08) falla
    r1 = robot.run_sync(date_from=date(2026, 12, 5), date_to=date(2026, 12, 8))
    assert r1.ok is False
    assert r1.status == "FAILED"
    assert r1.records_inserted == 2
    assert r1.checkpoint is not None
    assert r1.checkpoint.completed_blocks == [1]
    assert r1.checkpoint.failed_block == 2

    # Pausa y reanudacion / recuperacion automatica desde el checkpoint
    transport.fail_day = ""
    calls_before_resume = len(transport.calls)
    r2 = robot.run_sync(
        date_from=date(2026, 12, 5),
        date_to=date(2026, 12, 8),
        resume_from_run_id=r1.sync_run_id,
    )
    assert r2.ok is True
    assert r2.status == "COMPLETED"
    assert r2.records_inserted == 2
    assert r2.checkpoint.completed_blocks == [1, 2]
    # Bloque 1 NO se volvio a descargar
    resumed_dirs = transport.calls[calls_before_resume:]
    assert all("20261205" not in d and "20261206" not in d for d in resumed_dirs)
    assert len(robot._in_memory_sales_store) == 4


# ---------------------------------------------------------------------------
# 7. Concurrencia y UPSERT atomico UPDLOCK/HOLDLOCK
# ---------------------------------------------------------------------------
def test_07_concurrency_lock_and_atomic_sql_upsert():
    # a) Lock de concurrencia del robot impide dos ejecuciones simultaneas sobre misma unidad
    robot = _make_robot()
    entered = threading.Event()
    release = threading.Event()

    orig_parse = robot._persist_orders_batch

    def slow_persist(*args, **kwargs):
        entered.set()
        release.wait(timeout=2.0)
        return orig_parse(*args, **kwargs)

    robot._persist_orders_batch = slow_persist  # type: ignore[method-assign]
    files = _make_sample_csv_bundle()
    t = threading.Thread(target=lambda: robot.import_manual_bundle(files))
    t.start()
    assert entered.wait(timeout=2.0)
    with pytest.raises(ToastChannelError, match="TOAST_CONCURRENT_EXECUTION_IN_PROGRESS"):
        robot.import_manual_bundle(files)
    release.set()
    t.join(timeout=2.0)

    # b) Verificar SQL atomico WITH (UPDLOCK, HOLDLOCK) en upsert_toast_order_atomic
    executed_sql: List[str] = []

    class FakeSqlCursor:
        def __init__(self) -> None:
            self.store: Dict[str, Dict[str, Any]] = {}
            self._last_row = None

        def execute(self, sql: str, params: Tuple[Any, ...] = ()):
            executed_sql.append(sql)
            s = " ".join(sql.split()).upper()
            if s.startswith("SELECT ID, SYNC_HASH"):
                self._last_row = self.store.get(str(params[0]))
            elif s.startswith("INSERT INTO DBO.SYNC_SALES"):
                self.store[str(params[0])] = {
                    "id": params[0],
                    "sync_hash": params[9],
                    "last_modified": params[8],
                    "status": params[6],
                    "UnidadNegocio": params[11],
                }
            elif s.startswith("UPDATE DBO.SYNC_SALES"):
                sid = str(params[-1])
                self.store[sid]["sync_hash"] = params[6]
                self.store[sid]["last_modified"] = params[5]
                self.store[sid]["status"] = params[4]

        def fetchone(self):
            return self._last_row

    cur = FakeSqlCursor()
    bundle = parse_toast_export_bundle(_make_sample_csv_bundle(), unidad_negocio_pk=UNIT_PK_A)
    rec = build_toast_sync_sales_record(
        bundle.orders[0],
        canonical_sale_id="TST:" + "a" * 40,
        empresa_id=1,
        unidad_negocio_pk=UNIT_PK_A,
        unidad_codigo="TOAST_DEMO",
        conexion_id=CONN_ID_A,
    )
    r_ins = upsert_toast_order_atomic(cur, rec)
    r_dup = upsert_toast_order_atomic(cur, rec)
    assert r_ins.action == "INSERTED"
    assert r_dup.action == "UNCHANGED"
    assert any("WITH (UPDLOCK, HOLDLOCK)" in q for q in executed_sql)


# ---------------------------------------------------------------------------
# 8. Cambios de esquema / Schema Drift + HomologationProfile
# ---------------------------------------------------------------------------
def test_08_schema_drift_and_homologation_fingerprint():
    bad_csv = b"Location,Order #,Opened,Total\nTOAST_DEMO,101,2026-12-08 19:00:00,100.00\n"
    with pytest.raises(ToastSchemaDriftError) as exc_info:
        parse_toast_export_bundle({"OrderDetails.csv": bad_csv}, unidad_negocio_pk=UNIT_PK_A)
    assert exc_info.value.file_kind == "OrderDetails"
    assert "order_id" in exc_info.value.missing_fields
    assert "amount" in exc_info.value.missing_fields

    # Cambio aditivo de columna genera nuevo fingerprint -> HomologationProfile exige revalidacion
    b1 = parse_toast_export_bundle(_make_sample_csv_bundle(), unidad_negocio_pk=UNIT_PK_A)
    orig_fp = next(a.schema_fingerprint for a in b1.artifacts if a.file_kind == "OrderDetails")
    certified_profile = HomologationProfile(
        profile_id="TOAST-EXPORT-V1",
        system_type="TOAST_POS",
        transport_type="TOAST_DATA_EXPORT",
        schema_fingerprint=orig_fp,
        status=HomologationStatus.CERTIFIED,
    )
    assert compatibility_status(profile=certified_profile, observed_fingerprint=orig_fp) == HomologationStatus.CERTIFIED

    modified_files = _make_sample_csv_bundle()
    modified_files["OrderDetails.csv"] = modified_files["OrderDetails.csv"].replace(
        b"Currency\n", b"Currency,NewToastColumn\n"
    ).replace(b",MXN\n", b",MXN,EXTRA\n")
    b2 = parse_toast_export_bundle(modified_files, unidad_negocio_pk=UNIT_PK_A)
    new_fp = next(a.schema_fingerprint for a in b2.artifacts if a.file_kind == "OrderDetails")
    assert new_fp != orig_fp
    assert compatibility_status(profile=certified_profile, observed_fingerprint=new_fp) == HomologationStatus.REVALIDATION_REQUIRED
    assert any("COLUMNAS_ADICIONALES_DETECTADAS" in w for w in b2.warnings)


# ---------------------------------------------------------------------------
# 9. Cancelaciones, devoluciones y modificaciones posteriores (monotonia)
# ---------------------------------------------------------------------------
def test_09_cancellations_refunds_and_monotonic_updates():
    robot = _make_robot()

    # Revision 1: orden cerrada por $1,160.00
    f1 = _make_sample_csv_bundle(modified="2026-12-08 20:15:00", amount="1000.00", tax="160.00", total="1310.00")
    r1 = robot.import_manual_bundle(f1)
    assert r1.records_inserted == 1
    sale_id = next(iter(robot._in_memory_sales_store))
    assert robot._in_memory_sales_store[sale_id]["status"] == "CLOSED"
    assert robot._in_memory_sales_store[sale_id]["total"] == Decimal("1160.00")

    # Revision 2 posterior: devolucion parcial de $300.00 -> venta efectiva $860.00
    f2 = _make_sample_csv_bundle(
        modified="2026-12-08 21:00:00",
        refund_status="PARTIAL",
        refund_amount="300.00",
    )
    r2 = robot.import_manual_bundle(f2)
    assert r2.records_updated == 1
    assert robot._in_memory_sales_store[sale_id]["status"] == "PARTIALLY_REFUNDED"
    assert robot._in_memory_sales_store[sale_id]["total"] == Decimal("860.00")

    # Revision obsoleta (anterior a 21:00) NO debe sobrescribir la revision mas nueva
    f_stale = _make_sample_csv_bundle(modified="2026-12-08 20:30:00")
    r_stale = robot.import_manual_bundle(f_stale)
    assert r_stale.records_updated == 0
    assert robot._in_memory_sales_store[sale_id]["status"] == "PARTIALLY_REFUNDED"

    # Revision 3 posterior: cancelacion (voided=true) -> $0.00 VOIDED
    f3 = _make_sample_csv_bundle(modified="2026-12-08 22:00:00", voided="true")
    r3 = robot.import_manual_bundle(f3)
    assert r3.records_updated == 1
    assert robot._in_memory_sales_store[sale_id]["status"] == "VOIDED"
    assert robot._in_memory_sales_store[sale_id]["total"] == Decimal("0.00")


# ---------------------------------------------------------------------------
# 10. Homologacion multicanal (CSV numerico -> API GUID sin duplicar + ambiguedad)
# ---------------------------------------------------------------------------
def test_10_multichannel_homologation_dedup_and_ambiguity_blocking():
    homologator = ToastMultichannelHomologator()
    robot = _make_robot(homologator=homologator)

    # Paso 1: Llega venta por Canal A (CSV) con ID numerico 90001001 (sin GUID)
    csv_files = _make_sample_csv_bundle(
        order_id="90001001",
        order_number="101",
        opened="2026-12-08 19:30:00",  # America/Mexico_City (-06:00) => 2026-12-09T01:30:00Z
        modified="2026-12-08 20:15:00",
    )
    res_csv = robot.import_manual_bundle(csv_files)
    assert res_csv.records_inserted == 1
    assert len(robot._in_memory_sales_store) == 1
    canonical_id_from_csv = next(iter(robot._in_memory_sales_store))

    # Paso 2: Posteriormente se activa Canal B (API) y llega la misma orden con GUID y sin export_order_id
    api_order = normalize_toast_api_order(
        {
            "guid": ORDER_GUID_1,
            "displayNumber": "101",
            "openedDate": "2026-12-09T01:30:00.000Z",
            "modifiedDate": "2026-12-09T02:20:00.000Z",
            "restaurantGuid": RESTAURANT_GUID,
            "numberOfGuests": 4,
            "checks": [
                {
                    "guid": "chk-1",
                    "amount": 1000.0,
                    "taxAmount": 160.0,
                    "payments": [{"guid": "pay-1", "type": "CREDIT", "amount": 1160.0, "tipAmount": 150.0}],
                }
            ],
        },
        unidad_negocio_pk=UNIT_PK_A,
    )
    decision_api = homologator.resolve_order(
        api_order,
        empresa_id=1,
        unidad_negocio_pk=UNIT_PK_A,
        conexion_id=CONN_ID_A,
    )
    assert decision_api.accepted is True
    assert decision_api.canonical_sale_id == canonical_id_from_csv
    assert decision_api.match_basis == "VERIFIED_COMPOSITE_EVIDENCE"

    # Paso 3: Orden ambigua (mismo Order # y hora, pero monto diferente y sin llave previa) -> BLOQUEADA + INCIDENCIA
    ambiguous_api_order = normalize_toast_api_order(
        {
            "guid": ORDER_GUID_2,
            "displayNumber": "101",
            "openedDate": "2026-12-09T01:30:10.000Z",
            "modifiedDate": "2026-12-09T02:25:00.000Z",
            "restaurantGuid": RESTAURANT_GUID,
            "numberOfGuests": 2,
            "checks": [{"guid": "chk-2", "amount": 777.0, "taxAmount": 124.32}],
        },
        unidad_negocio_pk=UNIT_PK_A,
    )
    dec_amb = homologator.resolve_order(
        ambiguous_api_order,
        empresa_id=1,
        unidad_negocio_pk=UNIT_PK_A,
        conexion_id=CONN_ID_A,
    )
    assert dec_amb.accepted is False
    assert dec_amb.match_basis == "BLOCKED_AMBIGUOUS"
    assert dec_amb.incident is not None
    assert dec_amb.incident.incident_code == "AMBIGUOUS_MULTICHANNEL_MATCH"


# ---------------------------------------------------------------------------
# 11. Aislamiento multiempresa / unidad de negocio
# ---------------------------------------------------------------------------
def test_11_multi_tenant_company_and_unit_isolation():
    homologator = ToastMultichannelHomologator()
    bundle = parse_toast_export_bundle(_make_sample_csv_bundle(order_id="SHARED-999"), unidad_negocio_pk=UNIT_PK_A)
    d1 = homologator.resolve_order(
        bundle.orders[0],
        empresa_id=1,
        unidad_negocio_pk=UNIT_PK_A,
        conexion_id=CONN_ID_A,
    )
    assert d1.accepted is True

    # Otra empresa/unidad intentando usar el mismo identificador externo -> fail-closed
    d2 = homologator.resolve_order(
        bundle.orders[0],
        empresa_id=2,
        unidad_negocio_pk=UNIT_PK_B,
        conexion_id=CONN_ID_B,
    )
    assert d2.accepted is False
    assert d2.match_basis == "BLOCKED_TENANT_ISOLATION"
    assert d2.incident is not None
    assert d2.incident.incident_code == "CROSS_TENANT_EXTERNAL_ID_CONFLICT"


# ---------------------------------------------------------------------------
# 12. RBAC en endpoints REST y ausencia de fuga de secretos
# ---------------------------------------------------------------------------
def test_12_rbac_and_scope_enforcement_on_routes():
    _ROBOT_REGISTRY.clear()
    app = FastAPI()
    app.include_router(toast_router)

    # Sin credenciales -> 401/403 (fail-closed)
    anon_client = TestClient(app)
    resp_anon = anon_client.get("/api/integrations-runtime/toast/status")
    assert resp_anon.status_code in (401, 403)

    # Usuario autenticado con alcance restringido a Empresa 1 / UNIT_PK_A
    scoped_user = {
        "id": 99,
        "email": "operador@edarsa.com.mx",
        "role_code": "OPERADOR",
        "es_admin": False,
        "es_superadmin": False,
        "empresas_asignadas": [1],
        "unidades_asignadas": [UNIT_PK_A],
    }

    for dep in list(toast_router.routes):
        for d in dep.dependant.dependencies:
            app.dependency_overrides[d.call] = lambda: scoped_user

    client = TestClient(app)
    r_ok = client.get("/api/integrations-runtime/toast/status")
    assert r_ok.status_code == 200
    body_text = json.dumps(r_ok.json())
    assert "clientSecret" not in body_text
    assert "password" not in body_text

    # Intentar importar para Empresa 2 (fuera de alcance) -> 403
    files = _make_sample_csv_bundle()
    payload = {
        "connection_id": CONN_ID_B,
        "empresa_id": 2,
        "unidad_negocio_pk": UNIT_PK_B,
        "unidad_codigo": "OTRA",
        "dry_run": True,
        "files": [
            {"filename": k, "content_base64": base64.b64encode(v).decode("ascii")}
            for k, v in files.items()
        ],
    }
    r_forbidden = client.post("/api/integrations-runtime/toast/import-manual", json=payload)
    assert r_forbidden.status_code == 403

    # Importacion autorizada dentro de alcance (Empresa 1 / UNIT_PK_A) -> 200
    payload["connection_id"] = CONN_ID_A
    payload["empresa_id"] = 1
    payload["unidad_negocio_pk"] = UNIT_PK_A
    payload["unidad_codigo"] = "TOAST_DEMO"
    payload["dry_run"] = False
    r_imp = client.post("/api/integrations-runtime/toast/import-manual", json=payload)
    assert r_imp.status_code == 200
    assert r_imp.json()["data"]["records_inserted"] == 1

    # Reconciliacion read-only dentro de alcance -> 200
    r_rec = client.get(
        "/api/integrations-runtime/toast/reconciliation",
        params={"connection_id": CONN_ID_A, "empresa_id": 1, "unidad_negocio_pk": UNIT_PK_A},
    )
    assert r_rec.status_code == 200
    assert r_rec.json()["data"]["kpi_table_modified"] is False
    assert r_rec.json()["data"]["daily_aggregates"][0]["ventas_total_con_iva"] == "1160.00"


# ---------------------------------------------------------------------------
# 13. Reconciliacion comercial (KPIs canonicos sin sobrescritura)
# ---------------------------------------------------------------------------
def test_13_commercial_reconciliation_canonical_kpis():
    files = _make_sample_csv_bundle(
        order_id="90001001",
        order_number="101",
        amount="1000.00",
        tax="160.00",
        tip="150.00",
        total="1310.00",
        guests="4",
        extra_orders_csv=(
            "TOAST_DEMO,90001002,102,2026-12-08 20:00:00,2026-12-08 20:45:00,2026-12-08 20:45:00,"
            "Take Out,Barra,Online,Mesero 2,2,500.00,0.00,80.00,0.00,0.00,580.00,false,MXN\n"
        ),
    )
    bundle = parse_toast_export_bundle(files, unidad_negocio_pk=UNIT_PK_A)
    # Ventas con IVA esperadas: 1160.00 + 580.00 = 1740.00, 2 tickets, 6 pax
    # cheque_promedio = 1740 / 2 = 870.00; consumo_por_persona = 1740 / 6 = 290.00
    report_match = reconcile_toast_sales_with_kpis(
        unidad_codigo="TOAST_DEMO",
        orders=bundle.orders,
        kpi_rows=[
            {
                "fecha_operacion": date(2026, 12, 8),
                "ventas_total": Decimal("1740.00"),
                "tickets_total": 2,
                "pax_total": 6,
            }
        ],
    )
    assert report_match.read_only_kpi_check is True
    assert report_match.kpi_table_modified is False
    assert report_match.reconciled is True
    assert report_match.total_toast_ventas_con_iva == Decimal("1740.00")
    assert report_match.daily_aggregates[0].cheque_promedio == Decimal("870.00")
    assert report_match.daily_aggregates[0].consumo_por_persona == Decimal("290.00")

    # Diferencia detectada honestamente
    report_diff = reconcile_toast_sales_with_kpis(
        unidad_codigo="TOAST_DEMO",
        orders=bundle.orders,
        kpi_rows=[{"fecha_operacion": date(2026, 12, 8), "ventas_total": Decimal("1500.00")}],
    )
    assert report_diff.reconciled is False
    assert report_diff.comparisons[0].estado == "DIFFERENCE"
    assert report_diff.comparisons[0].diferencia_ventas == Decimal("240.00")


# ---------------------------------------------------------------------------
# 14. Regresion Scheduler / Centro Control / NetPay / SQL Authorization Package
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_14_scheduler_centro_control_and_sql_package_contracts():
    import importlib.util
    from core.scheduler.config import SchedulerConfig
    from core.centro_control.routes import _validate_handler

    cfg = SchedulerConfig.from_env()
    assert "netpay_sync_diario" in cfg.jobs
    assert _validate_handler("NETPAY_BACKFILL") == "NETPAY_BACKFILL"

    # Contratos de integracion Gate B (verificados cuando el slice Gate B esta presente)
    if importlib.util.find_spec("core.scheduler.jobs.toast_sync_job") is not None:
        from core.scheduler.jobs.toast_sync_job import execute_toast_sync_diario

        assert "toast_sync_diario" in cfg.jobs
        # Fail-closed por defecto
        assert cfg.jobs["toast_sync_diario"].enabled is False
        assert _validate_handler("TOAST_SYNC") == "TOAST_SYNC"

        # Ejecucion sin conexiones configuradas no falla y mantiene Canal A manual
        job_res = await execute_toast_sync_diario(
            date_from=date(2026, 12, 8),
            date_to=date(2026, 12, 8),
            robots_provider=lambda: [],
        )
        assert job_res["ok"] is True
        assert job_res["status"] == "NO_AUTHORIZED_TOAST_CONNECTIONS"

    # Paquete SQL de autorizacion Gate C (verificado cuando los archivos SQL estan presentes)
    repo_root = Path(__file__).resolve().parents[2]
    mig_path = repo_root / "backend/database/migrations/20261210_001_toast_pos_catalog_seed.sql"
    val_path = repo_root / "backend/database/validation/20261210_001_toast_pos_catalog_seed_validation.sql"
    rb_path = repo_root / "backend/database/rollback/20261210_001_toast_pos_catalog_seed_rollback.sql"
    if mig_path.is_file() and val_path.is_file() and rb_path.is_file():
        mig = mig_path.read_text(encoding="utf-8")
        val = val_path.read_text(encoding="utf-8")
        rb = rb_path.read_text(encoding="utf-8")
        assert "CREATE TABLE" not in mig.upper()
        assert "TOAST_POS" in mig and "comercial_toast_ventas" in mig
        assert "VALIDATION_SUCCESS" in val
        assert "DELETE FROM dbo.Sistema_Sync_Catalogo" in rb


# ---------------------------------------------------------------------------
# 15. UX no tecnica: frescura de datos y alerta de vencimiento 7 dias SFTP
# ---------------------------------------------------------------------------
def test_15_freshness_and_7_day_sftp_expiry_alerts():
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    assert evaluate_data_freshness(None, now_utc=now).status == "NO_DATA"
    assert evaluate_data_freshness(now - timedelta(hours=6), now_utc=now).status == "FRESH"
    assert evaluate_data_freshness(now - timedelta(hours=36), now_utc=now).status == "STALE"
    assert evaluate_data_freshness(now - timedelta(hours=96), now_utc=now).status == "CRITICAL_STALE"

    # Retencion Toast SFTP 7 dias
    exp_ok = assess_export_expiry_risk([date(2026, 12, 9)], reference_now_utc=now)
    assert exp_ok["status"] == "WITHIN_RETENTION_WINDOW"
    assert exp_ok["action_required"] is False

    exp_warn = assess_export_expiry_risk([date(2026, 12, 4)], reference_now_utc=now)
    assert exp_warn["status"] == "EXPIRY_RISK_CRITICAL"
    assert exp_warn["action_required"] is True

    exp_gone = assess_export_expiry_risk([date(2026, 12, 1)], reference_now_utc=now)
    assert exp_gone["status"] == "EXPIRED_IN_SFTP_WINDOW"
    assert exp_gone["action_required"] is True

    # Particionamiento de rango historico
    blocks = split_toast_date_range(date(2026, 11, 1), date(2026, 11, 21), max_days_per_block=7)
    assert len(blocks) == 3
    assert blocks[0].date_from == date(2026, 11, 1) and blocks[-1].date_to == date(2026, 11, 21)


# ---------------------------------------------------------------------------
# 16. Rendimiento y estabilidad (1,200 ordenes sinteticas)
# ---------------------------------------------------------------------------
def test_16_performance_and_stability_1200_orders():
    rows = [
        "Location,Order Id,Order #,Opened,Closed,Modified Date,Dining Option,# of Guests,Amount,Discount Amount,Tax,Tip,Gratuity,Total,Voided,Currency"
    ]
    for idx in range(1, 1201):
        rows.append(
            f"TOAST_DEMO,{100000 + idx},{idx},2026-12-08 18:00:00,2026-12-08 18:30:00,"
            f"2026-12-08 18:30:00,Dine In,2,250.00,0.00,40.00,30.00,0.00,320.00,false,MXN"
        )
    csv_bytes = ("\n".join(rows) + "\n").encode("utf-8")

    robot = _make_robot()
    t0 = time.perf_counter()
    res = robot.import_manual_bundle({"OrderDetails.csv": csv_bytes})
    elapsed = time.perf_counter() - t0

    assert res.ok is True
    assert res.records_processed == 1200
    assert res.records_inserted == 1200
    assert res.reconciliation is not None
    assert res.reconciliation.total_toast_ventas_con_iva == Decimal("348000.00")  # 1200 * 290.00
    assert elapsed < 5.0


# ---------------------------------------------------------------------------
# 17. Contratos fisicos dbo.Sync_Sales + aislamiento y revision obsoleta SQL
# ---------------------------------------------------------------------------
def test_17_sync_sales_column_bounds_stale_and_cross_unit_sql_guard():
    bundle = parse_toast_export_bundle(
        _make_sample_csv_bundle(
            opened="2026-12-08 19:30:00",
            modified="2026-12-08 21:00:00",
        ),
        unidad_negocio_pk=UNIT_PK_A,
    )
    order_new = bundle.orders[0]
    long_branch = "SUCURSAL_" + ("X" * 180)
    order_long_service = type(order_new)(
        **{**order_new.__dict__, "dining_option": "SERVICIO_ESPECIAL_" + ("Y" * 160)}
    )
    rec_new = build_toast_sync_sales_record(
        order_long_service,
        canonical_sale_id="TST:" + "c" * 40,
        empresa_id=1,
        unidad_negocio_pk=UNIT_PK_A,
        unidad_codigo="TOAST_DEMO",
        conexion_id=CONN_ID_A,
        branch_name=long_branch,
    )
    assert len(rec_new["id"]) <= 64
    assert len(rec_new["branch"]) <= 100
    assert len(rec_new["UnidadNegocio"]) <= 100
    assert len(rec_new["TipoServicioID"]) <= 20
    assert len(rec_new["TipoServicio"]) <= 120

    class StrictSqlCursor:
        def __init__(self) -> None:
            self.rows: Dict[str, Dict[str, Any]] = {}
            self._last = None

        def execute(self, sql: str, params: Tuple[Any, ...] = ()):
            s = " ".join(sql.split()).upper()
            if s.startswith("SELECT ID, SYNC_HASH"):
                self._last = self.rows.get(str(params[0]))
            elif s.startswith("INSERT INTO DBO.SYNC_SALES"):
                self.rows[str(params[0])] = {
                    "id": params[0],
                    "sync_hash": params[9],
                    "last_modified": params[8],
                    "status": params[6],
                    "UnidadNegocio": params[11],
                }
            elif s.startswith("UPDATE DBO.SYNC_SALES"):
                sid = str(params[-1])
                self.rows[sid]["sync_hash"] = params[6]
                self.rows[sid]["last_modified"] = params[5]
                self.rows[sid]["status"] = params[4]

        def fetchone(self):
            return self._last

    cur = StrictSqlCursor()
    assert upsert_toast_order_atomic(cur, rec_new).action == "INSERTED"

    # Revision mas antigua con hash distinto -> SKIPPED_STALE_REVISION si force_reprocess=False
    rec_stale = dict(rec_new)
    rec_stale["last_modified"] = rec_new["last_modified"] - timedelta(minutes=30)
    rec_stale["sync_hash"] = "stale_hash_123456"
    assert upsert_toast_order_atomic(cur, rec_stale, force_reprocess=False).action == "SKIPPED_STALE_REVISION"
    assert upsert_toast_order_atomic(cur, rec_stale, force_reprocess=True).action == "UPDATED"

    # Intento de sobrescribir desde otra unidad -> fail-closed
    rec_other_unit = dict(rec_new)
    rec_other_unit["UnidadNegocio"] = "OTRA_UNIDAD"
    with pytest.raises(ValueError, match="CONFLICTO_AISLAMIENTO_SYNC_SALES"):
        upsert_toast_order_atomic(cur, rec_other_unit)


# ---------------------------------------------------------------------------
# 18. Homologacion bidireccional (API -> CSV) + puente verificado + SQL external_ids
# ---------------------------------------------------------------------------
def test_18_bidirectional_homologation_and_canonical_external_ids_sql():
    from modules.integrations_runtime.external_ids import ExternalIdentifierConflict

    hom = ToastMultichannelHomologator()

    # Direccion inversa: llega primero por API (GUID) y luego por CSV (Order Id numerico)
    api_order = normalize_toast_api_order(
        {
            "guid": ORDER_GUID_1,
            "displayNumber": "555",
            "openedDate": "2026-12-09T01:30:00.000Z",
            "modifiedDate": "2026-12-09T02:00:00.000Z",
            "restaurantGuid": RESTAURANT_GUID,
            "numberOfGuests": 4,
            "checks": [
                {
                    "guid": "chk-555",
                    "amount": 1000.0,
                    "taxAmount": 160.0,
                    "payments": [{"guid": "pay-555", "type": "CREDIT", "amount": 1160.0, "tipAmount": 150.0}],
                }
            ],
        },
        unidad_negocio_pk=UNIT_PK_A,
    )
    dec_api = hom.resolve_order(
        api_order,
        empresa_id=1,
        unidad_negocio_pk=UNIT_PK_A,
        conexion_id=CONN_ID_A,
    )
    assert dec_api.accepted is True
    assert dec_api.match_basis == "NEW_CANONICAL"

    csv_bundle = parse_toast_export_bundle(
        _make_sample_csv_bundle(
            order_id="8800555",
            order_number="555",
            opened="2026-12-08 19:30:00",  # -06:00 => 2026-12-09T01:30:00Z
            modified="2026-12-08 20:15:00",
        ),
        unidad_negocio_pk=UNIT_PK_A,
    )
    dec_csv = hom.resolve_order(
        csv_bundle.orders[0],
        empresa_id=1,
        unidad_negocio_pk=UNIT_PK_A,
        conexion_id=CONN_ID_A,
    )
    assert dec_csv.accepted is True
    assert dec_csv.canonical_sale_id == dec_api.canonical_sale_id
    assert dec_csv.match_basis == "VERIFIED_COMPOSITE_EVIDENCE"

    # Puente explicito valido y rechazo de puente contradictorio
    bridged_id = hom.register_verified_bridge(
        empresa_id=1,
        unidad_negocio_pk=UNIT_PK_A,
        conexion_id=CONN_ID_A,
        export_order_id="7700111",
        order_guid=ORDER_GUID_2,
    )
    assert bridged_id.startswith("TST:")
    with pytest.raises(ExternalIdentifierConflict):
        hom.register_verified_bridge(
            empresa_id=1,
            unidad_negocio_pk=UNIT_PK_A,
            conexion_id=CONN_ID_A,
            export_order_id="8800555",
            order_guid=ORDER_GUID_2,
        )

    # Materializacion SQL reutiliza dbo.Sistema_IdentificadoresExternos (SEM-REQUEST-55646E3E786D92B34330D2B9)
    sql_calls: List[str] = []

    class FakeExtIdCursor:
        def __init__(self) -> None:
            self._next_id = 100
            self._rows: Dict[Tuple[int, str, str], Tuple[int, Any, Any, Any]] = {}
            self._last = None

        def execute(self, sql: str, params: Tuple[Any, ...] = ()):
            sql_calls.append(sql)
            s = " ".join(sql.split()).upper()
            if s.startswith("SELECT IDENTIFICADOREXTERNOID"):
                key = (int(params[0]), str(params[1]), str(params[2]))
                self._last = self._rows.get(key)
            elif s.startswith("INSERT INTO DBO.SISTEMA_IDENTIFICADORESEXTERNOS"):
                self._next_id += 1
                unidad, stid, ver, conn_id, tipo, valor = params
                self._rows[(int(stid), str(tipo), str(valor))] = (
                    self._next_id,
                    unidad,
                    ver,
                    conn_id,
                )
                self._last = (self._next_id,)

        def fetchone(self):
            return self._last

    ext_cur = FakeExtIdCursor()
    mat = hom.materialize_location_identifiers_sql(
        ext_cur,
        sistema_tipo_id=9,
        unidad_negocio_pk=UNIT_PK_A,
        conexion_id=CONN_ID_A,
        restaurant_guid=RESTAURANT_GUID,
        export_location_id="TOAST_LOC_01",
    )
    assert set(mat.keys()) == {"TOAST_RESTAURANT_GUID", "TOAST_EXPORT_LOCATION_ID"}
    # Idempotencia: segunda materializacion con mismo scope devuelve los mismos IDs
    mat_again = hom.materialize_location_identifiers_sql(
        ext_cur,
        sistema_tipo_id=9,
        unidad_negocio_pk=UNIT_PK_A,
        conexion_id=CONN_ID_A,
        restaurant_guid=RESTAURANT_GUID,
        export_location_id="TOAST_LOC_01",
    )
    assert mat_again == mat
    # Aislamiento fail-closed: otra unidad con mismo Restaurant GUID falla cerrado
    with pytest.raises(ExternalIdentifierConflict):
        hom.materialize_location_identifiers_sql(
            ext_cur,
            sistema_tipo_id=9,
            unidad_negocio_pk=UNIT_PK_B,
            conexion_id=CONN_ID_B,
            restaurant_guid=RESTAURANT_GUID,
        )
    assert any("dbo.Sistema_IdentificadoresExternos" in q for q in sql_calls)
    assert any("UPDLOCK, HOLDLOCK" in q for q in sql_calls)


# ---------------------------------------------------------------------------
# 19. Matriz RBAC completa (6 endpoints) + Multipart validate + Pause/Resume/Cancel
# ---------------------------------------------------------------------------
def test_19_full_routes_rbac_multipart_validate_and_run_controls():
    _ROBOT_REGISTRY.clear()
    app = FastAPI()
    app.include_router(toast_router)

    # 1) Sin sesion -> todos los endpoints rechazan fail-closed (401/403)
    anon = TestClient(app)
    assert anon.get("/api/integrations-runtime/toast/status").status_code in (401, 403)
    assert anon.post(
        "/api/integrations-runtime/toast/validate-files",
        data={"unidad_negocio_pk": UNIT_PK_A, "empresa_id": "1"},
        files=[("files", ("OrderDetails.csv", b"a,b\n1,2\n", "text/csv"))],
    ).status_code in (401, 403)
    assert anon.post("/api/integrations-runtime/toast/import-manual", json={}).status_code in (401, 403)
    assert anon.post("/api/integrations-runtime/toast/sync/run", json={}).status_code in (401, 403)
    assert anon.post("/api/integrations-runtime/toast/sync/TST-1/pause").status_code in (401, 403)
    assert anon.get(
        "/api/integrations-runtime/toast/reconciliation",
        params={"connection_id": CONN_ID_A, "empresa_id": 1, "unidad_negocio_pk": UNIT_PK_A},
    ).status_code in (401, 403)

    # 2) Usuario acotado a Empresa 1 / UNIT_PK_A
    scoped_user = {
        "id": 99,
        "email": "operador@edarsa.com.mx",
        "role_code": "OPERADOR",
        "es_admin": False,
        "es_superadmin": False,
        "empresas_asignadas": [1],
        "unidades_asignadas": [UNIT_PK_A],
    }
    for route in list(toast_router.routes):
        for d in route.dependant.dependencies:
            app.dependency_overrides[d.call] = lambda: scoped_user

    client = TestClient(app)
    bundle_files = _make_sample_csv_bundle()

    # Validate-files fuera de unidad asignada -> 403
    r_val_403 = client.post(
        "/api/integrations-runtime/toast/validate-files",
        data={"unidad_negocio_pk": UNIT_PK_B, "empresa_id": "1"},
        files=[("files", ("OrderDetails.csv", bundle_files["OrderDetails.csv"], "text/csv"))],
    )
    assert r_val_403.status_code == 403

    # Validate-files valido (dry-run sin persistir) -> 200
    r_val_ok = client.post(
        "/api/integrations-runtime/toast/validate-files",
        data={"unidad_negocio_pk": UNIT_PK_A, "empresa_id": "1"},
        files=[("files", (name, content, "text/csv")) for name, content in bundle_files.items()],
    )
    assert r_val_ok.status_code == 200
    val_body = r_val_ok.json()
    assert val_body["dry_run"] is True
    assert val_body["persisted"] is False
    assert val_body["data"]["orders_count"] == 1

    # Validate-files con schema drift -> 422 controlado
    r_drift = client.post(
        "/api/integrations-runtime/toast/validate-files",
        data={"unidad_negocio_pk": UNIT_PK_A, "empresa_id": "1"},
        files=[("files", ("OrderDetails.csv", b"Location,Order #\nTOAST_DEMO,1\n", "text/csv"))],
    )
    assert r_drift.status_code == 422
    assert r_drift.json()["detail"]["code"] == "SCHEMA_DRIFT_DETECTED"

    # Sync run manual (crea checkpoint) + pause / resume / cancel
    r_sync = client.post(
        "/api/integrations-runtime/toast/sync/run",
        json={
            "connection_id": CONN_ID_A,
            "empresa_id": 1,
            "unidad_negocio_pk": UNIT_PK_A,
            "unidad_codigo": "TOAST_DEMO",
            "fecha_desde": "2026-12-08",
            "fecha_hasta": "2026-12-08",
            "dry_run": True,
        },
    )
    assert r_sync.status_code == 200
    sync_run_id = r_sync.json()["data"]["sync_run_id"]
    assert r_sync.json()["data"]["run_status"] == "AWAITING_MANUAL_EXPORT"

    assert client.post(f"/api/integrations-runtime/toast/sync/{sync_run_id}/pause").json()["data"]["checkpoint_status"] == "PAUSED"
    assert client.post(f"/api/integrations-runtime/toast/sync/{sync_run_id}/resume").json()["data"]["checkpoint_status"] == "RUNNING"
    assert client.post(f"/api/integrations-runtime/toast/sync/{sync_run_id}/cancel").json()["data"]["checkpoint_status"] == "CANCELLED"
    assert client.post(f"/api/integrations-runtime/toast/sync/{sync_run_id}/invalid").status_code == 400
    assert client.post("/api/integrations-runtime/toast/sync/NONEXISTENT/pause").status_code == 404

    # Sync run fuera de alcance -> 403
    r_sync_403 = client.post(
        "/api/integrations-runtime/toast/sync/run",
        json={
            "connection_id": CONN_ID_B,
            "empresa_id": 2,
            "unidad_negocio_pk": UNIT_PK_B,
            "unidad_codigo": "OTRA",
            "fecha_desde": "2026-12-08",
            "fecha_hasta": "2026-12-08",
            "dry_run": True,
        },
    )
    assert r_sync_403.status_code == 403

    # Reconciliation fuera de alcance -> 403
    r_rec_403 = client.get(
        "/api/integrations-runtime/toast/reconciliation",
        params={"connection_id": CONN_ID_B, "empresa_id": 2, "unidad_negocio_pk": UNIT_PK_B},
    )
    assert r_rec_403.status_code == 403


def test_partial_refund_daily_aggregate_reconciles_subtotal_and_tax():
    """Verifica que en PARTIALLY_REFUNDED subtotal_sin_iva + impuestos_total == ventas_total_con_iva."""
    from modules.integrations_runtime.toast_robot.file_processor import parse_toast_export_bundle
    from modules.integrations_runtime.toast_robot.persistence import aggregate_toast_orders_daily

    files = _make_sample_csv_bundle(
        modified="2026-12-08 21:00:00",
        refund_status="PARTIAL",
        refund_amount="300.00",
    )
    processed = parse_toast_export_bundle(files, unidad_negocio_pk=UNIT_PK_A)
    assert len(processed.orders) == 1
    assert processed.orders[0].status == "PARTIALLY_REFUNDED"
    aggs = aggregate_toast_orders_daily(processed.orders)
    assert len(aggs) == 1
    agg = aggs[0]
    assert agg.ventas_total_con_iva == Decimal("860.00")
    assert agg.subtotal_sin_iva == Decimal("741.38")
    assert agg.impuestos_total == Decimal("118.62")
    assert agg.subtotal_sin_iva + agg.impuestos_total == agg.ventas_total_con_iva
