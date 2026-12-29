"""Endpoints protegidos del Asistente IA."""

from __future__ import annotations

from typing import Any, Dict, Optional
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
)
from pydantic import BaseModel, Field

from core.rbac.middleware import (
    require_explicit_permission_dual,
)
from modules.ia_assistant import access
from modules.ia_assistant import contextual
from modules.ia_assistant import harness_catalog
from modules.ia_assistant import query_bridge
from modules.ia_assistant import repository
from modules.ia_assistant import service
from modules.ia_assistant.worker_routes import router as worker_router

IA_PERMISSION = "IA_ASSISTANT_VER"

router = APIRouter(
    prefix="/ia",
    tags=["Asistente IA"],
)
router.include_router(worker_router)


class CrearSesionRequest(BaseModel):
    titulo: Optional[str] = Field(
        default=None,
        max_length=300,
    )


class ChatRequest(BaseModel):
    sesion_id: UUID
    mensaje: str = Field(
        ...,
        min_length=1,
        max_length=8000,
    )
    contexto_vista: Optional[Dict[str, Any]] = None


def _current_email(
    current_user: dict,
) -> str:
    email = str(
        current_user.get("email")
        or ""
    ).strip().lower()

    if not email:
        raise HTTPException(
            status_code=403,
            detail={
                "error": (
                    "IDENTIDAD_INCOMPLETA"
                ),
                "mensaje": (
                    "El usuario autenticado "
                    "no contiene una identidad "
                    "de email válida"
                ),
            },
        )

    return email


def _translate_error(
    exc: Exception,
) -> None:
    if isinstance(
        exc,
        service.SessionNotFoundError,
    ):
        raise HTTPException(
            status_code=404,
            detail="Sesión no encontrada",
        ) from exc

    if isinstance(
        exc,
        repository.SchemaNotReadyError,
    ):
        raise HTTPException(
            status_code=503,
            detail=(
                "El esquema SQL "
                "del Asistente IA "
                "no está disponible"
            ),
        ) from exc

    if isinstance(
        exc,
        service.LLMTimeoutError,
    ):
        raise HTTPException(
            status_code=504,
            detail=(
                "El proveedor IA excedió "
                "el tiempo límite"
            ),
        ) from exc

    if isinstance(
        exc,
        service.LLMProviderError,
    ):
        if str(exc) == "IA_INFERENCE_ROUTE_REQUIRED":
            raise HTTPException(
                status_code=503,
                detail="Jarvis aún no tiene una ruta de IA autorizada. Solicita al administrador que valide la integración. No se obtuvo una respuesta.",
            ) from exc
        raise HTTPException(
            status_code=503,
            detail=(
                "El proveedor IA "
                "no está disponible"
            ),
        ) from exc

    if isinstance(
        exc,
        ValueError,
    ):
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    raise exc


@router.get("/health")
async def health(
    current_user: dict = Depends(
        require_explicit_permission_dual(
            IA_PERMISSION
        )
    ),
):
    _current_email(current_user)
    return service.health()


@router.get("/capacidades")
async def listar_capacidades(
    current_user: dict = Depends(
        require_explicit_permission_dual(
            IA_PERMISSION
        )
    ),
):
    _current_email(current_user)
    try:
        return harness_catalog.describe_registered_capabilities(current_user)
    except harness_catalog.HarnessCatalogAccessDenied as exc:
        raise HTTPException(
            status_code=403,
            detail="Catálogo de capacidades IA no autorizado",
        ) from exc


@router.get("/sesiones")
async def listar_sesiones(
    current_user: dict = Depends(
        require_explicit_permission_dual(
            IA_PERMISSION
        )
    ),
):
    try:
        return {
            "success": True,
            "sesiones": (
                service.listar_sesiones(
                    _current_email(
                        current_user
                    )
                )
            ),
        }

    except Exception as exc:
        _translate_error(exc)


