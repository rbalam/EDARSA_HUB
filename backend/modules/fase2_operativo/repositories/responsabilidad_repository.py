from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Repositorio para responsabilidad_economica
FASE B-P1-C | EDARSA HUB - Migración SQL Explícita

ARQUITECTURA:
- Todo acceso productivo a EDARSAHUB SQL Server
- CERO MongoDB productivo
- CERO conexiones LIVE

Gestiona el acceso a datos de cálculos de impacto económico.
Tabla SQL: Operativo_ResponsabilidadEconomica
"""
from typing import Optional, List, Dict
from datetime import datetime, timezone
import logging

from .base_repository import BaseRepository, SQLBaseRepository

logger = logging.getLogger(__name__)

# Constante para ordenamiento descendente
DESCENDING = -1


class ResponsabilidadRepository(BaseRepository):
    """
    Repository para la tabla Operativo_ResponsabilidadEconomica.
    
    FASE B-P1-C: Migrado a SQL explícito.
    Hereda de BaseRepository que internamente usa SQLBaseRepository.
    """
    
    # Estados válidos de responsabilidad
    ESTADOS_VALIDOS = [
        "PENDIENTE",
        "EN_REVISION",
        "APROBADO",
        "RECHAZADO",
        "CERRADO"
    ]
    
    def __init__(self, db):
        """
        Inicializa el repository.
        Args:
            db: IGNORADO - Solo para compatibilidad. Todo va a SQL.
        """
        super().__init__(db, "responsabilidad_economica")
        logger.info(f"[RESPONSABILIDAD_REPO] Inicializado usando SQL: {self.table_name}")

    def _metadata_fields(self):
        """Campos analiticos permitidos dentro de MetadatosJSON."""
        return frozenset({
            "tarea_id", "procesado_id", "total_diferencias",
            "faltantes_unidades", "faltantes_valor_mxn", "faltantes_cantidad_items",
            "sobrantes_unidades", "sobrantes_valor_mxn", "sobrantes_cantidad_items",
            "tolerancia_aplicada_unidades", "tolerancia_aplicada_porcentaje",
            "diferencias_dentro_tolerancia", "diferencias_fuera_tolerancia",
            "valor_excluido_por_tolerancia_mxn", "monto_propuesto_mxn",
            "calculado_por",
        })

    def _hydrate_metadata(self, document: Optional[Dict]) -> Optional[Dict]:
        """Expone metadatos analiticos conocidos; las columnas fisicas prevalecen."""
        if not isinstance(document, dict):
            return document
        hydrated = dict(document)
        metadata = hydrated.get("metadatos")
        if isinstance(metadata, dict):
            for key, value in metadata.items():
                if key in self._metadata_fields() and key not in hydrated:
                    hydrated[key] = value
        return hydrated

    def _prepare_sql_payload(self, data: Dict, existing: Optional[Dict] = None) -> Dict:
        """Separa columnas fisicas de detalle analitico almacenado en MetadatosJSON."""
        if not isinstance(data, dict):
            raise ValueError("RESPONSABILIDAD_PAYLOAD_INVALID")
        physical_fields = {
            "id", "_id", "workflow_id", "server_id", "sucursal_id", "sucursal_nombre",
            "responsable_id", "responsable_nombre", "monto_total", "monto_justificado",
            "monto_no_justificado", "estado", "excede_minimo", "umbral_minimo",
            "fecha_calculo", "fecha_creacion", "fecha_actualizacion",
            "fecha_ultima_actualizacion", "fecha_aprobacion", "aprobado_por_id",
            "comentarios",
        }
        metadata_fields = self._metadata_fields()
        allowed_fields = physical_fields | metadata_fields | {"metadatos", "cargo_minimo_configurado_mxn"}
        unknown = set(data) - allowed_fields
        if unknown:
            raise ValueError("RESPONSABILIDAD_FIELDS_UNMAPPED:" + ",".join(sorted(unknown)))
        if "cargo_minimo_configurado_mxn" in data and "umbral_minimo" in data:
            if data["cargo_minimo_configurado_mxn"] != data["umbral_minimo"]:
                raise ValueError("RESPONSABILIDAD_MINIMUM_AMOUNT_CONFLICT")

        payload = {key: value for key, value in data.items() if key in physical_fields}
        if "cargo_minimo_configurado_mxn" in data:
            payload["umbral_minimo"] = data["cargo_minimo_configurado_mxn"]

        existing_metadata = (existing or {}).get("metadatos")
        supplied_metadata = data.get("metadatos")
        if existing_metadata is not None and not isinstance(existing_metadata, dict):
            raise ValueError("RESPONSABILIDAD_METADATA_INVALID")
        if supplied_metadata is not None and not isinstance(supplied_metadata, dict):
            raise ValueError("RESPONSABILIDAD_METADATA_INVALID")
        if supplied_metadata and set(supplied_metadata) - metadata_fields:
            raise ValueError("RESPONSABILIDAD_METADATA_FIELDS_UNMAPPED")
        metadata = dict(existing_metadata or {})
        metadata.update(supplied_metadata or {})
        for key in metadata_fields:
            if key in data:
                metadata[key] = data[key]
        if metadata:
            payload["metadatos"] = metadata
        return payload

    async def get_by_workflow(self, workflow_id: str) -> Optional[Dict]:
        doc = self._sql_repo.find_one({"workflow_id": workflow_id})
        return self._hydrate_metadata(doc)

    async def get_by_id(self, responsabilidad_id: str) -> Optional[Dict]:
        doc = await self._sql_repo.get_by_id(responsabilidad_id)
        return self._hydrate_metadata(doc)

    def find_one(self, filters: Dict, projection: Optional[Dict] = None) -> Optional[Dict]:
        doc = self._sql_repo.find_one(filters, projection)
        return self._hydrate_metadata(doc)

    async def existe_calculo(self, workflow_id: str) -> bool:
        count = self._sql_repo.count_documents({"workflow_id": workflow_id})
        return count > 0

    async def crear_calculo(self, data: Dict) -> Dict:
        now = datetime.now(timezone.utc)
        payload = dict(data)
        payload["fecha_creacion"] = now
        payload["fecha_calculo"] = payload.get("fecha_calculo") or now
        payload["fecha_ultima_actualizacion"] = now
        payload = self._prepare_sql_payload(payload)
        return self._hydrate_metadata(await self.create(payload))

    async def actualizar_calculo(self, workflow_id: str, data: Dict) -> Optional[Dict]:
        existente = await self.get_by_workflow(workflow_id)
        if not existente:
            logger.warning(f"[RESPONSABILIDAD_REPO] No existe cálculo para workflow: {workflow_id}")
            return None
        payload = self._prepare_sql_payload(data, existing=existente)
        payload["fecha_ultima_actualizacion"] = datetime.now(timezone.utc)
        result = self._sql_repo.find_one_and_update(
            {"workflow_id": workflow_id},
            {"$set": payload},
            return_document=True,
        )
        return self._hydrate_metadata(result)

    async def listar_por_sucursal(
        self, 
        sucursal_id: str, 
        skip: int = 0, 
        limit: int = 50
    ) -> List[Dict]:
        """
        Lista cálculos de responsabilidad por sucursal.
        
        MIGRADO A SQL: Usa SQLCursor con filtro SucursalID.
        
        Args:
            sucursal_id: ID de la sucursal
            skip: Registros a saltar
            limit: Límite de registros
            
        Returns:
            Lista de cálculos
        """
        cursor = self._sql_repo.find({"sucursal_id": sucursal_id})
        cursor = cursor.sort("fecha_calculo", DESCENDING)
        cursor = cursor.skip(skip)
        cursor = cursor.limit(limit)
        
        return [self._hydrate_metadata(item) for item in list(cursor)]
    
    async def listar_por_estado(
        self, 
        estado: str, 
        skip: int = 0, 
        limit: int = 50
    ) -> List[Dict]:
        """
        Lista cálculos por estado.
        
        MIGRADO A SQL: Usa SQLCursor con filtro Estado.
        
        Args:
            estado: Estado a filtrar
            skip: Registros a saltar
            limit: Límite de registros
            
        Returns:
            Lista de cálculos
        """
        if estado not in self.ESTADOS_VALIDOS:
            logger.warning(f"[RESPONSABILIDAD_REPO] Estado no válido: {estado}")
        
        cursor = self._sql_repo.find({"estado": estado})
        cursor = cursor.sort("fecha_calculo", DESCENDING)
        cursor = cursor.skip(skip)
        cursor = cursor.limit(limit)
        
        return [self._hydrate_metadata(item) for item in list(cursor)]
    
    async def listar_con_filtros(
        self,
        sucursal_id: Optional[str] = None,
        estado: Optional[str] = None,
        excede_minimo: Optional[bool] = None,
        fecha_desde: Optional[datetime] = None,
        fecha_hasta: Optional[datetime] = None,
        server_ids: Optional[List[str]] = None,
        skip: int = 0,
        limit: int = 50
    ) -> Dict:
        """
        Lista cálculos con filtros combinados.
        
        MIGRADO A SQL: Usa SQLCursor con múltiples filtros.
        
        Args:
            sucursal_id: Filtrar por sucursal
            estado: Filtrar por estado
            excede_minimo: Filtrar por si excede mínimo
            fecha_desde: Fecha inicial
            fecha_hasta: Fecha final
            server_ids: Lista de server_ids para RBAC
            skip: Registros a saltar
            limit: Límite de registros
            
        Returns:
            Dict con items y total
        """
        filtro = {}
        
        if sucursal_id:
            filtro["sucursal_id"] = sucursal_id
        
        if estado:
            filtro["estado"] = estado
        
        if excede_minimo is not None:
            filtro["excede_minimo"] = excede_minimo
        
        if server_ids is not None:
            if len(server_ids) == 0:
                return {"items": [], "total": 0}
            filtro["server_id"] = {"$in": list(server_ids)}
        
        if fecha_desde:
            if "fecha_calculo" not in filtro:
                filtro["fecha_calculo"] = {}
            filtro["fecha_calculo"]["$gte"] = fecha_desde
        
        if fecha_hasta:
            if "fecha_calculo" not in filtro:
                filtro["fecha_calculo"] = {}
            filtro["fecha_calculo"]["$lte"] = fecha_hasta
        
        # Contar total
        total = await self.count(filtro)
        
        # Obtener items
        cursor = self._sql_repo.find(filtro)
        cursor = cursor.sort("fecha_calculo", DESCENDING)
        cursor = cursor.skip(skip)
        cursor = cursor.limit(limit)
        
        items = [self._hydrate_metadata(item) for item in list(cursor)]
        
        return {"items": items, "total": total}
    
    async def listar_todos_para_metricas(
        self,
        server_ids: Optional[List[str]] = None,
    ) -> List[Dict]:
        """Lista registros hidratados de responsabilidad respetando fail-closed cuando server_ids=[]."""
        filtro: Dict = {}
        if server_ids is not None:
            if len(server_ids) == 0:
                return []
            filtro["server_id"] = {"$in": list(server_ids)}
        cursor = self._sql_repo.find(filtro)
        cursor = cursor.sort("fecha_calculo", DESCENDING)
        return [self._hydrate_metadata(item) for item in list(cursor)]

    @staticmethod
    def _agregar_metricas_desde_items(items: List[Dict]) -> Dict:
        total_calculos = len(items)
        total_monto_propuesto = 0.0
        total_faltantes_valor = 0.0
        total_sobrantes_valor = 0.0
        total_monto_total = 0.0
        total_monto_justificado = 0.0
        total_monto_no_justificado = 0.0
        calculos_exceden_minimo = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_prop = item.get("monto_propuesto_mxn")
            if raw_prop is None:
                raw_prop = item.get("monto_no_justificado") if item.get("monto_no_justificado") is not None else item.get("monto_total")
            prop = float(raw_prop or 0.0)
            falt = float(item.get("faltantes_valor_mxn") if item.get("faltantes_valor_mxn") is not None else prop or 0.0)
            sobr = float(item.get("sobrantes_valor_mxn") or 0.0)
            total_monto_propuesto += prop
            total_faltantes_valor += falt
            total_sobrantes_valor += sobr
            total_monto_total += float(item.get("monto_total") if item.get("monto_total") is not None else prop)
            total_monto_justificado += float(item.get("monto_justificado") or 0.0)
            total_monto_no_justificado += float(item.get("monto_no_justificado") if item.get("monto_no_justificado") is not None else prop)
            if bool(item.get("excede_minimo")):
                calculos_exceden_minimo += 1
        return {
            "total_calculos": total_calculos,
            "total_monto_propuesto": round(total_monto_propuesto, 2),
            "total_faltantes_valor": round(total_faltantes_valor, 2),
            "total_sobrantes_valor": round(total_sobrantes_valor, 2),
            "total_monto_total": round(total_monto_total, 2),
            "total_monto_justificado": round(total_monto_justificado, 2),
            "total_monto_no_justificado": round(total_monto_no_justificado, 2),
            "calculos_exceden_minimo": calculos_exceden_minimo,
        }

    async def obtener_metricas_globales(
        self,
        server_ids: Optional[List[str]] = None,
    ) -> Dict:
        """
        Obtiene métricas globales de responsabilidad económica hidratando MetadatosJSON.
        Falla cerrado (ceros) cuando server_ids == [].
        """
        try:
            items = await self.listar_todos_para_metricas(server_ids=server_ids)
            return self._agregar_metricas_desde_items(items)
        except Exception as e:
            logger.error(f"[RESPONSABILIDAD_REPO] Error en obtener_metricas_globales: {e}")
        return self._agregar_metricas_desde_items([])
    
    async def eliminar_por_workflow(self, workflow_id: str) -> bool:
        """
        Elimina el cálculo de un workflow (para rollback).
        
        MIGRADO A SQL: Usa delete_one de SQLBaseRepository.
        
        Args:
            workflow_id: ID del workflow
            
        Returns:
            True si se eliminó, False si no existía
        """
        result = self._sql_repo.delete_one({"workflow_id": workflow_id})
        deleted = result.get("deleted_count", 0) > 0
        
        if deleted:
            logger.info(f"[RESPONSABILIDAD_REPO] Eliminado cálculo de workflow: {workflow_id}")
        
        return deleted
    
    async def aprobar(
        self, 
        workflow_id: str, 
        aprobado_por_id: str
    ) -> Optional[Dict]:
        """
        Aprueba un cálculo de responsabilidad.
        
        MÉTODO SQL NATIVO agregado en FASE B-P1-C.
        
        Args:
            workflow_id: ID del workflow
            aprobado_por_id: ID del usuario que aprueba
            
        Returns:
            Registro actualizado o None
        """
        data = {
            "estado": "APROBADO",
            "aprobado_por_id": aprobado_por_id,
            "fecha_aprobacion": datetime.now(timezone.utc)
        }
        
        return await self.actualizar_calculo(workflow_id, data)
    
    async def rechazar(
        self, 
        workflow_id: str, 
        rechazado_por_id: str,
        motivo: str
    ) -> Optional[Dict]:
        """
        Rechaza un cálculo de responsabilidad.
        
        MÉTODO SQL NATIVO agregado en FASE B-P1-C.
        
        Args:
            workflow_id: ID del workflow
            rechazado_por_id: ID del usuario que rechaza
            motivo: Motivo del rechazo
            
        Returns:
            Registro actualizado o None
        """
        data = {
            "estado": "RECHAZADO",
            "comentarios": motivo
        }
        
        return await self.actualizar_calculo(workflow_id, data)
    
    async def get_pendientes_revision(
        self, 
        server_ids: Optional[List[str]] = None,
        limit: int = 100
    ) -> List[Dict]:
        """
        Obtiene cálculos pendientes de revisión.
        
        MÉTODO SQL NATIVO agregado en FASE B-P1-C.
        
        Args:
            server_ids: Lista opcional de server_ids para RBAC
            limit: Límite de resultados
            
        Returns:
            Lista de cálculos pendientes
        """
        filters = {"estado": {"$in": ["PENDIENTE", "EN_REVISION"]}}
        
        if server_ids:
            filters["server_id"] = {"$in": server_ids}
        
        cursor = self._sql_repo.find(filters)
        cursor = cursor.sort("fecha_calculo", DESCENDING)
        cursor = cursor.limit(limit)
        
        return [self._hydrate_metadata(item) for item in list(cursor)]
    
    async def get_by_responsable(
        self, 
        responsable_id: str,
        skip: int = 0,
        limit: int = 50
    ) -> Dict:
        """
        Obtiene cálculos asignados a un responsable.
        
        MÉTODO SQL NATIVO agregado en FASE B-P1-C.
        
        Args:
            responsable_id: ID del responsable
            skip: Paginación
            limit: Límite
            
        Returns:
            Dict con items y total
        """
        filters = {"responsable_id": responsable_id}
        
        total = await self.count(filters)
        
        cursor = self._sql_repo.find(filters)
        cursor = cursor.sort("fecha_calculo", DESCENDING)
        cursor = cursor.skip(skip)
        cursor = cursor.limit(limit)
        
        items = [self._hydrate_metadata(item) for item in list(cursor)]
        
        return {"items": items, "total": total}
    
    # =========================================================================
    # MÉTODOS DEPRECADOS (Compatibilidad)
    # =========================================================================
    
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
