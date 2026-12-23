"""EDARSAHUB BOS — Robot Universal Toast POS (multicanal, SQL-first, costo cero prioritario).

Reutiliza infraestructura canonica existente de EDARSAHUB sin crear tablas
paralelas, sin crear un segundo Scheduler ni un centro de conexiones paralelo,
y preservando intactos los modulos certificados:
- toast_auth.py
- toast_orders.py
- toast_orders_pagination.py
- rest_transport.py
- rest_retry.py
- external_ids.py
- sync_ledger.py
- health.py
"""
from __future__ import annotations

from .channels import (
    TOAST_OFFICIAL_MCP_AVAILABLE,
    TOAST_SFTP_RETENTION_DAYS,
    ToastChannel,
    ToastChannelDecision,
    ToastChannelPolicy,
    ToastMcpAdapterProtocol,
    ToastOfficialApiChannelAdapter,
    ToastSftpChannelAdapter,
    select_toast_channel,
)
from .file_processor import (
    TOAST_CORE_EXPORT_FILES,
    ToastExportBundle,
    ToastFileArtifact,
    ToastNormalizedOrder,
    ToastSchemaDriftError,
    assess_export_expiry_risk,
    compute_bytes_sha256,
    parse_toast_export_bundle,
    parse_toast_file_bytes,
)
from .homologation import (
    TOAST_ID_EXPORT_LOCATION,
    TOAST_ID_EXPORT_ORDER,
    TOAST_ID_ORDER_GUID,
    TOAST_ID_RESTAURANT_GUID,
    ToastHomologationDecision,
    ToastHomologationIncident,
    ToastMultichannelHomologator,
    build_canonical_sale_id,
)
from .persistence import (
    ToastCommercialReconciliationReport,
    ToastPersistenceResult,
    ToastSyncSalesMapper,
    build_toast_sync_sales_record,
    reconcile_toast_sales_with_kpis,
    upsert_toast_order_atomic,
)
from .robot import (
    ToastExecutionCheckpoint,
    ToastFreshnessStatus,
    ToastQuotaGuard,
    ToastRobotConfig,
    ToastRobotRunResult,
    ToastUniversalRobot,
    split_toast_date_range,
)

__all__ = [
    "TOAST_OFFICIAL_MCP_AVAILABLE",
    "TOAST_SFTP_RETENTION_DAYS",
    "ToastChannel",
    "ToastChannelDecision",
    "ToastChannelPolicy",
    "ToastMcpAdapterProtocol",
    "ToastOfficialApiChannelAdapter",
    "ToastSftpChannelAdapter",
    "select_toast_channel",
    "TOAST_CORE_EXPORT_FILES",
    "ToastExportBundle",
    "ToastFileArtifact",
    "ToastNormalizedOrder",
    "ToastSchemaDriftError",
    "assess_export_expiry_risk",
    "compute_bytes_sha256",
    "parse_toast_export_bundle",
    "parse_toast_file_bytes",
    "TOAST_ID_EXPORT_LOCATION",
    "TOAST_ID_EXPORT_ORDER",
    "TOAST_ID_ORDER_GUID",
    "TOAST_ID_RESTAURANT_GUID",
    "ToastHomologationDecision",
    "ToastHomologationIncident",
    "ToastMultichannelHomologator",
    "build_canonical_sale_id",
    "ToastCommercialReconciliationReport",
    "ToastPersistenceResult",
    "ToastSyncSalesMapper",
    "build_toast_sync_sales_record",
    "reconcile_toast_sales_with_kpis",
    "upsert_toast_order_atomic",
    "ToastExecutionCheckpoint",
    "ToastFreshnessStatus",
    "ToastQuotaGuard",
    "ToastRobotConfig",
    "ToastRobotRunResult",
    "ToastUniversalRobot",
    "split_toast_date_range",
]
