"""Módulo Catálogo Comercial Enriquecido e Inteligencia de Productos (SQL-first, NO-LIVE)."""

from fastapi import APIRouter

from modules.comercial_enriquecido.routes import router as _catalogo_enriquecido_router
from modules.comercial_enriquecido.inteligencia_productos_routes import (
    router as _inteligencia_productos_router,
)

comercial_enriquecido_router = APIRouter()
comercial_enriquecido_router.include_router(_catalogo_enriquecido_router)
comercial_enriquecido_router.include_router(_inteligencia_productos_router)

__all__ = ["comercial_enriquecido_router"]
