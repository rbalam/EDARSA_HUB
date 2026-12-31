from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Repositorio para workflow_inventarios
FASE B-P1-A | EDARSA HUB - Migración SQL Explícita

ARQUITECTURA:
- Todo acceso productivo a EDARSAHUB SQL Server
- CERO MongoDB productivo
- CERO conexiones LIVE

Gestiona el acceso a datos de workflows de inventario.
"""
from typing import Optional, List, Dict
from datetime import datetime, timezone
import logging

from .base_repository import BaseRepository, SQLBaseRepository

logger = logging.getLogger(__name__)

# Constante para ordenamiento descendente (reemplaza pymongo.DESCENDING)
DESCENDING = -1


class WorkflowRepository(BaseRepository):
    """
    Repository para la tabla Workflow_Inventarios.
    
    FASE B-P1-A: Migrado a SQL explícito.
    Hereda de BaseRepository que internamente usa SQLBaseRepository.
    """
    
    # Mapeo de estados para validación
    ESTADOS_VALIDOS = [
        "PENDIENTE_ASIGNACION",
        "EN_REVISION", 
        "PENDIENTE_JUSTIFICACION",
        "EN_AUDITORIA",
        "ESCALADO",
        "CERRADO",
        "CANCELADO"
    ]
    
    def __init__(self, db):
        """
        Inicializa el repository.
        
        Args:
            db: IGNORADO - Solo para compatibilidad. Todo va a SQL.
        """
        super().__init__(db, "workflow_inventarios")
        logger.info(f"[WORKFLOW_REPO] Inicializado usando SQL: {self.table_name}")
    
    async def get_uuids_by_servers(
        self,
        server_ids: Optional[List[str]] = None,
        sucursal_ids: Optional[List[str]] = None,
    ) -> List[str]:
        """
        Retorna los _id (uuid) de los workflows del scope dado (server_ids y,
        opcionalmente, sucursal_ids para desambiguar unidades que comparten
        server_id, ej. MPRO ORIGEN vs 130QRO).
        Se usa para filtrar Tareas_Inventario por unidad (esa tabla NO tiene
        server_id; el vínculo es workflow_id == workflow._id).
        """
        if server_ids is not None and len(server_ids) == 0:
            return []
        filters = {}
        if server_ids:
            filters["server_id"] = {"$in": server_ids}
        if sucursal_ids:
            filters["sucursal_id"] = {"$in": sucursal_ids}
        cursor = self._sql_repo.find(filters, limit=None)
        uuids = []
        for doc in cursor:
            wid = doc.get("_id") or doc.get("id")
            if wid is not None:
                uuids.append(str(wid))
        return uuids
    
    async def get_by_procesado_id(self, procesado_id: str) -> Optional[Dict]:
        """
        Obtiene un workflow por su procesado_id (FK a Fase 1).
        
        MIGRADO A SQL: Usa find_one con filtro ProcesadoID.
        
        Args:
            procesado_id: ID del folio procesado
            
        Returns:
            Workflow o None si no existe
        """
        doc = self._sql_repo.find_one({"procesado_id": procesado_id})
        return doc
    
    async def get_by_estado(
        self, 
        estado: str, 
        skip: int = 0, 
        limit: int = 100,
        server_ids: Optional[List[str]] = None,
        sucursal_ids: Optional[List[str]] = None
    ) -> List[Dict]:
        """
        Obtiene workflows por estado.
        
        MIGRADO A SQL: Usa SELECT con WHERE EstadoWorkflow y ORDER BY.
        
        Args:
            estado: Estado del workflow
            skip: Paginación
            limit: Límite
            server_ids: Lista opcional de server_ids para filtro RBAC
            sucursal_ids: Lista opcional de etiquetas de sucursal (desambiguar MPRO)
            
        Returns:
            Lista de workflows
        """
        if server_ids is not None and len(server_ids) == 0:
            return []
        filters = {"estado_workflow": estado}
        if server_ids:
            filters["server_id"] = {"$in": server_ids}
        if sucursal_ids:
            filters["sucursal_id"] = {"$in": sucursal_ids}
        
        # Usar SQLCursor encadenable
        cursor = self._sql_repo.find(filters)
        cursor = cursor.sort("fecha_creacion", DESCENDING)
        cursor = cursor.skip(skip)
        cursor = cursor.limit(limit)
        
        return list(cursor)
    
    async def get_pendientes_asignacion(
        self, 
        limit: int = 100,
        server_ids: Optional[List[str]] = None
    ) -> List[Dict]:
        """Obtiene workflows pendientes de asignación."""
        return await self.get_by_estado(
            "PENDIENTE_ASIGNACION", 
            limit=limit,
            server_ids=server_ids
        )
    
    async def get_en_revision(
        self, 
        limit: int = 100,
        server_ids: Optional[List[str]] = None
    ) -> List[Dict]:
        """Obtiene workflows en revisión."""
        return await self.get_by_estado(
            "EN_REVISION", 
            limit=limit,
            server_ids=server_ids
        )
    
    async def get_pendientes_justificacion(
        self, 
        limit: int = 100,
        server_ids: Optional[List[str]] = None
    ) -> List[Dict]:
        """Obtiene workflows pendientes de justificación."""
        return await self.get_by_estado(
            "PENDIENTE_JUSTIFICACION", 
            limit=limit,
            server_ids=server_ids
        )
    
    async def get_en_auditoria(
        self, 
        limit: int = 100,
        server_ids: Optional[List[str]] = None
    ) -> List[Dict]:
        """Obtiene workflows en auditoría."""
        return await self.get_by_estado(
            "EN_AUDITORIA", 
            limit=limit,
            server_ids=server_ids
        )
    
    async def get_escalados(
        self, 
        limit: int = 100, 
        server_ids: Optional[List[str]] = None,
        sucursal_ids: Optional[List[str]] = None
    ) -> List[Dict]:
        """
        Obtiene workflows escalados.
        
        MIGRADO A SQL: Soporta filtrado por server_ids (RBAC) y sucursal_ids (MPRO).
        """
        return await self.get_by_estado(
            "ESCALADO",
            limit=limit,
            server_ids=server_ids,
            sucursal_ids=sucursal_ids
        )
    
    async def actualizar_estado(
        self, 
        workflow_id: str, 
        nuevo_estado: str
    ) -> Optional[Dict]:
        """
        Actualiza el estado de un workflow.
        
        MIGRADO A SQL: Usa UPDATE con validación de estado.
        
        Args:
            workflow_id: ID del workflow (WorkflowID en SQL)
            nuevo_estado: Nuevo estado
            
        Returns:
            Workflow actualizado o None si no existe
        """
        if nuevo_estado not in self.ESTADOS_VALIDOS:
            logger.warning(f"[WORKFLOW_REPO] Estado inválido: {nuevo_estado}")
        
        return await self.update(workflow_id, {
            "estado_workflow": nuevo_estado,
            "fecha_ultima_actualizacion": datetime.now(timezone.utc)
        })
    
    async def incrementar_ciclo(self, workflow_id: str) -> Optional[Dict]:
        """Incrementar en SQL y recuperar la fila dentro de la misma transaccion."""
        if not isinstance(workflow_id, str) or not workflow_id.strip():
            raise ValueError("WORKFLOW_ID_REQUIRED")

        repo = self._sql_repo
        id_field = repo._get_id_field_name()
        cycle_field = repo._map_field("ciclo_actual")
        updated_field = repo._map_field("fecha_ultima_actualizacion")
        sql = (
            f"UPDATE {repo.table_name} "
            f"SET {cycle_field} = COALESCE({cycle_field}, 0) + 1, "
            f"{updated_field} = %s WHERE {id_field} = %s"
        )
        conn = repo._get_connection()
        cursor = None
        try:
            cursor = conn.cursor(as_dict=True)
            cursor.execute(sql, (repo._get_timestamp(), workflow_id))
            affected = cursor.rowcount
            if affected == 0:
                conn.commit()
                return None
            if affected != 1:
                raise RuntimeError("WORKFLOW_CYCLE_UNEXPECTED_ROWCOUNT")
            cursor.execute(
                f"SELECT * FROM {repo.table_name} WHERE {id_field} = %s",
                (workflow_id,),
            )
            row = cursor.fetchone()
            if row is None:
                raise RuntimeError("WORKFLOW_CYCLE_UPDATED_ROW_MISSING")
            result = repo._row_to_dict(row)
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise
        finally:
            try:
                if cursor is not None:
                    cursor.close()
            finally:
                conn.close()

    async def contar_por_estado(
        self, 
        server_ids: Optional[List[str]] = None,
        sucursal_ids: Optional[List[str]] = None
    ) -> Dict[str, int]:
        """
        Cuenta workflows agrupados por estado.
        
        MIGRADO A SQL: Usa GROUP BY explícito en lugar de aggregate de MongoDB.
        Soporta filtrado por server_ids (RBAC) y sucursal_ids (desambiguar MPRO).
        
        Args:
            server_ids: Lista opcional de server_ids permitidos para filtrar
            sucursal_ids: Lista opcional de etiquetas de sucursal
        
        Returns:
            Diccionario con conteos por estado {estado: count}
        """
        # Construir pipeline de agregación
        pipeline = []
        
        if server_ids is not None and len(server_ids) == 0:
            return {}
        # Match por server_ids/sucursal_ids si se especifica
        match = {}
        if server_ids:
            match["server_id"] = {"$in": server_ids}
        if sucursal_ids:
            match["sucursal_id"] = {"$in": sucursal_ids}
        if match:
            pipeline.append({"$match": match})
        
        # Group by estado
        pipeline.append({
            "$group": {
                "_id": "$estado_workflow",
                "count": {"$sum": 1}
            }
        })
        
        # Ejecutar agregación
        result = self._sql_repo.aggregate(pipeline)
        
        # Convertir a diccionario
        return {
            item.get("_id") or item.get("estado_workflow", "DESCONOCIDO"): 
            item.get("count", 0) 
            for item in result 
            if item.get("_id") or item.get("estado_workflow")
        }
    
    async def buscar_workflows(
        self,
        server_ids: Optional[List[str]] = None,
        estado: Optional[str] = None,
        sucursal_id: Optional[str] = None,
        fecha_desde: Optional[datetime] = None,
        fecha_hasta: Optional[datetime] = None,
        skip: int = 0,
        limit: int = 50
    ) -> Dict:
        """
        Búsqueda avanzada de workflows con múltiples filtros.
        
        MÉTODO SQL NATIVO agregado en FASE B-P1-A.
        
        Args:
            server_ids: Lista de server_ids para RBAC
            estado: Filtro por estado
            sucursal_id: Filtro por sucursal
            fecha_desde: Fecha inicio
            fecha_hasta: Fecha fin
            skip: Paginación
            limit: Límite
            
        Returns:
            {items: [...], total: int}
        """
        filters = {}
        
        if server_ids:
            filters["server_id"] = {"$in": server_ids}
        if estado:
            filters["estado_workflow"] = estado
        if sucursal_id:
            filters["sucursal_id"] = sucursal_id
        if fecha_desde:
            filters["fecha_creacion"] = {"$gte": fecha_desde}
        if fecha_hasta:
            if "fecha_creacion" in filters:
                filters["fecha_creacion"]["$lte"] = fecha_hasta
            else:
                filters["fecha_creacion"] = {"$lte": fecha_hasta}
        
        # Contar total
        total = await self.count(filters)
        
        # Obtener items
        cursor = self._sql_repo.find(filters)
        cursor = cursor.sort("fecha_creacion", DESCENDING)
        cursor = cursor.skip(skip)
        cursor = cursor.limit(limit)
        
        items = list(cursor)
        
        return {"items": items, "total": total}
    
    async def get_workflow_completo(self, workflow_id: str) -> Optional[Dict]:
        """
        Obtiene un workflow con todos sus datos.
        
        MÉTODO SQL NATIVO agregado en FASE B-P1-A.
        
        Args:
            workflow_id: ID del workflow
            
        Returns:
            Workflow completo o None
        """
        return await self.get_by_id(workflow_id)
    
    # =========================================================================
    # MÉTODOS DEPRECADOS (Compatibilidad)
    # =========================================================================
    
    def _to_object_id(self, id_str: str):
        """
        DEPRECADO: No se usa ObjectId en SQL.
        Mantenido para compatibilidad, retorna el ID directamente.
        """
        logger.debug(f"[WORKFLOW_REPO] _to_object_id deprecado, retornando ID: {id_str}")
        return id_str
    
    def _serialize_id(self, doc: Optional[Dict]) -> Optional[Dict]:
        """
        DEPRECADO: No se necesita serialización de _id en SQL.
        Mantenido para compatibilidad.
        """
        return doc
    
    def _serialize_list(self, docs: List[Dict]) -> List[Dict]:
        """
        DEPRECADO: No se necesita serialización en SQL.
        Mantenido para compatibilidad.
        """
        return docs
