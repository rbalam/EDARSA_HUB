from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
FASE 2A - Router Principal Módulo Operativo
CAB-003 | EDARSA HUB

Prefijo: /api/v2
Agrupa todos los sub-routers del módulo operativo.
"""
from fastapi import APIRouter
from .routes.workflow_routes import router as workflow_router
from .routes.tarea_routes import router as tarea_router
from .routes.justificacion_routes import router as justificacion_router
from .routes.auditoria_routes import router as auditoria_router
from .routes.configuracion_routes import router as configuracion_router
from .routes.dashboard_routes import router as dashboard_router
from .routes.notificaciones_routes import router as notificaciones_router
from .routes.documentos_routes import router as documentos_router
from .routes.sla_routes import router as sla_router
from .routes.responsabilidad_routes import router as responsabilidad_router
from .routes.cargos_routes import router as cargos_router
from .routes.auditoria_programada_routes import router as auditoria_programada_router
from .routes.automatizacion_compras_routes import router as automatizacion_compras_router
from .routes.captura_movil_routes import router as captura_movil_router
from .routes.existencias_routes import router as existencias_router

router_fase2_operativo = APIRouter()


# Health check del módulo
@router_fase2_operativo.get("/health", tags=["Fase2-Health"])
async def health_check():
    """
    Health check del módulo operativo.
    Verifica que el módulo está correctamente cargado.
    """
    return {
        "status": "ok",
        "module": "fase2_operativo",
        "version": "2A",
        "description": "Módulo Operativo de Automatización de Inventarios"
    }


# Incluir sub-routers
router_fase2_operativo.include_router(
    workflow_router,
    prefix="/workflows",
    tags=["Fase2-Workflows"]
)

router_fase2_operativo.include_router(
    tarea_router,
    prefix="/tareas",
    tags=["Fase2-Tareas"]
)

router_fase2_operativo.include_router(
    justificacion_router,
    prefix="/justificaciones",
    tags=["Fase2-Justificaciones"]
)

router_fase2_operativo.include_router(
    auditoria_router,
    prefix="/auditoria",
    tags=["Fase2-Auditoria"]
)

router_fase2_operativo.include_router(
    configuracion_router,
    prefix="/configuracion",
    tags=["Fase2-Configuracion"]
)

router_fase2_operativo.include_router(
    dashboard_router,
    prefix="/dashboard",
    tags=["Fase2-Dashboard"]
)

router_fase2_operativo.include_router(
    notificaciones_router,
    tags=["Fase2-Notificaciones"]
)

router_fase2_operativo.include_router(
    documentos_router,
    tags=["Fase2-Documentos"]
)

router_fase2_operativo.include_router(
    sla_router,
    tags=["Fase2-SLA"]
)

router_fase2_operativo.include_router(
    responsabilidad_router,
    prefix="/responsabilidad",
    tags=["Fase2-Responsabilidad"]
)

router_fase2_operativo.include_router(
    cargos_router,
    tags=["Fase2-Cargos"]
)

router_fase2_operativo.include_router(
    auditoria_programada_router,
    prefix="/auditorias-programadas",
    tags=["Fase2-Auditorias-Programadas"]
)

router_fase2_operativo.include_router(
    automatizacion_compras_router,
    tags=["Fase2-Automatizaciones-Operativas"]
)

from modules.compras.native_routes import router as compras_nativas_router

router_fase2_operativo.include_router(
    compras_nativas_router,
    tags=["Compras-Nativo-E2E"]
)

router_fase2_operativo.include_router(
    captura_movil_router,
    prefix="/captura-movil",
    tags=["Fase2-Captura-Movil"]
)

router_fase2_operativo.include_router(
    existencias_router,
    prefix="/existencias",
    tags=["Fase2-Existencias"]
)
