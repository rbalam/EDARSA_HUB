from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Rutas de Notificaciones - API para gestión de notificaciones.
CAB-003 | Fase 2B.1
PROTEGIDO CON RBAC (Fase 3.1)
"""

from fastapi import APIRouter, Depends, HTTPException, Query
from typing import Optional, List, Dict, Any
from datetime import datetime, timezone, timedelta
import logging

from ..services.notification_service import get_notification_service
from ..services.email_service import get_email_service

# RBAC - Fase 3.1
from core.rbac.middleware import require_explicit_permission
from ..access import require_workflow_object_scope, filter_records_by_workflow_scope
from ..services.workflow_service import WorkflowService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/notificaciones", tags=["Notificaciones"])


@router.get("/status")
async def get_notification_status(
    current_user: Dict[str, Any] = Depends(require_explicit_permission("NOTIFICACIONES_VER"))
):
    """
    Obtiene el estado del servicio de notificaciones.
    """
    email_service = get_email_service()
    
    return {
        "email": {
            "configured": email_service.is_configured(),
            "enabled": email_service.enabled,
            "from_email": email_service.from_email
        },
        "status": "ok"
    }


@router.get("/log")
async def get_notification_log(
    tipo_evento: Optional[str] = None,
    workflow_id: Optional[str] = None,
    estado: Optional[str] = None,
    limit: int = Query(default=50, le=200),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("NOTIFICACIONES_VER"))
):
    """
    Obtiene el log de notificaciones enviadas.
    SQL-First: fuente canónica EDARSAHUB.Operativo_Notificaciones_Log (sin MongoDB).
    """
    import asyncio
    from core.sql_first.db import get_sql_connection

    where = ["1=1"]
    params: list = []
    if tipo_evento:
        where.append("TipoEvento = %s"); params.append(tipo_evento)
    if workflow_id:
        from ..db_utils import get_database
        _wf_not = await WorkflowService(get_database()).obtener_workflow_completo(workflow_id)
        await require_workflow_object_scope(current_user, "NOTIFICACIONES_VER", _wf_not)
        where.append("WorkflowID = %s"); params.append(workflow_id)
    if estado:
        where.append("Estado = %s"); params.append(estado)
    where_sql = " AND ".join(where)

    def _run():
        conn = get_sql_connection()
        cur = conn.cursor(as_dict=True)
        cur.execute(f"SELECT COUNT(*) AS total FROM Operativo_Notificaciones_Log WHERE {where_sql}", tuple(params))
        total = cur.fetchone()["total"]
        cur.execute(f"""
            SELECT NotificacionID AS id, TipoEvento AS tipo_evento, WorkflowID AS workflow_id,
                   TareaID AS tarea_id, Destinatario AS destinatario, DestinatarioEmail AS destinatario_email,
                   Titulo AS titulo, Mensaje AS mensaje, Estado AS estado, Canal AS canal,
                   FechaEnvio AS fecha_envio, ErrorMensaje AS error
            FROM Operativo_Notificaciones_Log
            WHERE {where_sql}
            ORDER BY FechaEnvio DESC
            OFFSET 0 ROWS FETCH NEXT %s ROWS ONLY
        """, tuple(params) + (limit,))
        rows = list(cur.fetchall())
        cur.close(); conn.close()
        return total, rows

    try:
        total, items = await asyncio.get_event_loop().run_in_executor(None, _run)
    except Exception as e:
        logger.error(f"[NOTIF_LOG] Error SQL: {e}")
        total, items = 0, []

    if not workflow_id and items:
        from ..db_utils import get_database
        wf_svc = WorkflowService(get_database())
        wf_map = {}
        for row in items:
            wid = str(row.get("workflow_id") or "").strip()
            if wid and wid not in wf_map:
                wf_map[wid] = await wf_svc.obtener_workflow_completo(wid)
        scoped_items = filter_records_by_workflow_scope(
            current_user, "NOTIFICACIONES_VER", items, workflows_by_id=wf_map
        )
        return {"items": scoped_items, "total": len(scoped_items)}

    return {"items": items, "total": total}


@router.post("/verificar-vencidas")
async def verificar_tareas_vencidas(
    current_user: Dict[str, Any] = Depends(require_explicit_permission("SEGURIDAD_CONFIGURAR"))
):
    """
    Verifica tareas vencidas y envía notificaciones.
    
    Este endpoint puede ser invocado manualmente o por un cron externo cada hora.
    NOTA: La detección de tareas vencidas se realiza ahora vía el módulo SLA
    (SQL-First). El almacén MongoDB fue deprecado; si no hay backend de datos
    disponible, retorna un resultado vacío en lugar de fallar.
    """
    from ..db_utils import get_database
    db = get_database()
    notification_service = get_notification_service(db)
    
    ahora = datetime.now(timezone.utc)
    
    # Buscar tareas vencidas que no estén completadas ni canceladas
    # y que no hayan sido notificadas recientemente (últimas 6 horas)
    hace_6_horas = (ahora - timedelta(hours=6)).isoformat()
    
    # SQL-FIRST P2B: actualizar y consultar tareas vencidas desde dbo.Tareas_Inventario
    tareas_notificadas_ids = []
    tareas_vencidas = []
    try:
        from modules.compras.sync_service import get_edarsahub_connection
        conn = get_edarsahub_connection()
        cur = conn.cursor(as_dict=True)

        cur.execute("""
            UPDATE dbo.Tareas_Inventario
            SET Vencida=1, FechaActualizacionSLA=GETUTCDATE()
            WHERE FechaLimite < GETUTCDATE()
              AND ISNULL(EstadoTarea,'PENDIENTE') NOT IN ('COMPLETADA','CANCELADA')
              AND ISNULL(Vencida,0)=0
        """)

        cur.execute("""
            SELECT TareaID
            FROM dbo.Operativo_Notificaciones_Log
            WHERE TipoEvento='TAREA_VENCIDA'
              AND FechaEnvio >= DATEADD(hour,-6,GETUTCDATE())
              AND TareaID IS NOT NULL
        """)
        tareas_notificadas_ids = [r.get("TareaID") for r in (cur.fetchall() or []) if r.get("TareaID")]

        params = []
        exclusion = ""
        if tareas_notificadas_ids:
            placeholders = ",".join(["%s"] * len(tareas_notificadas_ids))
            exclusion = f" AND TareaID NOT IN ({placeholders})"
            params.extend(tareas_notificadas_ids)

        cur.execute(f"""
            SELECT TOP 50
                TareaID AS id,
                TareaID AS tarea_id,
                WorkflowID AS workflow_id,
                TipoTarea AS tipo_tarea,
                Titulo AS titulo,
                Descripcion AS descripcion,
                EstadoTarea AS estado_tarea,
                Prioridad AS prioridad,
                UsuarioAsignadoID AS usuario_asignado_id,
                UsuarioAsignadoNombre AS usuario_asignado_nombre,
                FechaCreacion AS fecha_creacion,
                FechaLimite AS fecha_limite,
                Vencida AS vencida,
                EstadoSLA AS estado_sla,
                NotasJSON AS notas_json
            FROM dbo.Tareas_Inventario
            WHERE ISNULL(Vencida,0)=1
              AND ISNULL(EstadoTarea,'PENDIENTE') NOT IN ('COMPLETADA','CANCELADA')
              {exclusion}
            ORDER BY FechaLimite ASC
        """, tuple(params))

        tareas_vencidas = cur.fetchall() or []
        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning(f"SQL-FIRST P2B error consultando tareas vencidas: {e}")
        tareas_vencidas = []
    
    resultados = {
        "tareas_verificadas": len(tareas_vencidas),
        "notificaciones_enviadas": 0,
        "errores": 0,
        "detalles": []
    }
    
    for tarea in tareas_vencidas:
        # Calcular días vencida (soporta datetime nativo de pymssql o ISO string)
        try:
            raw_fl = tarea.get("fecha_limite")
            if isinstance(raw_fl, datetime):
                fecha_limite = raw_fl if raw_fl.tzinfo else raw_fl.replace(tzinfo=timezone.utc)
            else:
                fecha_limite = datetime.fromisoformat(str(raw_fl or "").replace("Z", "+00:00"))
                if fecha_limite.tzinfo is None:
                    fecha_limite = fecha_limite.replace(tzinfo=timezone.utc)
            dias_vencida = max(1, (ahora - fecha_limite).days)
        except Exception:
            dias_vencida = 1
        
        # Obtener email del usuario asignado
        usuario_id = tarea.get("usuario_asignado_id")
        if not usuario_id:
            continue
        
        usuario = None
        try:
            from modules.compras.sync_service import get_edarsahub_connection
            conn = get_edarsahub_connection()
            cur = conn.cursor(as_dict=True)
            cur.execute("""
                SELECT TOP 1 Email AS email, NombreCompleto AS name
                FROM dbo.Usuario_Catalogo
                WHERE CodigoUsuario=%s
                   OR Email=%s
                   OR Username=%s
                   OR CONVERT(VARCHAR(50), PublicUUID)=%s
            """, (usuario_id, usuario_id, usuario_id, usuario_id))
            usuario = cur.fetchone()
            conn.close()
        except Exception as e:
            logger.warning(f"SQL-FIRST P2B error consultando usuario: {e}")
            usuario = None
        if not usuario or not usuario.get("email"):
            continue
        
        # Enviar notificación
        resultado = await notification_service.notificar_tarea_vencida(
            tarea_id=tarea.get("id", ""),
            workflow_id=tarea.get("workflow_id", ""),
            tipo_tarea=tarea.get("tipo_tarea", ""),
            titulo=tarea.get("titulo", ""),
            fecha_limite=tarea.get("fecha_limite", ""),
            dias_vencida=dias_vencida,
            destinatario_email=usuario.get("email"),
            destinatario_nombre=usuario.get("name", "Usuario")
        )
        
        if resultado.get("notificado"):
            resultados["notificaciones_enviadas"] += 1
        else:
            resultados["errores"] += 1
        
        resultados["detalles"].append({
            "tarea_id": tarea.get("id"),
            "notificado": resultado.get("notificado"),
            "error": resultado.get("error")
        })
    
    logger.info(f"Verificación de vencidas: {resultados['tareas_verificadas']} tareas, {resultados['notificaciones_enviadas']} notificadas")
    
    return resultados


@router.post("/test-email")
async def test_email(
    destinatario: str = Query(..., description="Email de destino para prueba"),
    current_user: Dict[str, Any] = Depends(require_explicit_permission("SEGURIDAD_CONFIGURAR"))
):
    """
    Envía un email de prueba para verificar la configuración.
    """
    email_service = get_email_service()
    
    if not email_service.is_configured():
        return {
            "success": False,
            "message": "Servicio de email no configurado",
            "configured": False,
            "enabled": email_service.enabled,
            "smtp_configured": bool(email_service.smtp_host and email_service.smtp_user and email_service.smtp_password)
        }
    
    resultado = await email_service.enviar_email(
        destinatario=destinatario,
        asunto="EDARSA HUB - Email de Prueba",
        contenido_html="""
        <html>
        <body style="font-family: Arial, sans-serif; padding: 20px;">
            <h1 style="color: #1e40af;">Email de Prueba</h1>
            <p>Este es un email de prueba del sistema EDARSA HUB.</p>
            <p>Si recibes este mensaje, la configuración de SendGrid está funcionando correctamente.</p>
            <hr>
            <p style="color: #64748b; font-size: 12px;">
                Enviado desde EDARSA HUB - Sistema de Gestión Operativa
            </p>
        </body>
        </html>
        """
    )
    
    return resultado
