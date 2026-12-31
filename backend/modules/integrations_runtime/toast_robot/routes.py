"""Endpoints REST del Robot Universal Toast POS con RBAC estricto y aislamiento empresa/unidad.

Reglas de seguridad y arquitectura:
- Montado bajo `/api/integrations-runtime/toast` (no altera la fachada READ_ONLY Gate 5B
  de `/api/integrations-center/*` ni viola el contrato de conteo de `core/scheduler/routes.py`).
- Reutiliza permisos canonicos existentes (`SERVIDORES_VER`, `SCHEDULER_VER`,
  `SCHEDULER_GESTIONAR`, `SCHEDULER_ADMIN`, `COMERCIAL_VER`); no crea permisos paralelos.
- Nunca expone secretos ni credenciales.
- Disenado para ser consumible por usuarios sin conocimientos informaticos
  (mensajes en espanol claro, validacion dry-run previa, indicadores de frescura).
"""
from __future__ import annotations

import base64
from dataclasses import asdict
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from core.rbac.middleware import require_explicit_permission_dual, require_permission

from .channels import (
    TOAST_OFFICIAL_MCP_AVAILABLE,
    TOAST_SFTP_RETENTION_DAYS,
    ToastChannel,
    ToastChannelPolicy,
    select_toast_channel,
)
from .file_processor import (
    TOAST_CORE_EXPORT_FILES,
    ToastFileValidationError,
    ToastSchemaDriftError,
    parse_toast_export_bundle,
)
from .persistence import aggregate_toast_orders_daily
from .robot import ToastRobotConfig, ToastUniversalRobot

router = APIRouter(
    prefix="/api/integrations-runtime/toast",
    tags=["Integraciones - Robot Toast POS"],
)

# Registro controlado en proceso por clave de scope (empresa_id, unidad_negocio_pk, connection_id)
_ROBOT_REGISTRY: Dict[str, ToastUniversalRobot] = {}


def _scope_key(empresa_id: int, unidad_negocio_pk: str, connection_id: str) -> str:
    return f"{int(empresa_id)}:{str(UUID(unidad_negocio_pk)).lower()}:{str(UUID(connection_id)).lower()}"


def _assert_user_scope(current_user: Dict[str, Any], *, empresa_id: int, unidad_negocio_pk: str) -> None:
    """Valida aislamiento empresa/unidad cuando el usuario posee alcance acotado."""
    if not current_user:
        raise HTTPException(status_code=401, detail="Sesion requerida")
    if current_user.get("es_superadmin") or current_user.get("es_admin"):
        return
    role_code = str(
        current_user.get("role_code")
        or current_user.get("CodigoRol")
        or current_user.get("role")
        or ""
    ).strip().upper()
    if role_code in {"SUPERADMIN", "ADMIN"}:
        return

    allowed_empresas = current_user.get("empresas_asignadas") or current_user.get("empresa_ids")
    if isinstance(allowed_empresas, (list, tuple, set)) and len(allowed_empresas) > 0:
        if int(empresa_id) not in {int(x) for x in allowed_empresas}:
            raise HTTPException(
                status_code=403,
                detail="Acceso denegado: la empresa solicitada esta fuera de tu alcance asignado.",
            )

    allowed_units = current_user.get("unidades_asignadas") or current_user.get("unidad_ids")
    if isinstance(allowed_units, (list, tuple, set)) and len(allowed_units) > 0:
        norm_allowed = {str(x).strip().lower() for x in allowed_units}
        if str(unidad_negocio_pk).strip().lower() not in norm_allowed:
            raise HTTPException(
                status_code=403,
                detail="Acceso denegado: la unidad de negocio solicitada esta fuera de tu alcance.",
            )


def get_or_create_toast_robot(
    *,
    connection_id: str,
    empresa_id: int,
    unidad_negocio_pk: str,
    unidad_codigo: str,
    environment: str = "DEVELOPMENT",
    preferred_channel: ToastChannel = ToastChannel.MANUAL_EXPORT,
    timezone_iana: str = "America/Mexico_City",
    default_currency: str = "MXN",
    sftp_enabled: bool = False,
    sftp_commercial_terms_verified: bool = False,
    paid_api_enabled: bool = False,
    paid_api_authorized: bool = False,
) -> ToastUniversalRobot:
    key = _scope_key(empresa_id, unidad_negocio_pk, connection_id)
    existing = _ROBOT_REGISTRY.get(key)
    if existing is not None:
        return existing
    policy = ToastChannelPolicy(
        connection_id=str(UUID(connection_id)),
        empresa_id=int(empresa_id),
        unidad_negocio_pk=str(UUID(unidad_negocio_pk)),
        environment=environment,
        preferred_channel=preferred_channel,
        sftp_enabled=sftp_enabled,
        sftp_commercial_terms_verified=sftp_commercial_terms_verified,
        paid_api_enabled=paid_api_enabled,
        paid_api_authorized=paid_api_authorized,
    )
    robot = ToastUniversalRobot(
        ToastRobotConfig(
            policy=policy,
            unidad_codigo=unidad_codigo.strip().upper(),
            timezone_iana=timezone_iana,
            default_currency=default_currency,
        )
    )
    _ROBOT_REGISTRY[key] = robot
    return robot


