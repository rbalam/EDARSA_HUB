"""Gate 5B - Fachada administrativa unificada de Conexiones y Comunicaciones.

Solo lectura. Los writers existentes permanecen en sus contratos legacy hasta Gate 5C/5D.
"""

from __future__ import annotations

import logging
from typing import Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from fastapi import Request
from core.rbac.middleware import require_explicit_permission, require_permission
from core.security import get_current_user

from . import service
from . import api_factory_service
from .communications_routes import router as communications_router

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/integrations-center", tags=["Centro de Comunicaciones y Conexiones"])
router.include_router(communications_router)


def _meta() -> Dict:
    return {
        "gate": "5B",
        "source": "EDARSAHUB_SQL_COMPOSED",
        "read_only": True,
        "secrets_exposed": False,
        "production_touched": False,
        "legacy_write_endpoints_preserved": True,
    }


@router.post("/remote-access/rdp-preview")
async def rdp_preview(request: Request, current_user: Dict = Depends(require_permission("SERVIDORES_VER"))):
    """Validate endpoint metadata without network or persistence."""
    import json
    from dataclasses import asdict
    from .rdp_metadata_import import RdpMetadataError, parse_rdp_address
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 2048:
            raise HTTPException(status_code=413, detail="INVALID_SIZE")
        body.extend(chunk)
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        raise HTTPException(status_code=400, detail="INVALID_FIELD") from None
    if not isinstance(payload, dict) or set(payload) - {"address", "port"}:
        raise HTTPException(status_code=400, detail="INVALID_FIELD")
    try:
        result = parse_rdp_address(payload.get("address"), separate_port=payload.get("port"))
    except RdpMetadataError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"status": "SUCCESS", "data": asdict(result), "meta": {"read_only": True, "persisted": False, "connectivity_verified": False}}


@router.post("/remote-access/rdp-export")
async def rdp_export(request: Request, current_user: Dict = Depends(require_permission("SERVIDORES_VER"))):
    """Export a basic configuration; never initiate a remote session."""
    from fastapi.responses import Response
    from .rdp_metadata_export import render_rdp
    preview = await rdp_preview(request, current_user)
    data = preview["data"]
    return Response(content=render_rdp(data["host"], data["port"]), media_type="application/octet-stream", headers={
        "Content-Disposition": 'attachment; filename="edarsa-remote.rdp"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


@router.get("/overview")
async def overview(
    current_user: Dict = Depends(get_current_user),
    _rbac: Dict = Depends(require_explicit_permission("SERVIDORES_VER")),
):
    """Resumen administrativo unico para la futura UI del Centro."""
    try:
        return {"status": "SUCCESS", "data": await service.get_overview(current_user), "meta": _meta()}
    except Exception as exc:
        logger.error("[INTEGRATIONS_CENTER][OVERVIEW] %s", type(exc).__name__)
        raise HTTPException(status_code=500, detail="Error obteniendo resumen de integraciones")


@router.get("/connections")
async def connections(
    include_inactive: bool = Query(True),
    connection_type: Optional[str] = Query(None),
    system_type: Optional[str] = Query(None),
    health_status: Optional[str] = Query(None),
    current_user: Dict = Depends(get_current_user),
    _rbac: Dict = Depends(require_explicit_permission("SERVIDORES_VER")),
):
    """Lista normalizada y RBAC-aware de DATA_SOURCE, API_LOCAL y CORE autorizado."""
    try:
        items = await service.list_connections(
            current_user,
            include_inactive=include_inactive,
            connection_type=connection_type,
            system_type=system_type,
            health_status=health_status,
        )
        return {"status": "SUCCESS", "data": items, "count": len(items), "meta": _meta()}
    except Exception as exc:
        logger.error("[INTEGRATIONS_CENTER][CONNECTIONS] %s", type(exc).__name__)
        raise HTTPException(status_code=500, detail="Error obteniendo conexiones")


@router.get("/connections/{connection_id}")
async def connection_detail(
    connection_id: str,
    current_user: Dict = Depends(get_current_user),
    _rbac: Dict = Depends(require_explicit_permission("SERVIDORES_VER")),
):
    """Detalle administrativo seguro; no descifra ni devuelve secretos."""
    try:
        item = await service.get_connection_detail(current_user, connection_id)
        if not item:
            raise HTTPException(status_code=404, detail="Conexión no encontrada o fuera de alcance")
        return {"status": "SUCCESS", "data": item, "meta": _meta()}
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("[INTEGRATIONS_CENTER][DETAIL] %s", type(exc).__name__)
        raise HTTPException(status_code=500, detail="Error obteniendo detalle de conexión")


@router.get("/catalogs")
async def catalogs(
    current_user: Dict = Depends(get_current_user),
    _rbac: Dict = Depends(require_explicit_permission("SERVIDORES_VER")),
):
    """Catálogos universales ya existentes: capacidades, sync y su relación."""
    _ = current_user
    try:
        return {"status": "SUCCESS", "data": service.get_catalogs(), "meta": _meta()}
    except Exception as exc:
        logger.error("[INTEGRATIONS_CENTER][CATALOGS] %s", type(exc).__name__)
        raise HTTPException(status_code=500, detail="Error obteniendo catálogos de integraciones")


@router.get("/communications")
async def communications(
    current_user: Dict = Depends(require_permission("NOTIFICACIONES_VER")),
):
    """Resumen de Communications respetando el permiso RBAC ya existente."""
    _ = current_user
    try:
        data = service.get_communications_summary()
        data["legacy_route"] = "/api/v2/notificaciones-whatsapp"
        data["governance_status"] = "COMPATIBILITY_UNTIL_GATE_5D"
        return {"status": "SUCCESS", "data": data, "meta": _meta()}
    except Exception as exc:
        logger.error("[INTEGRATIONS_CENTER][COMMUNICATIONS] %s", type(exc).__name__)
        raise HTTPException(status_code=500, detail="Error obteniendo resumen de comunicaciones")


@router.get("/api-factory/overview")
async def api_factory_overview(
    current_user: Dict = Depends(require_permission("SERVIDORES_VER")),
):
    _ = current_user
    return {"status": "SUCCESS", "data": api_factory_service.get_overview(), "meta": _meta()}


@router.get("/api-factory/apis")
async def api_factory_apis(
    current_user: Dict = Depends(require_permission("SERVIDORES_VER")),
):
    _ = current_user
    items = api_factory_service.list_apis()
    return {"status": "SUCCESS", "data": items, "count": len(items), "meta": _meta()}


@router.get("/api-factory/apis/{api_id}/versions")
async def api_factory_versions(
    api_id: str,
    current_user: Dict = Depends(require_permission("SERVIDORES_VER")),
):
    _ = current_user
    items = api_factory_service.list_versions(api_id)
    return {"status": "SUCCESS", "data": items, "count": len(items), "meta": _meta()}


@router.get("/api-factory/consumers")
async def api_factory_consumers(
    current_user: Dict = Depends(require_permission("SERVIDORES_VER")),
):
    _ = current_user
    items = api_factory_service.list_consumers()
    return {"status": "SUCCESS", "data": items, "count": len(items), "meta": _meta()}


@router.get("/api-factory/consumers/{consumer_id}/grants")
async def api_factory_consumer_grants(
    consumer_id: str,
    current_user: Dict = Depends(require_permission("SERVIDORES_VER")),
):
    _ = current_user
    items = api_factory_service.list_consumer_grants(consumer_id)
    return {"status": "SUCCESS", "data": items, "count": len(items), "meta": _meta()}
