from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Servicio de Datos para Documentos - Fuente Única de Verdad
CAB-003 | EDARSA HUB - Fase 2B.2

Este servicio centraliza la obtención de datos para la generación
de documentos (Excel, PDF). Evita duplicación de lógica.
"""
from typing import Optional, Dict, List, Any
from datetime import datetime, timezone
import logging

from ..repositories.workflow_repository import WorkflowRepository
from ..repositories.detalle_diferencias_repository import DetalleDiferenciasRepository
from ..repositories.justificacion_repository import JustificacionRepository
from ..repositories.auditoria_repository import AuditoriaRepository
from ..repositories.tarea_repository import TareaRepository

logger = logging.getLogger(__name__)


class DocumentDataServiceError(Exception):
    """Excepción base para errores del servicio de datos."""
    pass


class WorkflowNoEncontradoError(DocumentDataServiceError):
    """El workflow solicitado no existe."""
    pass


class DocumentDataService:
    """
    Servicio que centraliza la obtención de todos los datos 
    necesarios para generar documentos de un workflow.
    
    Es la ÚNICA fuente de datos para Excel y PDF.
    
    ARQUITECTURA SQL-ONLY (M4 Frente A):
    - Todo acceso opera exclusivamente sobre EDARSAHUB SQL Server.
    """

    def __init__(self, db=None):
        """
        Inicializa el servicio con repositorios SQL-only.

        Args:
            db: Parámetro legacy ignorado (SQL-only).
        """
        self.db = None
        self.workflow_repo = WorkflowRepository(None)
        self.detalle_repo = DetalleDiferenciasRepository(None)
        self.justificacion_repo = JustificacionRepository(None)
        self.auditoria_repo = AuditoriaRepository(None)
        self.tarea_repo = TareaRepository(None)
    
    async def _obtener_workflow_por_uuid(self, workflow_id: str) -> Optional[Dict]:
        """
        Obtiene un workflow buscando por el campo 'id' (UUID).
        FASE B-P2: SQL-only, sin fallback a MongoDB.
        """
        # FASE B-P2: Usar repositorio SQL
        try:
            from ..repositories.sql_base_repository import SQLBaseRepository
            repo = SQLBaseRepository("workflow_inventarios")
            workflow = repo.find_one({"id": workflow_id})
            return workflow
        except Exception as e:
            logger.error(f"Error buscando workflow en SQL: {e}")
            return None
    
    async def obtener_datos_completos_workflow(
        self, 
        workflow_id: str
    ) -> Dict[str, Any]:
        """
        Obtiene TODOS los datos necesarios para generar documentos
        de un workflow específico.
        
        Args:
            workflow_id: ID del workflow
            
        Returns:
            Dict con todas las secciones de datos:
            - resumen: Información general del workflow
            - diferencias: Lista de diferencias de inventario
            - justificaciones: Lista de justificaciones registradas
            - auditoria: Lista de decisiones de auditoría
            - tareas: Lista de tareas del workflow
            - historial: Historial de estados
            - metadata: Información de generación
            
        Raises:
            WorkflowNoEncontradoError: Si el workflow no existe
        """
        # Obtener workflow base buscando por campo 'id' (UUID)
        workflow = await self._obtener_workflow_por_uuid(workflow_id)
        if not workflow:
            raise WorkflowNoEncontradoError(
                f"Workflow no encontrado: {workflow_id}"
            )
        
        # Obtener datos relacionados
        diferencias = await self.detalle_repo.get_by_workflow(workflow_id)
        justificaciones = await self.justificacion_repo.get_by_workflow(workflow_id)
        decisiones_auditoria = await self.auditoria_repo.get_by_workflow(workflow_id)
        tareas = await self.tarea_repo.get_by_workflow(workflow_id)
        
        diferencias_enriquecidas = self._enriquecer_diferencias(
            diferencias,
            justificaciones
        )

        resumen = self._construir_resumen(
            workflow,
            diferencias_enriquecidas,
            justificaciones,
            decisiones_auditoria,
            tareas
        )
        
        # Construir respuesta completa
        return {
            "resumen": resumen,
            "diferencias": diferencias_enriquecidas,
            "justificaciones": justificaciones,
            "auditoria": decisiones_auditoria,
            "tareas": tareas,
            "metadata": {
                "fecha_generacion": datetime.now(timezone.utc).isoformat(),
                "version": "2B.2",
                "workflow_id": workflow_id
            }
        }
    
    def _construir_resumen(
        self, 
        workflow: Dict,
        diferencias: List[Dict],
        justificaciones: List[Dict],
        auditoria: List[Dict],
        tareas: List[Dict]
    ) -> Dict[str, Any]:
        """
        Construye la sección de resumen ejecutivo.
        
        Args:
            workflow: Datos del workflow
            diferencias: Lista de diferencias
            justificaciones: Lista de justificaciones
            auditoria: Lista de decisiones
            tareas: Lista de tareas
            
        Returns:
            Dict con resumen ejecutivo
        """
        # Calcular métricas de diferencias (normalizando id/detalle_id/_id sin alterar la diferencia física original)
        def _norm_id(obj: Dict) -> str:
            return str(obj.get("id") or obj.get("detalle_id") or obj.get("_id") or "").strip()

        just_por_dif: Dict[str, List[Dict]] = {}
        for j in justificaciones:
            jid = str(j.get("diferencia_id") or j.get("detalle_id") or "").strip()
            if jid:
                just_por_dif.setdefault(jid, []).append(j)

        total_diferencias = len(diferencias)
        diferencias_justificadas = sum(
            1 for d in diferencias
            if d.get("justificacion_completa") is True
            or ("justificacion_completa" not in d and _norm_id(d) and _norm_id(d) in just_por_dif)
        )
        diferencias_parciales = sum(
            1 for d in diferencias
            if d.get("tiene_justificacion") and not d.get("justificacion_completa")
        )

        valor_total = sum(
            float(d.get("diferencia_costo", d.get("diferencia_valor", 0)) or 0)
            for d in diferencias
        )
        faltantes = [d for d in diferencias if (d.get("diferencia_cantidad", 0) or 0) < 0]
        sobrantes = [d for d in diferencias if (d.get("diferencia_cantidad", 0) or 0) > 0]
        ultima_auditoria = auditoria[0] if auditoria else None

        tareas_completadas = sum(
            1 for t in tareas if str(t.get("estado_tarea") or t.get("estado") or "").upper() == "COMPLETADA"
        )
        tareas_pendientes = sum(
            1 for t in tareas if str(t.get("estado_tarea") or t.get("estado") or "").upper() in ["PENDIENTE", "EN_PROGRESO"]
        )

        return {
            "workflow_id": workflow.get("id") or workflow.get("_id"),
            "procesado_id": workflow.get("procesado_id"),
            "estado_workflow": workflow.get("estado_workflow") or workflow.get("estado"),
            "sucursal_id": workflow.get("sucursal_id"),
            "ciclo_actual": workflow.get("ciclo_actual", 1),
            "fecha_creacion": workflow.get("fecha_creacion"),
            "fecha_ultima_actualizacion": workflow.get("fecha_ultima_actualizacion") or workflow.get("fecha_actualizacion"),
            "metricas": {
                "total_diferencias": total_diferencias,
                "diferencias_justificadas": diferencias_justificadas,
                "diferencias_parciales": diferencias_parciales,
                "diferencias_pendientes": total_diferencias - diferencias_justificadas,
                "valor_total_diferencia": valor_total,
                "productos_faltantes": len(faltantes),
                "productos_sobrantes": len(sobrantes),
                "total_tareas": len(tareas),
                "tareas_completadas": tareas_completadas,
                "tareas_pendientes": tareas_pendientes
            },
            "auditoria": {
                "tiene_decision": ultima_auditoria is not None,
                "ultima_decision": ultima_auditoria.get("decision") if ultima_auditoria else None,
                "fecha_ultima_decision": ultima_auditoria.get("fecha_decision") if ultima_auditoria else None,
                "auditor": ultima_auditoria.get("usuario_auditor_id") if ultima_auditoria else None
            }
        }
    
    def _enriquecer_diferencias(
        self, 
        diferencias: List[Dict],
        justificaciones: List[Dict]
    ) -> List[Dict]:
        """
        Enriquece las diferencias con información de justificación.
        
        Args:
            diferencias: Lista de diferencias
            justificaciones: Lista de justificaciones
            
        Returns:
            Lista de diferencias enriquecidas
        """
        # Crear índice de justificaciones por diferencia_id normalizado
        justificaciones_por_diferencia: Dict[str, List[Dict]] = {}
        for j in justificaciones:
            dif_id = str(j.get("diferencia_id") or j.get("detalle_id") or "").strip()
            if dif_id:
                justificaciones_por_diferencia.setdefault(dif_id, []).append(j)

        # Enriquecer cada diferencia preservando la diferencia física original inmutable
        resultado = []
        for dif in diferencias:
            dif_id = str(dif.get("id") or dif.get("detalle_id") or dif.get("_id") or "").strip()
            dif_enriquecida = {**dif}

            just_list = justificaciones_por_diferencia.get(dif_id, [])
            dif_enriquecida["justificaciones"] = just_list
            dif_enriquecida["tiene_justificacion"] = len(just_list) > 0
            dif_enriquecida["cantidad_justificaciones"] = len(just_list)

            dif_orig_qty = float(dif.get("diferencia_cantidad") or 0)
            dif_orig_val = float(dif.get("diferencia_costo", dif.get("diferencia_valor", 0)) or 0)
            qty_justificada = sum(float(j.get("cantidad_justificada") or 0) for j in just_list)
            val_justificado = sum(float(j.get("valor_justificado") or 0) for j in just_list)
            if just_list and qty_justificada == 0 and dif_orig_qty != 0:
                qty_justificada = dif_orig_qty
                val_justificado = dif_orig_val

            dif_enriquecida["cantidad_justificada_total"] = round(qty_justificada, 4)
            dif_enriquecida["valor_justificado_total"] = round(val_justificado, 2)
            dif_enriquecida["cantidad_pendiente_justificar"] = round(dif_orig_qty - qty_justificada, 4)
            dif_enriquecida["valor_pendiente_justificar"] = round(dif_orig_val - val_justificado, 2)
            dif_enriquecida["justificacion_completa"] = (
                abs(dif_orig_qty) > 0 and abs(qty_justificada) + 1e-6 >= abs(dif_orig_qty)
            ) or (abs(dif_orig_qty) == 0 and len(just_list) > 0)

            if just_list:
                ultima = max(just_list, key=lambda x: str(x.get("fecha_justificacion") or ""))
                dif_enriquecida["tipo_justificacion"] = ultima.get("tipo_justificacion")
                dif_enriquecida["motivo_justificacion"] = (
                    ultima.get("motivo")
                    or ultima.get("texto_justificacion")
                    or ultima.get("descripcion")
                )
            else:
                dif_enriquecida["tipo_justificacion"] = None
                dif_enriquecida["motivo_justificacion"] = None

            resultado.append(dif_enriquecida)
        
        return resultado
    
    async def obtener_resumen_rapido(self, workflow_id: str) -> Dict[str, Any]:
        """
        Obtiene un resumen rápido sin todos los detalles.
        Útil para vistas de lista o dashboards.
        
        Args:
            workflow_id: ID del workflow
            
        Returns:
            Dict con resumen básico
        """
        workflow = await self._obtener_workflow_por_uuid(workflow_id)
        if not workflow:
            raise WorkflowNoEncontradoError(
                f"Workflow no encontrado: {workflow_id}"
            )
        
        total_diferencias = await self.detalle_repo.contar_por_workflow(workflow_id)
        valor_total = await self.detalle_repo.calcular_total_diferencia(workflow_id)
        total_justificaciones = await self.justificacion_repo.contar_por_workflow(workflow_id)
        
        return {
            "workflow_id": workflow_id,
            "estado": workflow.get("estado_workflow"),
            "total_diferencias": total_diferencias,
            "valor_total": valor_total,
            "total_justificaciones": total_justificaciones
        }


# Singleton del servicio
_document_data_service = None


def get_document_data_service(db) -> DocumentDataService:
    """
    Obtiene instancia del servicio de datos de documentos.
    
    Args:
        db: Conexión a la base de datos
        
    Returns:
        Instancia de DocumentDataService
    """
    global _document_data_service
    if _document_data_service is None:
        _document_data_service = DocumentDataService(db)
    return _document_data_service