class ToastManualRunRequest(BaseModel):
    connection_id: str
    empresa_id: int = Field(..., ge=1)
    unidad_negocio_pk: str
    unidad_codigo: str = Field(..., min_length=1, max_length=80)
    fecha_desde: date
    fecha_hasta: date
    dry_run: bool = True
    reprocess_authorized: bool = False
    resume_from_run_id: Optional[str] = None
    preferred_channel: str = ToastChannel.MANUAL_EXPORT.value
    timezone_iana: str = "America/Mexico_City"
    default_currency: str = "MXN"


class ToastBase64FilePayload(BaseModel):
    filename: str
    content_base64: str


class ToastJsonImportRequest(BaseModel):
    connection_id: str
    empresa_id: int = Field(..., ge=1)
    unidad_negocio_pk: str
    unidad_codigo: str = Field(..., min_length=1, max_length=80)
    dry_run: bool = True
    require_complete_bundle: bool = False
    reprocess_authorized: bool = False
    timezone_iana: str = "America/Mexico_City"
    default_currency: str = "MXN"
    files: List[ToastBase64FilePayload]


@router.get("/status")
async def toast_robot_status(
    connection_id: Optional[str] = Query(None),
    empresa_id: Optional[int] = Query(None, ge=1),
    unidad_negocio_pk: Optional[str] = Query(None),
    current_user: Dict = Depends(require_permission("SCHEDULER_VER")),
):
    """Devuelve estado operativo, canal activo, frescura y guias para personal no tecnico."""
    if connection_id and empresa_id and unidad_negocio_pk:
        _assert_user_scope(current_user, empresa_id=empresa_id, unidad_negocio_pk=unidad_negocio_pk)
        try:
            key = _scope_key(empresa_id, unidad_negocio_pk, connection_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="Identificadores UUID invalidos")
        robot = _ROBOT_REGISTRY.get(key)
        if robot is not None:
            return {"status": "SUCCESS", "data": robot.get_status()}

    robots_summary = []
    for robot in _ROBOT_REGISTRY.values():
        try:
            _assert_user_scope(
                current_user,
                empresa_id=robot.config.policy.empresa_id,
                unidad_negocio_pk=robot.config.policy.unidad_negocio_pk,
            )
            robots_summary.append(robot.get_status())
        except HTTPException:
            continue

    return {
        "status": "SUCCESS",
        "data": {
            "provider": "TOAST_POS",
            "architecture": "MULTICHANNEL_SQL_FIRST",
            "priority_channel": ToastChannel.MANUAL_EXPORT.value,
            "sftp_retention_days": TOAST_SFTP_RETENTION_DAYS,
            "official_mcp_available": TOAST_OFFICIAL_MCP_AVAILABLE,
            "supported_files": list(TOAST_CORE_EXPORT_FILES),
            "paid_connectors_auto_enabled": False,
            "production_touched": False,
            "configured_robots": robots_summary,
            "human_guide_es": (
                "Sube los archivos CSV o Excel descargados de Toast Web "
                "(OrderDetails, PaymentDetails, ItemSelectionDetails y ModifiersSelectionDetails). "
                "Primero usa 'Validar archivos' para revisar totales sin modificar datos."
            ),
        },
    }


