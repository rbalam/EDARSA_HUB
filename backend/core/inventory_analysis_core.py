from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
# -*- coding: utf-8 -*-
"""
EDARSA HUB - Core Service: Análisis de Inventarios
===================================================
CAB-003 - Fase 1A

Este Core Service permite reutilizar la lógica de análisis de inventarios
desde otros contextos (scheduler, batch processing) sin modificar el
endpoint HTTP original.

ESTRATEGIA DE FASE 1A (Wrapper Delgado):
- NO se modifica la lógica del endpoint original
- El Core Service delega al endpoint existente
- Garantiza CERO regresión

DEPENDENCIAS:
- server.py: Contiene la lógica original del endpoint
- db: Cliente MongoDB (inyectado)

Fecha: Abril 2026
"""

import logging
from typing import Dict, Any, Optional
from pydantic import BaseModel, Field
from fastapi import HTTPException


# =============================================================================
# MODELO PYDANTIC DE PARÁMETROS
# =============================================================================

class InventoryAnalysisParams(BaseModel):
    """
    Parámetros para generar análisis de inventario.
    
    POLÍTICA DE VALORES:
    - NO se introducen valores vacíos artificiales
    - Los campos opcionales son Optional[str] = None, NO = ''
    - El Core preserva exactamente lo que recibe del request original
    """
    
    # Identificación
    server_id: str
    unidad: Optional[str] = None
    unidad_id: Optional[str] = None
    sucursal: Optional[str] = None
    almacen: Optional[str] = None
    almacenes: list = Field(default_factory=list)
    
    # Fechas
    fecha_ini: Optional[str] = None
    fecha_fin: Optional[str] = None
    
    # Folios individuales
    folio_inicial: Optional[str] = None
    folio_final: Optional[str] = None
    
    # Folios múltiples
    folios_iniciales: list = Field(default_factory=list)
    folios_finales: list = Field(default_factory=list)
    
    # Info completa de inventarios
    inventarios_iniciales_info: list = Field(default_factory=list)
    inventarios_finales_info: list = Field(default_factory=list)
    
    # Filtros
    categorias: list = Field(default_factory=list)
    familias: list = Field(default_factory=list)
    subfamilias: list = Field(default_factory=list)
    
    # Opciones
    agrupar_insumos: bool = False
    
    model_config = {
        "extra": "ignore"
    }
    
    def to_report_params(self) -> Dict[str, Any]:
        """Convierte a formato Dict compatible con el endpoint."""
        payload = {
            'server_id': self.server_id,
            'sucursal': self.sucursal,
            'almacen': self.almacen,
            'almacenes': self.almacenes,
            'fecha_ini': self.fecha_ini,
            'fecha_fin': self.fecha_fin,
            'folio_inicial': self.folio_inicial,
            'folio_final': self.folio_final,
            'folios_iniciales': self.folios_iniciales,
            'folios_finales': self.folios_finales,
            'inventarios_iniciales_info': self.inventarios_iniciales_info,
            'inventarios_finales_info': self.inventarios_finales_info,
            'categorias': self.categorias,
            'familias': self.familias,
            'subfamilias': self.subfamilias,
            'agrupar_insumos': self.agrupar_insumos,
        }
        if self.unidad:
            payload['unidad'] = self.unidad
        if self.unidad_id:
            payload['unidad_id'] = self.unidad_id
        return payload


def _resolve_canonical_unidad_scope(params: InventoryAnalysisParams):
    """
    Resuelve la unidad de negocio canónica desde dbo.Unidades_Negocio.
    Fail-closed en servidores compartidos (MPRO) si la sucursal/unidad es ambigua.
    """
    from types import SimpleNamespace

    def _norm(val: Any) -> str:
        return str(val or '').strip().lower()

    unidades = []
    try:
        unidades = UnidadesService.get_all(solo_activas=True) or []
    except Exception as exc:
        logging.warning(f"[Core Service] No se pudo consultar UnidadesService: {exc}")
        unidades = []

    token = _norm(params.unidad or params.unidad_id)
    target_srv = _norm(params.server_id)
    target_suc = _norm(params.sucursal)

    def _to_scope(u: Dict[str, Any]):
        return SimpleNamespace(
            unidad_pk=str(u.get('id') or u.get('unidad_negocio_pk') or '').strip(),
            unidad_codigo=str(u.get('codigo') or '').strip(),
            server_id=str(u.get('server_id') or params.server_id or '').strip(),
            sucursal_origen_id=(str(u.get('sucursal_origen_id') or '').strip() or None),
            system_type=str(u.get('system_type') or '').strip(),
            nombre=str(u.get('nombre') or '').strip(),
        )

    if token:
        for u in unidades:
            if token in {
                _norm(u.get('id')),
                _norm(u.get('unidad_negocio_pk')),
                _norm(u.get('codigo')),
                _norm(u.get('nombre')),
            }:
                return _to_scope(u)

    by_server = [u for u in unidades if _norm(u.get('server_id')) == target_srv]
    if len(by_server) == 1:
        return _to_scope(by_server[0])

    if len(by_server) > 1:
        if target_suc:
            matches = [
                u for u in by_server
                if target_suc in {
                    _norm(u.get('sucursal_origen_id')),
                    _norm(u.get('codigo')),
                    _norm(u.get('nombre')),
                }
            ]
            if len(matches) == 1:
                return _to_scope(matches[0])
        raise HTTPException(
            status_code=400,
            detail={
                'code': 'MPRO_CANONICAL_UNIT_REQUIRED',
                'message': (
                    'Servidor compartido requiere unidad o sucursal canónica inequívoca '
                    'desde dbo.Unidades_Negocio.'
                ),
                'source': 'EDARSAHUB_SQL_CANONICAL',
            },
        )

    return None


