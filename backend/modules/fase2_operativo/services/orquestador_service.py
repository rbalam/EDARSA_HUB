from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Servicio de Orquestación para Fase 2A Operativo.
CAB-003 | Fase 2A - Subfase 2A.9

MIGRADO A SQL SERVER (Mayo 2026)
================================
Este servicio ahora usa SQL Server (EDARSAHUB) en lugar de MongoDB.
Todas las operaciones de workflows, tareas y configuración van a SQL.

Funcionalidad:
- Detecta si hay diferencias en análisis de inventario
- Crea workflow automáticamente en SQL
- Crea detalle_diferencias por producto
- Crea tareas iniciales
- Asigna automáticamente por sucursal + almacén
"""

from typing import Dict, List, Optional, Any
from datetime import datetime, timezone, timedelta
import logging
import uuid

# Importar repositorio SQL
from ..sql_repository import (
    workflow_existe,
    crear_workflow,
    crear_tarea,
    crear_detalles_diferencias,
    registrar_inventario_sin_asignar,
    crear_alerta_sistema,
    obtener_config_asignacion,
    obtener_usuario_por_id,
    obtener_configuracion_sla
)

logger = logging.getLogger(__name__)


class OrquestadorService:
    """
    Servicio que orquesta la creación de workflows desde análisis de inventarios.
    
    MIGRACIÓN SQL SERVER (Mayo 2026):
    - Todas las operaciones de persistencia ahora usan SQL Server
    - El parámetro `db` se mantiene por compatibilidad pero NO se usa
    - Las operaciones de MongoDB fueron reemplazadas por sql_repository.py
    """
    
    def __init__(self, db=None):
        # db ya no se usa - mantenido por compatibilidad de firma
        self._db_legacy = db
        logger.info("[ORQUESTADOR] Inicializado con SQL Server")
    
    async def procesar_analisis(
        self,
        server_id: str,
        server_name: str,
        sucursal_id: str,
        sucursal_nombre: str,
        almacen_id: str,
        almacen_nombre: str,
        resultados_analisis: List[Dict],
        folios_iniciales: List[str],
        folios_finales: List[str],
        fecha_ini: str,
        fecha_fin: str,
        usuario_ejecutor_id: str,
        usuario_ejecutor_nombre: str,
        folio_inventario: str = None,
        unidad_negocio_pk: Optional[str] = None
    ) -> Dict:
        """
        Procesa los resultados del análisis de inventario y crea workflow si hay diferencias.
        
        MIGRADO A SQL SERVER - Ya no depende de MongoDB.
        """
        resumen = {
            "procesado": False,
            "workflow_creado": False,
            "workflow_id": None,
            "detalles_creados": 0,
            "tareas_creadas": 0,
            "productos_con_diferencia": 0,
            "valor_total_diferencias": 0.0,
            "usuario_asignado_id": None,
            "usuario_asignado_nombre": None,
            "mensaje": "",
            "error": None
        }
        
        try:
            # 1. Filtrar productos con diferencia != 0
            productos_con_diferencia = [
                p for p in resultados_analisis 
                if p.get('Diferencia_Cantidad', 0) != 0
            ]
            
            resumen["productos_con_diferencia"] = len(productos_con_diferencia)
            
            # Si no hay diferencias, no crear workflow
            if not productos_con_diferencia:
                resumen["procesado"] = True
                resumen["mensaje"] = "Sin diferencias detectadas, no se crea workflow"
                logger.info(f"Orquestador: Sin diferencias para {sucursal_nombre}/{almacen_nombre}")
                return resumen
            
            # 2. Calcular valor total de diferencias
            valor_total = sum(
                abs(float(p.get('Diferencia_Costo', 0) or 0))
                for p in productos_con_diferencia
            )
            resumen["valor_total_diferencias"] = round(valor_total, 2)
            
            # 3. Generar clave única para validación defensiva de duplicidad
            folio_final_key = ",".join(sorted([str(f) for f in folios_finales]))
            
            # 4. Verificar si ya existe workflow (SQL)
            workflow_existente = await workflow_existe(
                server_id, sucursal_id, almacen_id, folio_final_key
            )
            
            if workflow_existente:
                resumen["procesado"] = True
                resumen["mensaje"] = f"Ya existe workflow activo: {workflow_existente}"
                resumen["workflow_id"] = workflow_existente
                logger.info(f"Orquestador: Workflow existente {workflow_existente}, omitiendo creación")
                return resumen
            
            # 5. Obtener usuario responsable (SQL) respetando unidad_negocio_pk en servidores compartidos
            unidad_pk_resuelta, es_servidor_compartido = self._resolver_contexto_unidad_canonica(
                server_id=server_id,
                sucursal_id=sucursal_id,
                sucursal_nombre=sucursal_nombre,
                unidad_negocio_pk=unidad_negocio_pk,
            )
            usuario_responsable = await self._obtener_usuario_responsable_sql(
                server_id,
                almacen_id,
                unidad_negocio_id=unidad_pk_resuelta,
                strict_unidad=es_servidor_compartido,
            )
            
            # FASE ASIGNACIONES: Si no hay responsable configurado, NO crear workflow
            if usuario_responsable is None:
                resumen["procesado"] = True
                resumen["workflow_creado"] = False
                resumen["mensaje"] = "SIN_RESPONSABLE_CONFIGURADO"
                resumen["error"] = (
                    f"No existe configuración de asignación para server={server_id}, almacen={almacen_id}. "
                    f"Configure un responsable en Configuración → Asignaciones de Inventarios."
                )
                
                # Registrar en inventarios_sin_asignar (SQL)
                await registrar_inventario_sin_asignar(
                    server_id=server_id,
                    server_name=server_name,
                    sucursal_id=sucursal_id,
                    sucursal_nombre=sucursal_nombre,
                    almacen_id=almacen_id,
                    almacen_nombre=almacen_nombre,
                    folio_inventario=folio_inventario,
                    total_diferencias=len(productos_con_diferencia),
                    valor_diferencias=valor_total
                )
                
                # Crear alerta (SQL)
                await crear_alerta_sistema(
                    tipo="INVENTARIO_SIN_RESPONSABLE",
                    severidad="warning",
                    titulo="Inventario sin responsable configurado",
                    mensaje=(
                        f"Se detectó inventario en {server_name} / {sucursal_nombre} / {almacen_nombre} "
                        f"(Folio: {folio_inventario}) con diferencias por ${valor_total:,.2f}, "
                        f"pero no hay responsable configurado. El workflow NO se creó."
                    ),
                    modulo="inventarios",
                    datos={
                        "server_name": server_name,
                        "sucursal_nombre": sucursal_nombre,
                        "almacen_nombre": almacen_nombre,
                        "folio_inventario": folio_inventario,
                        "valor_diferencias": valor_total
                    },
                    accion_sugerida="Configurar responsable en Configuración → Asignaciones de Inventarios"
                )
                
                logger.warning(
                    f"Orquestador: No se creó workflow - sin responsable configurado "
                    f"para {server_name}/{sucursal_nombre}/{almacen_nombre}"
                )
                return resumen
            
            resumen["usuario_asignado_id"] = usuario_responsable["id"]
            resumen["usuario_asignado_nombre"] = usuario_responsable["nombre"]
            
            # 6. Crear Workflow (SQL)
            workflow_id = str(uuid.uuid4())
            
            # Determinar folio_inventario
            folio_inv = folio_inventario
            if not folio_inv and folios_finales:
                folio_inv = folios_finales[0] if len(folios_finales) == 1 else ",".join(folios_finales)
            
            success = await crear_workflow(
                workflow_id=workflow_id,
                server_id=server_id,
                server_name=server_name,
                sucursal_id=sucursal_id,
                sucursal_nombre=sucursal_nombre,
                almacen_id=almacen_id,
                almacen_nombre=almacen_nombre,
                folios_iniciales=folios_iniciales,
                folios_finales=folios_finales,
                folio_final_key=folio_final_key,
                fecha_ini=fecha_ini,
                fecha_fin=fecha_fin,
                total_productos=len(productos_con_diferencia),
                valor_total_diferencias=valor_total,
                usuario_creador_id=usuario_ejecutor_id,
                folio_inventario=folio_inv
            )
            
            if not success:
                # Otra transacción pudo confirmar la cabecera durante la asignación.
                existente = await workflow_existe(server_id, sucursal_id, almacen_id, folio_final_key)
                if existente:
                    resumen["procesado"] = True
                    resumen["workflow_id"] = existente
                    resumen["mensaje"] = f"Ya existe workflow activo: {existente}"
                else:
                    resumen["error"] = "Error creando workflow en SQL"
                return resumen
            
            resumen["workflow_id"] = workflow_id
            resumen["workflow_creado"] = True
            
            # 7. Crear Detalle de Diferencias (SQL)
            detalles_creados = await crear_detalles_diferencias(
                workflow_id, productos_con_diferencia
            )
            resumen["detalles_creados"] = detalles_creados
            
            # 8. Crear Tarea inicial (SQL)
            tarea_id = await self._crear_tarea_inicial_sql(
                workflow_id=workflow_id,
                sucursal_nombre=sucursal_nombre,
                almacen_nombre=almacen_nombre,
                usuario_responsable=usuario_responsable,
                total_productos=len(productos_con_diferencia),
                valor_total=valor_total
            )
            resumen["tareas_creadas"] = 1 if tarea_id else 0
            
            # 9. Notificaciones (opcional, no bloquea el flujo)
            try:
                await self._enviar_notificaciones(
                    workflow_id=workflow_id,
                    tarea_id=tarea_id,
                    sucursal_nombre=sucursal_nombre,
                    almacen_nombre=almacen_nombre,
                    usuario_responsable=usuario_responsable,
                    total_productos=len(productos_con_diferencia),
                    valor_total=valor_total
                )
            except Exception as notif_error:
                logger.error(f"Orquestador: Error en notificaciones (no crítico): {notif_error}")
            
            resumen["procesado"] = True
            resumen["mensaje"] = f"Workflow creado exitosamente con {detalles_creados} diferencias y {resumen['tareas_creadas']} tareas"
            
            logger.info(f"Orquestador: ✅ Workflow {workflow_id} creado para {sucursal_nombre}/{almacen_nombre}")
            logger.info(f"  - Productos con diferencia: {len(productos_con_diferencia)}")
            logger.info(f"  - Valor total: ${valor_total:,.2f}")
            logger.info(f"  - Asignado a: {usuario_responsable['nombre']}")
            
            return resumen
            
        except Exception as e:
            resumen["error"] = str(e)
            resumen["mensaje"] = f"Error en orquestación: {str(e)}"
            logger.error(f"Orquestador ERROR: {e}")
            import traceback
            logger.error(traceback.format_exc())
            return resumen
    
    def _resolver_contexto_unidad_canonica(
        self,
        server_id: str,
        sucursal_id: Optional[str],
        sucursal_nombre: Optional[str],
        unidad_negocio_pk: Optional[str] = None,
    ) -> tuple[Optional[str], bool]:
        """Resuelve unidad_negocio_pk canónica y detecta servidor compartido (fail-closed)."""
        def _norm(val: Any) -> str:
            return str(val or "").strip().lower()

        srv_key = _norm(server_id)
        explicit_pk = str(unidad_negocio_pk or "").strip()
        try:
            units = UnidadesService.get_all() or []
        except Exception as exc:
            logger.warning(f"Orquestador: no fue posible cargar UnidadesService ({exc})")
            return (explicit_pk or None), False

        server_units = [u for u in units if _norm(u.get("server_id")) == srv_key]
        is_shared = len(server_units) > 1

        if explicit_pk:
            if not server_units:
                return explicit_pk, False
            for unit in server_units:
                pk_val = str(unit.get("unidad_negocio_pk") or unit.get("id") or "").strip()
                if _norm(pk_val) == _norm(explicit_pk):
                    return pk_val, is_shared
            if is_shared:
                logger.warning(
                    f"Orquestador: unidad_negocio_pk={explicit_pk} no pertenece al servidor compartido {server_id} (fail-closed)"
                )
                return None, True
            return explicit_pk, False

        if len(server_units) == 1:
            pk_val = str(server_units[0].get("unidad_negocio_pk") or server_units[0].get("id") or "").strip()
            return (pk_val or None), False

        if not is_shared:
            return None, False

        candidates = {_norm(sucursal_id), _norm(sucursal_nombre)}
        candidates.discard("")
        if not candidates:
            return None, True

        matched_pks: List[str] = []
        for unit in server_units:
            labels = {
                _norm(unit.get(k))
                for k in (
                    "unidad_negocio_pk",
                    "id",
                    "codigo",
                    "nombre",
                    "unidad_negocio_codigo",
                    "unidad_negocio_nombre",
                    "sucursal_origen_id",
                )
            }
            labels.discard("")
            if candidates & labels:
                pk_val = str(unit.get("unidad_negocio_pk") or unit.get("id") or "").strip()
                if pk_val and pk_val not in matched_pks:
                    matched_pks.append(pk_val)

        if len(matched_pks) == 1:
            return matched_pks[0], True
        logger.warning(
            f"Orquestador: servidor compartido {server_id} sin coincidencia única de unidad "
            f"(sucursal_id={sucursal_id}, sucursal_nombre={sucursal_nombre}, matches={len(matched_pks)}); fail-closed"
        )
        return None, True

    async def _obtener_usuario_responsable_sql(
        self,
        server_id: str,
        almacen_id: str,
        unidad_negocio_id: Optional[str] = None,
        strict_unidad: bool = False,
    ) -> Optional[Dict]:
        """
        Obtiene el usuario responsable desde Config_Asignaciones en SQL.
        """
        try:
            if strict_unidad and not str(unidad_negocio_id or "").strip():
                logger.warning(
                    f"Orquestador: fail-closed en servidor compartido server={server_id} sin unidad_negocio_id"
                )
                return None
            # Buscar configuración de asignación
            config = await obtener_config_asignacion(
                server_id,
                almacen_id,
                unidad_negocio_id=unidad_negocio_id,
                strict_unidad=strict_unidad,
            )
            
            if not config:
                logger.warning(
                    f"Orquestador: Sin configuración de asignación para "
                    f"server={server_id}, almacen={almacen_id}"
                )
                return None
            
            usuario_id = config.get("usuario_responsable_id")
            
            # Obtener datos del usuario
            usuario = await obtener_usuario_por_id(usuario_id)
            
            if not usuario:
                logger.warning(
                    f"Orquestador: Usuario responsable {usuario_id} no encontrado"
                )
                return None
            
            logger.info(
                f"Orquestador: Responsable resuelto desde SQL: "
                f"{usuario.get('name', usuario.get('email'))} para server={server_id}, almacen={almacen_id}"
            )
            
            return {
                "id": usuario["id"],
                "nombre": usuario.get("name", usuario.get("email", "Usuario")),
                "email": usuario.get("email", ""),
                "config_id": config.get("id")
            }
            
        except Exception as e:
            logger.error(f"Error obteniendo usuario responsable: {e}")
            return None
    
    async def _crear_tarea_inicial_sql(
        self,
        workflow_id: str,
        sucursal_nombre: str,
        almacen_nombre: str,
        usuario_responsable: Dict,
        total_productos: int,
        valor_total: float
    ) -> Optional[str]:
        """Crea la tarea inicial de justificación en SQL."""
        try:
            # Obtener días límite de configuración
            config = await obtener_configuracion_sla()
            dias_limite = config.get("DIAS_LIMITE_TAREA_DEFAULT", 3)
            
            fecha_limite = (datetime.now(timezone.utc) + timedelta(days=dias_limite)).isoformat()
            
            tarea_id = str(uuid.uuid4())
            
            success = await crear_tarea(
                tarea_id=tarea_id,
                workflow_id=workflow_id,
                tipo_tarea="JUSTIFICAR",
                titulo=f"Justificar diferencias - {sucursal_nombre}/{almacen_nombre}",
                descripcion=f"Se detectaron {total_productos} productos con diferencias por un valor total de ${valor_total:,.2f}. Favor de revisar y justificar cada diferencia.",
                prioridad="ALTA" if valor_total > 5000 else "MEDIA",
                usuario_asignado_id=usuario_responsable["id"],
                usuario_asignado_nombre=usuario_responsable["nombre"],
                fecha_limite=fecha_limite
            )
            
            if success:
                logger.info(f"Tarea creada: {tarea_id} asignada a {usuario_responsable['nombre']}")
                return tarea_id
            return None
            
        except Exception as e:
            logger.error(f"Error creando tarea inicial: {e}")
            return None
    
    async def _enviar_notificaciones(
        self,
        workflow_id: str,
        tarea_id: str,
        sucursal_nombre: str,
        almacen_nombre: str,
        usuario_responsable: Dict,
        total_productos: int,
        valor_total: float
    ):
        """Envía notificaciones (opcional, no bloquea el flujo principal)."""
        try:
            from .notification_service import get_notification_service
            
            # El notification_service puede seguir usando db legacy por ahora
            notification_service = get_notification_service(self._db_legacy)
            
            destinatario_email = usuario_responsable.get("email")
            
            if destinatario_email:
                await notification_service.notificar_workflow_creado(
                    workflow_id=workflow_id,
                    sucursal_nombre=sucursal_nombre,
                    almacen_nombre=almacen_nombre,
                    total_productos=total_productos,
                    valor_total=valor_total,
                    destinatario_email=destinatario_email,
                    destinatario_nombre=usuario_responsable["nombre"]
                )
                
                if tarea_id:
                    await notification_service.notificar_tarea_asignada(
                        tarea_id=tarea_id,
                        workflow_id=workflow_id,
                        tipo_tarea="JUSTIFICAR",
                        titulo=f"Justificar diferencias - {sucursal_nombre}/{almacen_nombre}",
                        descripcion=f"Se detectaron {total_productos} productos con diferencias.",
                        fecha_limite=(datetime.now(timezone.utc) + timedelta(days=3)).isoformat(),
                        destinatario_email=destinatario_email,
                        destinatario_nombre=usuario_responsable["nombre"]
                    )
                
                logger.info(f"Orquestador: Notificaciones enviadas para workflow {workflow_id}")
        except Exception as e:
            logger.warning(f"Error enviando notificaciones: {e}")


# Función helper para instanciar el servicio
def get_orquestador_service(db=None):
    """Factory function para obtener instancia del orquestador."""
    return OrquestadorService(db)