@router.post("/validate-files")
async def validate_toast_files_multipart(
    unidad_negocio_pk: str = Form(...),
    empresa_id: int = Form(...),
    timezone_iana: str = Form("America/Mexico_City"),
    default_currency: str = Form("MXN"),
    files: List[UploadFile] = File(...),
    current_user: Dict = Depends(require_permission("SCHEDULER_VER")),
):
    """Validacion previa (dry-run) de archivos CSV/Excel Toast sin escribir en base de datos."""
    _assert_user_scope(current_user, empresa_id=empresa_id, unidad_negocio_pk=unidad_negocio_pk)
    if not files:
        raise HTTPException(status_code=400, detail="Selecciona al menos OrderDetails.csv o .xlsx")

    file_map: Dict[str, bytes] = {}
    for upload in files:
        raw = await upload.read()
        file_map[upload.filename or "upload.csv"] = raw

    try:
        bundle = parse_toast_export_bundle(
            file_map,
            unidad_negocio_pk=unidad_negocio_pk,
            timezone_iana=timezone_iana,
            default_currency=default_currency,
            require_complete_bundle=False,
        )
    except ToastSchemaDriftError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "SCHEMA_DRIFT_DETECTED",
                "file_kind": exc.file_kind,
                "missing_fields": list(exc.missing_fields),
                "message_es": (
                    f"El archivo {exc.file_kind} cambio de formato y faltan columnas obligatorias: "
                    f"{', '.join(exc.missing_fields)}."
                ),
            },
        )
    except ToastFileValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    daily = aggregate_toast_orders_daily(bundle.orders)
    return {
        "status": "SUCCESS",
        "dry_run": True,
        "persisted": False,
        "data": {
            "completeness_status": bundle.completeness_status,
            "missing_files": list(bundle.missing_files),
            "bundle_sha256": bundle.bundle_sha256,
            "orders_count": len(bundle.orders),
            "warnings": list(bundle.warnings),
            "expiry_assessment": bundle.expiry_assessment,
            "artifacts": [asdict(a) for a in bundle.artifacts],
            "daily_summary": [
                {
                    "fecha_operacion": d.fecha_operacion.isoformat(),
                    "currency": d.currency,
                    "ordenes_activas": d.ordenes_activas,
                    "ordenes_canceladas": d.ordenes_canceladas,
                    "ordenes_devueltas": d.ordenes_devueltas,
                    "pax_total": d.pax_total,
                    "ventas_total_con_iva": str(d.ventas_total_con_iva),
                    "propinas_total": str(d.propinas_total),
                    "cheque_promedio": str(d.cheque_promedio),
                    "consumo_por_persona": str(d.consumo_por_persona),
                }
                for d in daily
            ],
        },
    }