# =============================================================================
# CORE SERVICE
# =============================================================================

class InventoryAnalysisCore:
    """
    Core Service para análisis de inventarios.
    
    CAB-003 Fase 1A (Wrapper Delgado):
    - Este servicio delega al endpoint existente en server.py
    - NO modifica ni duplica la lógica del endpoint
    - Permite reutilización desde scheduler/batch sin pasar por HTTP
    
    NOTA SOBRE db_client:
    - Es una dependencia PROVISIONAL y ACOTADA
    - Solo se usa para obtener el servidor y pasar al endpoint
    - En fases futuras, se podría inyectar de forma diferente
    """
    
    _FORBIDDEN_PRINCIPAL_ROLES = frozenset({
        "ADMIN", "ADMINISTRADOR", "SUPERADMIN", "SUPER_ADMIN", "ROOT"
    })

    def __init__(
        self,
        db_client: Any = None,
        service_principal: Optional[Dict[str, Any]] = None,
    ):
        """
        Inicializa el Core Service en modo SQL-only sin usuarios administrativos simulados.

        Args:
            db_client: Parámetro legacy ignorado (SQL-only)
            service_principal: Principal técnico de mínimo privilegio opcional
        """
        self._db = None
        self._service_principal = service_principal
    
    async def generar_analisis(
        self,
        params: InventoryAnalysisParams
    ) -> Dict[str, Any]:
        """
        Genera el análisis de inventario.
        
        Args:
            params: Parámetros del análisis (Pydantic model)
            
        Returns:
            Dict con estructura: {"data": [...], "count": int, "errores_captura": [...]}
            
        NOTA: La estructura de respuesta es IDÉNTICA al endpoint original.
        """
        logging.info(f"[Core Service] Iniciando análisis para server_id={params.server_id}")
        
        # Convertir parámetros a formato del endpoint
        report_params = params.to_report_params()
        
        # Importar la referencia al endpoint
        # NOTA: Import tardío para evitar circular imports
        try:
            import server as _server_mod

            unidad_scope = _resolve_canonical_unidad_scope(params)
            resolved_server_id = str(
                (unidad_scope.server_id if unidad_scope is not None else None)
                or params.server_id
                or ''
            ).strip()
            report_params['server_id'] = resolved_server_id
            if unidad_scope is not None:
                if unidad_scope.unidad_codigo:
                    report_params['unidad'] = unidad_scope.unidad_codigo
                if unidad_scope.sucursal_origen_id:
                    report_params['sucursal_id'] = unidad_scope.sucursal_origen_id

            internal_ref = getattr(_server_mod, '_inventory_analysis_internal_ref', None)
            if internal_ref is not None:
                result = await internal_ref(
                    report_params=report_params,
                    server_id=resolved_server_id,
                    unidad_scope=unidad_scope,
                    access_context=None,
                )
            else:
                principal = self._service_principal
                if not isinstance(principal, dict):
                    raise HTTPException(
                        status_code=503,
                        detail={
                            "code": "SCHEDULER_TECHNICAL_PRINCIPAL_REQUIRED",
                            "message": (
                                "Puente interno canónico no inicializado y no existe "
                                "principal técnico autorizado; prohibido usuario admin simulado."
                            ),
                        },
                    )
                role_norm = str(principal.get("role") or principal.get("role_code") or "").strip().upper()
                if (
                    str(principal.get("principal_type") or "").strip().upper() != "SERVICE_PRINCIPAL"
                    or role_norm in self._FORBIDDEN_PRINCIPAL_ROLES
                ):
                    raise HTTPException(
                        status_code=403,
                        detail={
                            "code": "SCHEDULER_PRINCIPAL_PRIVILEGE_FORBIDDEN",
                            "message": "El principal técnico del Scheduler debe tener mínimo privilegio (sin ADMIN/SUPERADMIN).",
                        },
                    )
                endpoint_ref = getattr(_server_mod, '_inventory_analysis_endpoint_ref', None)
                if endpoint_ref is None:
                    raise ImportError("Referencia al endpoint no inicializada")
                result = await endpoint_ref(
                    report_params=report_params,
                    current_user=principal,
                )

            logging.info(f"[Core Service] Análisis completado. Registros: {result.get('count', 0)}")
            return result
            
        except ImportError as e:
            logging.error(f"[Core Service] Error de import: {e}")
            raise HTTPException(
                status_code=500, 
                detail="Core Service no pudo acceder al endpoint de análisis"
            )
        except Exception as e:
            logging.error(f"[Core Service] Error en análisis: {e}")
            raise
    
    async def generar_analisis_dict(
        self,
        report_params: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Genera el análisis de inventario usando Dict directamente.
        
        Método alternativo que acepta Dict en lugar de Pydantic model.
        Útil para compatibilidad con código existente.
        
        Args:
            report_params: Parámetros en formato Dict
            
        Returns:
            Dict con estructura: {"data": [...], "count": int, ...}
        """
        # Validar y convertir a Pydantic
        params = InventoryAnalysisParams(**report_params)
        return await self.generar_analisis(params)


# =============================================================================
# FUNCIÓN DE CONVENIENCIA
# =============================================================================

async def ejecutar_analisis_inventario(
    server_id: str,
    report_params: Dict[str, Any],
    db_client: Any
) -> Dict[str, Any]:
    """
    Función de conveniencia para ejecutar análisis de inventario.
    
    Esta función simplifica el uso del Core Service para casos simples.
    
    Args:
        server_id: ID del servidor
        report_params: Parámetros del análisis
        db_client: Cliente MongoDB
        
    Returns:
        Resultado del análisis
    """
    params = {**report_params, 'server_id': server_id}
    core = InventoryAnalysisCore(db_client=db_client)
    return await core.generar_analisis_dict(params)