@router.post("/sesiones")
async def crear_sesion(
    request: CrearSesionRequest,
    current_user: dict = Depends(
        require_explicit_permission_dual(
            IA_PERMISSION
        )
    ),
):
    try:
        title = (
            request.titulo.strip()
            if request.titulo
            else None
        )

        sesion = service.crear_sesion(
            _current_email(
                current_user
            ),
            title,
        )

        return {
            "success": True,
            "sesion": sesion,
            **sesion,
        }

    except Exception as exc:
        _translate_error(exc)


@router.get(
    "/sesiones/{sesion_id}/mensajes"
)
async def obtener_mensajes(
    sesion_id: UUID,
    current_user: dict = Depends(
        require_explicit_permission_dual(
            IA_PERMISSION
        )
    ),
):
    try:
        return {
            "success": True,
            "mensajes": (
                service.obtener_mensajes(
                    str(sesion_id),
                    _current_email(
                        current_user
                    ),
                )
            ),
        }

    except Exception as exc:
        _translate_error(exc)


@router.delete(
    "/sesiones/{sesion_id}"
)
async def eliminar_sesion(
    sesion_id: UUID,
    current_user: dict = Depends(
        require_explicit_permission_dual(
            IA_PERMISSION
        )
    ),
):
    try:
        service.eliminar_sesion(
            str(sesion_id),
            _current_email(
                current_user
            ),
        )

        return {
            "success": True,
        }

    except Exception as exc:
        _translate_error(exc)


@router.post("/chat")
async def chat(
    request: ChatRequest,
    http_request: Request,
    current_user: dict = Depends(
        require_explicit_permission_dual(
            IA_PERMISSION
        )
    ),
):
    try:
        message = (
            request.mensaje.strip()
        )

        if not message:
            raise ValueError(
                "El mensaje no puede "
                "estar vacío"
            )

        session_id = str(request.sesion_id)
        view_context = contextual.normalize_view_context(
            request.contexto_vista
        )
        access_context = access.build_ai_access_context(current_user)
        if access_context.get("authorized") is not True:
            raise HTTPException(status_code=403, detail="Alcance IA no autorizado")

        if not repository.session_exists_for_user(session_id, _current_email(current_user)):
            raise service.SessionNotFoundError("Sesión no encontrada")

        catalog = query_bridge.build_readonly_catalog(http_request.app)
        local = await query_bridge.monthly_sales_answer(http_request, catalog, message)
        if local is not None:
            answer, source = local
            if not repository.save_exchange(
                sesion_id=session_id, usuario_email=_current_email(current_user),
                user_text=message, assistant_text=answer,
            ):
                raise service.SessionNotFoundError("Sesión no encontrada")
            return {
                "success": True, "sesion_id": session_id, "respuesta": answer,
                "modelo": "KPIsCanonicosService", "data_sources": [source],
                "datasets": [], "acciones_ui": [], "source_policy": "EDARSAHUB_ONLY",
                "contexto_vista_aceptado": bool(view_context),
            }
        prompt_catalog = query_bridge.catalog_for_prompt(
            catalog,
            message,
            context_text=str(view_context),
        )
        planned = await service.plan_system_queries(
            session_id,
            message,
            prompt_catalog,
            view_context=view_context,
            access_context=access_context,
        )
        system_context = await query_bridge.execute_planned_queries(
            http_request.app,
            catalog,
            planned,
            authorization=http_request.headers.get("authorization"),
            cookie=http_request.headers.get("cookie"),
        )

        response = await service.enviar_mensaje(
            session_id,
            _current_email(
                current_user
            ),
            message,
            system_context=system_context,
            view_context=view_context,
            access_context=access_context,
        )
        response["acciones_ui"] = await service.plan_contextual_actions(
            session_id,
            message,
            response.get("respuesta") or "",
            view_context,
            datasets=response.get("datasets") or [],
        )
        response["contexto_vista_aceptado"] = bool(view_context)
        return response

    except Exception as exc:
        _translate_error(exc)