@router.post("/import-manual")
async def import_toast_manual_json(
    payload: ToastJsonImportRequest,
    current_user: Dict = Depends(require_explicit_permission_dual("SCHEDULER_ADMIN")),
):
    """Importacion manual autorizada de archivos CSV/Excel Toast (Canal A costo cero)."""
    _assert_user_scope(
        current_user,
        empresa_id=payload.empresa_id,
        unidad_negocio_pk=payload.unidad_negocio_pk,
    )
    if not payload.files:
        raise HTTPException(status_code=400, detail="Debe incluir al menos OrderDetails.csv")

    files_map: Dict[str, bytes] = {}
    for item in payload.files:
        try:
            files_map[item.filename] = base64.b64decode(item.content_base64, validate=True)
        except Exception:
            raise HTTPException(status_code=400, detail=f"Base64 invalido para archivo {item.filename}")

    try:
        robot = get_or_create_toast_robot(
            connection_id=payload.connection_id,
            empresa_id=payload.empresa_id,
            unidad_negocio_pk=payload.unidad_negocio_pk,
            unidad_codigo=payload.unidad_codigo,
            timezone_iana=payload.timezone_iana,
            default_currency=payload.default_currency,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    result = robot.import_manual_bundle(
        files_map,
        dry_run=payload.dry_run,
        require_complete_bundle=payload.require_complete_bundle,
        reprocess_authorized=payload.reprocess_authorized,
    )
    if not result.ok:
        raise HTTPException(
            status_code=422,
            detail={
                "sync_run_id": result.sync_run_id,
                "error_code": result.error_code,
                "error_message": result.error_message,
                "alerts": list(result.alerts),
            },
        )

    return {
        "status": "SUCCESS",
        "data": {
            "sync_run_id": result.sync_run_id,
            "run_status": result.status,
            "dry_run": payload.dry_run,
            "channel": result.channel_decision.selected_channel.value,
            "zero_cost_guaranteed": result.channel_decision.zero_cost_guaranteed,
            "records_processed": result.records_processed,
            "records_inserted": result.records_inserted,
            "records_updated": result.records_updated,
            "records_unchanged": result.records_unchanged,
            "records_blocked_homologation": result.records_blocked_homologation,
            "bundle_hashes": list(result.bundle_hashes),
            "warnings": list(result.warnings),
            "alerts": list(result.alerts),
            "incidents": [asdict(i) for i in result.incidents],
            "preview": list(result.persisted_records_preview),
        },
    }


@router.post("/sync/run")
async def run_toast_sync_manual(
    payload: ToastManualRunRequest,
    current_user: Dict = Depends(require_explicit_permission_dual("SCHEDULER_ADMIN")),
):
    """Dispara sincronizacion Toast controlada por rango de fechas y canal autorizado."""
    _assert_user_scope(
        current_user,
        empresa_id=payload.empresa_id,
        unidad_negocio_pk=payload.unidad_negocio_pk,
    )
    if payload.fecha_hasta < payload.fecha_desde:
        raise HTTPException(status_code=400, detail="fecha_hasta no puede ser menor que fecha_desde")
    if (payload.fecha_hasta - payload.fecha_desde).days + 1 > 31:
        raise HTTPException(status_code=400, detail="El rango maximo por ejecucion manual es de 31 dias.")

    try:
        pref = ToastChannel(payload.preferred_channel)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Canal Toast invalido: {payload.preferred_channel}")

    robot = get_or_create_toast_robot(
        connection_id=payload.connection_id,
        empresa_id=payload.empresa_id,
        unidad_negocio_pk=payload.unidad_negocio_pk,
        unidad_codigo=payload.unidad_codigo,
        preferred_channel=pref,
        timezone_iana=payload.timezone_iana,
        default_currency=payload.default_currency,
    )
    result = robot.run_sync(
        date_from=payload.fecha_desde,
        date_to=payload.fecha_hasta,
        dry_run=payload.dry_run,
        reprocess_authorized=payload.reprocess_authorized,
        resume_from_run_id=payload.resume_from_run_id,
    )
    return {
        "status": "SUCCESS" if result.ok else "ERROR",
        "data": {
            "sync_run_id": result.sync_run_id,
            "run_status": result.status,
            "channel_decision": asdict(result.channel_decision),
            "records_processed": result.records_processed,
            "records_inserted": result.records_inserted,
            "records_updated": result.records_updated,
            "records_unchanged": result.records_unchanged,
            "records_blocked_homologation": result.records_blocked_homologation,
            "warnings": list(result.warnings),
            "alerts": list(result.alerts),
        },
    }


@router.post("/sync/{sync_run_id}/{action}")
async def control_toast_sync_run(
    sync_run_id: str,
    action: str,
    current_user: Dict = Depends(require_explicit_permission_dual("SCHEDULER_GESTIONAR")),
):
    """Pausa, reanuda o cancela una ejecucion Toast con checkpoint persistido."""
    normalized = action.strip().lower()
    if normalized not in {"pause", "resume", "cancel"}:
        raise HTTPException(status_code=400, detail="Accion permitida: pause, resume o cancel")

    for robot in _ROBOT_REGISTRY.values():
        cp = robot.get_checkpoint(sync_run_id)
        if cp is None:
            continue
        _assert_user_scope(
            current_user,
            empresa_id=robot.config.policy.empresa_id,
            unidad_negocio_pk=robot.config.policy.unidad_negocio_pk,
        )
        if normalized == "pause":
            updated = robot.pause_run(sync_run_id)
        elif normalized == "resume":
            updated = robot.resume_run(sync_run_id)
        else:
            updated = robot.cancel_run(sync_run_id)
        return {
            "status": "SUCCESS",
            "data": {
                "sync_run_id": sync_run_id,
                "action": normalized,
                "checkpoint_status": updated.status,
            },
        }
    raise HTTPException(status_code=404, detail=f"Ejecucion Toast no encontrada: {sync_run_id}")


@router.get("/reconciliation")
async def get_toast_reconciliation(
    connection_id: str = Query(...),
    empresa_id: int = Query(..., ge=1),
    unidad_negocio_pk: str = Query(...),
    current_user: Dict = Depends(require_permission("COMERCIAL_VER")),
):
    """Consulta conciliacion comercial Toast (solo lectura, sin sobrescribir KPIs)."""
    _assert_user_scope(current_user, empresa_id=empresa_id, unidad_negocio_pk=unidad_negocio_pk)
    try:
        key = _scope_key(empresa_id, unidad_negocio_pk, connection_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="UUID invalido")
    robot = _ROBOT_REGISTRY.get(key)
    if robot is None:
        return {
            "status": "SUCCESS",
            "data": {
                "read_only_kpi_check": True,
                "kpi_table_modified": False,
                "orders_loaded": 0,
                "daily_aggregates": [],
            },
        }
    daily = aggregate_toast_orders_daily(robot._in_memory_orders_store.values())
    return {
        "status": "SUCCESS",
        "data": {
            "unidad_codigo": robot.config.unidad_codigo,
            "read_only_kpi_check": True,
            "kpi_table_modified": False,
            "orders_loaded": len(robot._in_memory_orders_store),
            "daily_aggregates": [
                {
                    "fecha_operacion": d.fecha_operacion.isoformat(),
                    "currency": d.currency,
                    "ordenes_activas": d.ordenes_activas,
                    "ordenes_canceladas": d.ordenes_canceladas,
                    "ordenes_devueltas": d.ordenes_devueltas,
                    "pax_total": d.pax_total,
                    "ventas_total_con_iva": str(d.ventas_total_con_iva),
                    "propinas_total": str(d.propinas_total),
                    "cheque_promedio": str(d.cheque_promedio),
                    "consumo_por_persona": str(d.consumo_por_persona),
                    "formas_pago": d.formas_pago,
                }
                for d in daily
            ],
        },
    }
