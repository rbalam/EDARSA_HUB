"""
EDARSA HUB - Rutas de Menús Gobernados (P5-10B)
===============================================
API para obtener menús dinámicos 100% SQL canónico.
NO HAY HARDCODES de emails ni roles.
"""

import asyncio
from fastapi import APIRouter, Depends, Body, HTTPException
from typing import Dict, Optional, Any
import logging

from core.security import get_current_user_dual_dependency
from .menu_service import get_menu_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/sistema/menus", tags=["Sistema - Menús"])


@router.get("/usuario", summary="Menús del Usuario Actual")
async def obtener_menus_usuario(
    unidad_negocio_id: Optional[str] = None,
    current_user: Dict = Depends(get_current_user_dual_dependency())
):
    """
    P5-10B: Menús 100% SQL canónico sin hardcodes.
    El backend determina permisos desde SQL.
    Si se envía `unidad_negocio_id`, los módulos se filtran por el contexto
    activo del usuario (Usuario_RolesContexto) en esa unidad de negocio.
    """
    normalized_unit = str(unidad_negocio_id).strip() if unidad_negocio_id and str(unidad_negocio_id).strip() else None
    service = get_menu_service()
    try:
        resolved = await asyncio.to_thread(
            service.obtener_menus_current_user,
            current_user,
            normalized_unit,
        )
    except PermissionError as exc:
        logger.warning(
            "[MENU_SERVICE] Unidad fuera de alcance rechazada fail-closed para UsuarioID=%s",
            current_user.get("usuario_id") or current_user.get("UsuarioID"),
        )
        raise HTTPException(
            status_code=403,
            detail={
                "error_code": "MENU_UNIT_OUT_OF_SCOPE",
                "message": str(exc),
            },
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning(
            "[MENU_SERVICE] Error temporal consultando menús SQL para UsuarioID=%s: %s",
            current_user.get("usuario_id") or current_user.get("UsuarioID"),
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": "MENU_BACKEND_UNAVAILABLE",
                "message": "Error temporal cargando menús autorizados desde SQL. Intenta nuevamente.",
            },
        ) from exc

    menus = resolved["menus"]

    return {
        "modulos": menus,
        "total": len(menus),
        "es_super_admin": resolved["es_superadmin"],
        "unidad_negocio_id": normalized_unit,
        "resolved_unidad_negocio_id": resolved.get("resolved_unidad_negocio_id"),
        "context_resolution_mode": resolved.get("context_resolution_mode"),
        "inconsistency_detected": bool(resolved.get("inconsistency_detected", False)),
        "inconsistency_code": resolved.get("inconsistency_code"),
        "source": "SQL_MENU_CANONICO",
        "hardcoded": False
    }

@router.get("/favoritos", summary="Favoritos de Menú del Usuario Actual")
async def obtener_menu_favoritos(
    current_user: Dict = Depends(get_current_user_dual_dependency())
):
    """
    Favoritos de menú por usuario desde SQL canónico.
    No usa MongoDB. No duplica el menú: guarda solo rutas permitidas.
    """
    service = get_menu_service()
    try:
        return await asyncio.to_thread(service.obtener_favoritos_current_user, current_user)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning(
            "[MENU_FAVORITES] Error temporal consultando favoritos SQL para UsuarioID=%s: %s",
            current_user.get("usuario_id") or current_user.get("UsuarioID"),
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": "MENU_FAVORITES_BACKEND_UNAVAILABLE",
                "message": "Error temporal cargando favoritos desde SQL. Intenta nuevamente.",
            },
        ) from exc


@router.put("/favoritos", summary="Actualizar Favoritos de Menú del Usuario Actual")
async def actualizar_menu_favoritos(
    payload: Dict[str, Any] = Body(...),
    current_user: Dict = Depends(get_current_user_dual_dependency())
):
    """
    Persiste favoritos por usuario en SQL canónico.
    Payload: { "rutas": ["/comercial", "/tablero-ejecutivo"], "client_seq": 1 }
    """
    rutas = payload.get("rutas") if isinstance(payload, dict) else []
    raw_seq = payload.get("client_seq") if isinstance(payload, dict) else None
    client_seq = raw_seq if isinstance(raw_seq, int) and not isinstance(raw_seq, bool) else None
    service = get_menu_service()
    try:
        result = await asyncio.to_thread(service.actualizar_favoritos_current_user, current_user, rutas)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning(
            "[MENU_FAVORITES] Error temporal guardando favoritos SQL para UsuarioID=%s: %s",
            current_user.get("usuario_id") or current_user.get("UsuarioID"),
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": "MENU_FAVORITES_BACKEND_UNAVAILABLE",
                "message": "Error temporal guardando favoritos en SQL. Intenta nuevamente.",
            },
        ) from exc

    if client_seq is not None and isinstance(result, dict):
        result = {**result, "client_seq": client_seq}
    return result

