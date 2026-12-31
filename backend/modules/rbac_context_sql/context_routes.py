import asyncio
import logging
from fastapi import APIRouter, Depends, HTTPException
from typing import Dict, Optional
from core.security import get_current_user_dual_dependency
from core.auth.sql_user_identity import enrich_current_user_with_sql_id
from modules.rbac_context_sql.context_service import RBACContextService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["RBAC Context Access"])
service = RBACContextService()


def _clean_optional_unit(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


@router.get("/auth/access-context")
async def get_access_context(
    unidad_negocio_id: Optional[str] = None,
    empresa_id: Optional[int] = None,
    sucursal_id: Optional[int] = None,
    current_user: Dict = Depends(get_current_user_dual_dependency()),
):
    current_user = await asyncio.to_thread(enrich_current_user_with_sql_id, current_user)
    if not current_user.get("usuario_id") and not current_user.get("UsuarioID"):
        raise HTTPException(status_code=403, detail="Identidad SQL canónica requerida")
    normalized_unit = _clean_optional_unit(unidad_negocio_id)
    try:
        ctx = await asyncio.to_thread(
            service.get_user_context,
            current_user,
            unidad_negocio_id=normalized_unit,
            empresa_id=empresa_id,
            sucursal_id=sucursal_id,
            raise_on_forbidden=True,
            raise_on_infra_error=True,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning(
            "[RBAC_CONTEXT] Error temporal resolviendo access-context para UsuarioID=%s: %s",
            current_user.get("usuario_id") or current_user.get("UsuarioID"),
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": "RBAC_CONTEXT_TRANSIENT_ERROR",
                "message": "Error temporal consultando contexto de acceso en SQL. Intenta nuevamente.",
            },
        ) from exc
    if not ctx:
        raise HTTPException(status_code=404, detail="No se pudo resolver el contexto del usuario")
    return ctx


@router.post("/auth/access-context/select-unit")
async def select_access_unit(
    body: Dict,
    current_user: Dict = Depends(get_current_user_dual_dependency()),
):
    current_user = await asyncio.to_thread(enrich_current_user_with_sql_id, current_user)
    if not current_user.get("usuario_id") and not current_user.get("UsuarioID"):
        raise HTTPException(status_code=403, detail="Identidad SQL canónica requerida")
    unidad_negocio_id = _clean_optional_unit(body.get("unidad_negocio_id"))
    empresa_id = body.get("empresa_id")
    sucursal_id = body.get("sucursal_id")
    if unidad_negocio_id is None and empresa_id is None and sucursal_id is None:
        raise HTTPException(status_code=400, detail="Debe especificar unidad_negocio_id, empresa_id o sucursal_id")
    try:
        ctx = await asyncio.to_thread(
            service.get_user_context,
            current_user,
            unidad_negocio_id=unidad_negocio_id,
            empresa_id=empresa_id,
            sucursal_id=sucursal_id,
            raise_on_forbidden=True,
            raise_on_infra_error=True,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning(
            "[RBAC_CONTEXT] Error temporal seleccionando unidad para UsuarioID=%s: %s",
            current_user.get("usuario_id") or current_user.get("UsuarioID"),
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail={
                "error_code": "RBAC_CONTEXT_TRANSIENT_ERROR",
                "message": "Error temporal actualizando unidad de negocio en SQL. Intenta nuevamente.",
            },
        ) from exc
    if not ctx:
        raise HTTPException(status_code=404, detail="No se pudo resolver el contexto de la unidad")
    return ctx
