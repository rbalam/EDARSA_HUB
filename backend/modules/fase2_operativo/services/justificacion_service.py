from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Servicio de Justificaciones de Inventario
CAB-003 | EDARSA HUB - Fase 2A

Encapsula la lógica de negocio para gestión de justificaciones
con modelo híbrido (SIMPLE/COMPLETA según umbral).
"""
from typing import Optional, List, Dict, Any
from datetime import datetime, timezone
from ..repositories.justificacion_repository import JustificacionRepository
from ..repositories.configuracion_repository import ConfiguracionRepository
from ..repositories.detalle_diferencias_repository import DetalleDiferenciasRepository
from ..schemas.enums import TipoJustificacion


class JustificacionServiceError(Exception):
    """Excepción base para errores del servicio de justificaciones."""
    pass


class JustificacionInvalidaError(JustificacionServiceError):
    """La justificación no cumple con los requisitos."""
    pass


class EvidenciaRequeridaError(JustificacionServiceError):
    """Se requiere evidencia documental para justificación COMPLETA."""
    pass


class JustificacionYaExisteError(JustificacionServiceError):
    """Ya existe una justificación para esta diferencia."""
    pass


class JustificacionService:
    """
    Servicio para gestión de justificaciones de inventario.
    
    Implementa el modelo híbrido de justificación:
    - SIMPLE: Solo texto (diferencia <= umbral)
    - COMPLETA: Texto + evidencia obligatoria (diferencia > umbral)
    """
    
    MIN_LONGITUD_TEXTO = 20  # Mínimo de caracteres para el texto
    
    def __init__(self, db):
        """
        Inicializa el servicio con conexión a BD.
        
        Args:
            db: Instancia de la base de datos MongoDB
        """
        self.justificacion_repo = JustificacionRepository(db)
        self.config_repo = ConfiguracionRepository(db)
        self.detalle_repo = DetalleDiferenciasRepository(db)
    
    async def determinar_tipo_justificacion(self, diferencia_valor: float) -> TipoJustificacion:
        """
        Determina el tipo de justificación requerida según el umbral.
        
        Args:
            diferencia_valor: Valor de la diferencia en MXN
            
        Returns:
            TipoJustificacion.SIMPLE o TipoJustificacion.COMPLETA
        """
        umbral = await self.config_repo.get_umbral_justificacion()
        
        if abs(diferencia_valor) <= umbral:
            return TipoJustificacion.SIMPLE
        else:
            return TipoJustificacion.COMPLETA
    
    async def registrar_justificacion(
        self,
        workflow_id: str,
        diferencia_id: str,
        texto_justificacion: str,
        usuario_justificador_id: str,
        evidencia_documental: Optional[Dict[str, Any]] = None,
        forzar_tipo: Optional[TipoJustificacion] = None,
        cantidad_justificada: Optional[float] = None,
    ) -> Dict:
        """
        Registra una justificación parcial o total para una diferencia sin alterar
        la diferencia física original ni perder trazabilidad.
        """
        if len(texto_justificacion.strip()) < self.MIN_LONGITUD_TEXTO:
            raise JustificacionInvalidaError(
                f"El texto debe tener al menos {self.MIN_LONGITUD_TEXTO} caracteres"
            )

        umbral = await self.config_repo.get_umbral_justificacion()
        diferencias = await self.detalle_repo.get_by_workflow(workflow_id)
        diferencia = next(
            (
                d for d in diferencias
                if str(d.get("_id") or d.get("id") or d.get("detalle_id") or "") == str(diferencia_id)
            ),
            None,
        )

        if diferencia is None:
            raise JustificacionInvalidaError(
                f"La diferencia indicada no existe en el workflow: {diferencia_id}"
            )

        # Calcular acumulado previo activo (ignorando RECHAZADA/DEVUELTA/ANULADA tras devolución)
        existe = await self.justificacion_repo.existe_justificacion(workflow_id, diferencia_id)
        previas = []
        if existe and hasattr(self.justificacion_repo, "get_by_workflow"):
            all_wf_just = await self.justificacion_repo.get_by_workflow(workflow_id)
            previas = [
                j for j in (all_wf_just or [])
                if str(j.get("diferencia_id") or j.get("detalle_id") or "") == str(diferencia_id)
                and str(j.get("estado") or "PENDIENTE").upper() not in ("RECHAZADA", "DEVUELTA", "ANULADA")
            ]
            if not previas:
                existe = False

        dif_orig_qty = float((diferencia or {}).get("diferencia_cantidad") or 0.0)
        dif_orig_val = float(
            (diferencia or {}).get("diferencia_valor", (diferencia or {}).get("diferencia_costo", 0.0)) or 0.0
        )

        if existe and not previas:
            raise JustificacionYaExisteError(
                f"Ya existe una justificación para diferencia: {diferencia_id}"
            )

        acumulado_qty = sum(float(j.get("cantidad_justificada") or 0.0) for j in previas)
        if previas and acumulado_qty == 0.0 and dif_orig_qty != 0.0:
            acumulado_qty = dif_orig_qty

        if previas and (abs(dif_orig_qty) == 0.0 or abs(acumulado_qty) + 1e-6 >= abs(dif_orig_qty)):
            raise JustificacionYaExisteError(
                f"Ya existe una justificación completa para diferencia: {diferencia_id}"
            )

        saldo_qty = dif_orig_qty - acumulado_qty
        if cantidad_justificada is not None:
            req_qty = float(cantidad_justificada)
            if abs(req_qty) <= 1e-9:
                raise JustificacionInvalidaError("La cantidad a justificar debe ser distinta de cero")
            if dif_orig_qty != 0.0:
                if (dif_orig_qty < 0 and req_qty > 0) or (dif_orig_qty > 0 and req_qty < 0):
                    req_qty = -req_qty
                if abs(req_qty) > abs(saldo_qty) + 1e-6:
                    raise JustificacionInvalidaError(
                        f"La cantidad solicitada ({req_qty}) excede el saldo pendiente por justificar ({saldo_qty})"
                    )
            qty_a_registrar = round(req_qty, 4)
        else:
            qty_a_registrar = round(saldo_qty, 4) if dif_orig_qty != 0.0 else (diferencia or {}).get("diferencia_cantidad")

        costo_unit = (diferencia or {}).get("costo_unitario", (diferencia or {}).get("precio_unitario"))
        if costo_unit is not None and qty_a_registrar is not None:
            val_a_registrar = round(float(qty_a_registrar) * float(costo_unit), 2)
        elif dif_orig_qty != 0.0 and qty_a_registrar is not None:
            val_a_registrar = round(dif_orig_val * (float(qty_a_registrar) / dif_orig_qty), 2)
        else:
            val_a_registrar = dif_orig_val

        nuevo_saldo_qty = round(dif_orig_qty - (acumulado_qty + float(qty_a_registrar or 0.0)), 4) if dif_orig_qty != 0.0 else 0.0
        es_parcial = bool(dif_orig_qty != 0.0 and abs(nuevo_saldo_qty) > 1e-6)

        if forzar_tipo:
            tipo = forzar_tipo
        elif diferencia:
            tipo = await self.determinar_tipo_justificacion(float(dif_orig_val or 0))
        else:
            tipo = TipoJustificacion.SIMPLE if not evidencia_documental else TipoJustificacion.COMPLETA

        if tipo == TipoJustificacion.COMPLETA and not evidencia_documental:
            raise EvidenciaRequeridaError(
                "Se requiere evidencia documental para justificación COMPLETA"
            )

        evidencia_url = None
        if isinstance(evidencia_documental, dict):
            evidencia_url = (
                evidencia_documental.get("url")
                or evidencia_documental.get("ruta")
                or evidencia_documental.get("archivo")
            )
        elif isinstance(evidencia_documental, str):
            evidencia_url = evidencia_documental.strip() or None

        justificacion_data = {
            "workflow_id": workflow_id,
            "diferencia_id": diferencia_id,
            "codigo_producto": (diferencia or {}).get("codigo_producto") or (diferencia or {}).get("producto_id"),
            "tipo_justificacion": tipo.value,
            "texto_justificacion": texto_justificacion.strip(),
            "cantidad_justificada": qty_a_registrar,
            "valor_justificado": val_a_registrar,
            "evidencia_documental": evidencia_url if evidencia_url is not None else evidencia_documental,
            "umbral_aplicado": umbral,
            "usuario_justificador_id": usuario_justificador_id,
            "estado": "PENDIENTE",
            "fecha_justificacion": datetime.now(timezone.utc),
        }

        created = await self.justificacion_repo.create(justificacion_data)
        if isinstance(created, dict):
            created.setdefault("umbral_aplicado", umbral)
            created["es_parcial"] = es_parcial
            created["cantidad_pendiente"] = nuevo_saldo_qty
            created["diferencia_original_cantidad"] = dif_orig_qty
            created["diferencia_original_valor"] = dif_orig_val
        return created
    
    async def obtener_justificacion(self, justificacion_id: str) -> Optional[Dict]:
        """
        Obtiene una justificación por su ID.
        
        Args:
            justificacion_id: ID de la justificación
            
        Returns:
            Justificación o None
        """
        return await self.justificacion_repo.get_by_id(justificacion_id)
    
    async def obtener_justificaciones_workflow(self, workflow_id: str) -> List[Dict]:
        """
        Obtiene todas las justificaciones de un workflow.
        
        Args:
            workflow_id: ID del workflow
            
        Returns:
            Lista de justificaciones
        """
        return await self.justificacion_repo.get_by_workflow(workflow_id)
    
    async def obtener_justificaciones_diferencia(self, diferencia_id: str) -> List[Dict]:
        """
        Obtiene justificaciones de una diferencia específica.
        
        Args:
            diferencia_id: ID de la diferencia
            
        Returns:
            Lista de justificaciones
        """
        return await self.justificacion_repo.get_by_diferencia(diferencia_id)
    
    async def validar_si_existe_justificacion(
        self, 
        workflow_id: str, 
        diferencia_id: str
    ) -> bool:
        """
        Verifica si existe una justificación para una diferencia.
        
        Args:
            workflow_id: ID del workflow
            diferencia_id: ID de la diferencia
            
        Returns:
            True si existe, False si no
        """
        return await self.justificacion_repo.existe_justificacion(workflow_id, diferencia_id)
    
    async def verificar_workflow_completamente_justificado(
        self, 
        workflow_id: str
    ) -> Dict[str, Any]:
        """
        Verifica si todas las diferencias de un workflow tienen justificación.
        
        Args:
            workflow_id: ID del workflow
            
        Returns:
            Dict con estado de completitud y detalles
        """
        # Obtener diferencias del workflow
        diferencias = await self.detalle_repo.get_by_workflow(workflow_id)
        justificaciones = await self.justificacion_repo.get_by_workflow(workflow_id)
        
        just_por_dif: Dict[str, List[Dict]] = {}
        for j in justificaciones:
            jid = str(j.get("diferencia_id") or j.get("detalle_id") or "").strip()
            if jid:
                just_por_dif.setdefault(jid, []).append(j)

        diferencias_justificadas = set()
        pendientes = []
        for d in diferencias:
            did = str(d.get("_id") or d.get("id") or d.get("detalle_id") or "").strip()
            j_list = just_por_dif.get(did, [])
            if not j_list:
                pendientes.append(d)
                continue
            orig_qty = abs(float(d.get("diferencia_cantidad") or 0.0))
            if orig_qty <= 1e-9:
                diferencias_justificadas.add(did)
                continue
            just_qty = sum(abs(float(j.get("cantidad_justificada") or 0.0)) for j in j_list)
            if just_qty <= 1e-9 or just_qty + 1e-6 >= orig_qty:
                diferencias_justificadas.add(did)
            else:
                pendientes.append(d)
        
        return {
            "completamente_justificado": len(pendientes) == 0,
            "total_diferencias": len(diferencias),
            "justificadas": len(diferencias_justificadas),
            "pendientes": len(pendientes),
            "diferencias_pendientes": pendientes
        }
    
    async def listar_por_tipo(
        self, 
        tipo: TipoJustificacion, 
        limit: int = 100
    ) -> List[Dict]:
        """
        Lista justificaciones por tipo.
        
        Args:
            tipo: Tipo de justificación (SIMPLE o COMPLETA)
            limit: Límite de resultados
            
        Returns:
            Lista de justificaciones
        """
        return await self.justificacion_repo.get_por_tipo(tipo.value, limit)
    
    async def listar_por_usuario(
        self, 
        usuario_id: str, 
        limit: int = 100
    ) -> List[Dict]:
        """
        Lista justificaciones creadas por un usuario.
        
        Args:
            usuario_id: ID del usuario
            limit: Límite de resultados
            
        Returns:
            Lista de justificaciones
        """
        return await self.justificacion_repo.get_by_usuario(usuario_id, limit)
    
    async def obtener_umbral_actual(self) -> float:
        """
        Obtiene el umbral actual de justificación.
        
        Returns:
            Umbral en MXN
        """
        return await self.config_repo.get_umbral_justificacion()
