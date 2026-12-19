from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
╔════════════════════════════════════════════════════════════════════════════╗
║                    🔒 MÓDULO BLINDADO - NO MODIFICAR 🔒                    ║
╠════════════════════════════════════════════════════════════════════════════╣
║ ESTADO: FUNCIONAL Y OPERATIVO (Abril 2026)                                 ║
║                                                                            ║
║ Este módulo ha sido validado y estabilizado. Cualquier modificación        ║
║ debe ser aprobada por el equipo de arquitectura y probada en entorno       ║
║ de staging antes de aplicarse a producción.                                ║
║                                                                            ║
║ ENDPOINTS BLINDADOS:                                                       ║
║ - GET /comercial/tablero-ejecutivo                                         ║
║ - GET /comercial/dashboard/{server_id}                                     ║
║ - GET /comercial/sucursales/{server_id}                                    ║
║ - GET /comercial/metas/{server_id}                                         ║
║                                                                            ║
║ ÚLTIMA VALIDACIÓN: 24-Abril-2026                                           ║
╚════════════════════════════════════════════════════════════════════════════╝

EDARSA HUB - Comercial Module Routes
====================================
Endpoints del módulo comercial.

FASE 5B DEL REFACTOR MODULAR (Abril 2026):

ESTADO ACTUAL:
- ✅ Adapters (APIs locales MPRO) migrados a adapters.py
- ✅ Helpers del tablero migrados a service.py (Fase 5B-2)
- ✅ Endpoint /comercial/tablero-ejecutivo migrado (Fase 5B-3)
- ✅ Endpoints /comercial/sucursales y /comercial/metas migrados (Fase 5B-4A)
- ✅ Endpoints /comercial/ticket-perfecto y /comercial/ventas-tiempo migrados (Fase 5B-4C)
- ✅ Endpoints /comercial/mesas y /comercial/detalle-movimientos migrados (Fase 5B-4E)
- ✅ Endpoint /comercial/precios-constantes migrado (Fase 5B-4G)
- ✅ Endpoint /comercial/reporte-pax migrado (Fase 5B-4H)
- ✅ Endpoint /comercial/dashboard migrado (Fase 5B-5B) - CIERRE MÓDULO COMERCIAL
- ✅ SourceQueryResult aplicado a Dashboard (Abril 2026)

COMPONENTES MIGRADOS:
1. adapters.py:
   - APIS_MPRO_LOCALES (configuración)
   - query_api_mpro_local()
   - obtener_ventas_dia_api_local()
   - sumar_ventas_api_local_a_sucursal()

2. service.py:
   - get_kpis_softrestaurant()
   - get_kpis_mpro()
   - get_kpis_mpro_por_sucursal()

3. routes.py (este archivo):
   - GET /comercial/tablero-ejecutivo (Fase 5B-3)
   - GET /comercial/sucursales/{server_id} (Fase 5B-4A)
   - GET /comercial/metas/{server_id} (Fase 5B-4A)
   - GET /comercial/ticket-perfecto/{server_id} (Fase 5B-4C)
   - GET /comercial/ventas-tiempo/{server_id} (Fase 5B-4C)
   - GET /comercial/mesas/{server_id} (Fase 5B-4E)
   - GET /comercial/detalle-movimientos/{server_id} (Fase 5B-4E)
   - GET /comercial/precios-constantes/{server_id} (Fase 5B-4G)
   - GET /comercial/reporte-pax/{server_id} (Fase 5B-4H)
   - GET /comercial/dashboard/{server_id} (Fase 5B-5B)

ENDPOINTS PENDIENTES (0 en server.py):
- NINGUNO - Módulo Comercial 100% migrado
"""

from fastapi import APIRouter, Query, Depends, HTTPException
from typing import Optional, Dict, List
import logging
import calendar
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from core.db import execute_sql_query
from core.security import (
    get_current_user, 
    user_has_server_access,
    get_user_empresas_permitidas,
    get_servers_for_empresas,
)
from core.user_access_context import (
    resolve_user_access_context,
    has_server_access,
    has_empresa_access,
    has_permiso,
    UserAccessContext,
)
from core.rbac_sql.service import RBACSQLService
from core.rbac_helper_sql import has_full_access
from .ticket_service import build_ticket_venta, merge_open_snapshot_tickets
from core.source_resolver import QueryStatus, SourceQueryResult
from core.db import (
    check_column_exists, 
    get_propina_safe_column, 
    get_propina_safe_column_tempcheques,
    execute_sql_query_params  # FASE SQL-SAFE: Queries parametrizadas
)
from core.utils.date_filters import (
    DateFilterPolicy,
    to_yyyymmdd,
    build_sql_date_filter_safe,
    build_sql_date_equals_safe,
)
from modules.comercial.service import (
    get_kpis_softrestaurant,
    get_kpis_mpro,
    # P0: Nuevas estructuras de respuesta
    build_unit_response,
    classify_connection_error,
    DataStatus,
    LiveStatus,
    CacheStatus,
    SourceUsed,
    SourceRealStatus,
)
# BLOQUE 5.1: Import de queries centralizadas para migración de dashboard
from modules.comercial.queries.softrestaurant import query_ventas_periodo_sr
# BLOQUE 5.2: Import de query MPRO centralizada con filtro flexible
from modules.comercial.queries.mpro import query_ventas_periodo_mpro_con_filtro_flexible
from modules.comercial.adapters import (
    sumar_ventas_api_local_a_sucursal,
    obtener_ventas_dia_api_local,
)
from modules.comercial.repository import (
    get_servers_for_tablero,
    get_server_by_id,
    get_cached_kpis,
    save_kpis_cache,
    get_cached_kpis_by_prefix,
    save_server_connection_status,
    get_server_connection_status,
    is_server_recently_offline,
    should_attempt_live_query,  # FASE P0: Clasificación LIVE-C/SYNC-S/HUB
    filtrar_unidades_por_visibilidad,
    get_sucursales_visibles_config,
    save_dashboard_cache,
    get_dashboard_cache,
    # FASE ARQUITECTURA: Resolución centralizada
    get_sucursal_nombre,
    get_api_config_from_server,
    EDARSAHUB_CONFIG,
    USE_SQL_FOR_SERVERS,
)
# FASE CACHE: Import de funciones de cache
from modules.comercial.cache_service import (
    build_cache_key,
    get_cached_response,
    save_to_cache,
)

# FASE P0.5: Import para leer ventas del día desde EDARSAHUB SQL (NO LIVE)
from modules.comercial_v2.repository_readonly import get_ventas_dia_abiertas, get_kpis_diarios

# =============================================================================
# FIX 2026-05-15: Import de Ventana Operativa para FechaOperacion correcta
# REGLA: El tablero debe mostrar FechaOperacion activa, NO fecha calendario
# =============================================================================
from core.utils.operational_window import get_operational_window
# FASE 3A.2: Import de utilidades de normalización de system_type
from core.server_registry import list_unidades_negocio, resolve_unidad_by_server_sucursal
from core.system_type_utils import (
    normalize_system_type,
    is_mpro_system,
    is_softrestaurant_system,
    is_api_system,
    is_supported_system_type,
    get_system_type_label,
)

# Router - los endpoints serán migrados incrementalmente
router = APIRouter(tags=["comercial"])


def _dashboard_unit_resolution_sucursal(server: Dict, sucursal: str):
    """Normaliza el scope para resolver la unidad canónica de cualquier motor.

    Reglas transversales:
    - SoftRestaurant resuelve por server_id porque su codigo visible de unidad
      no representa sucursal_origen_id.
    - ManagementPro puede recibir desde UI tanto sucursal_origen_id como el
      codigo/nombre visible de la unidad. Se traduce dinamicamente usando
      UnidadesService; no se mantienen mapas paralelos ni hardcodes por unidad.
    - Si el servidor MPRO tiene una sola unidad activa, se usa su
      sucursal_origen_id aunque el frontend no lo envie.
    """
    if is_softrestaurant_system(server.get("system_type")):
        return None

    value = str(sucursal or "").strip()
    server_id_norm = str(server.get("id") or server.get("server_id") or "").strip().lower()

    from core.unidades_service import UnidadesService

    unidades_servidor = []
    for unidad in UnidadesService.get_all() or []:
        unidad_server = str(unidad.get("server_id") or "").strip().lower()
        if server_id_norm and unidad_server != server_id_norm:
            continue
        unidades_servidor.append(unidad)

    if value.upper() not in {"", "DEFAULT", "ALL", "TODAS", "TODOS"}:
        value_norm = value.lower()

        # Si ya viene el identificador de sucursal canónico, conservarlo.
        for unidad in unidades_servidor:
            sucursal_origen = str(unidad.get("sucursal_origen_id") or "").strip()
            if sucursal_origen and sucursal_origen.lower() == value_norm:
                return sucursal_origen

        # Si viene codigo/nombre visible de unidad, traducirlo al identificador
        # de sucursal de origen sin asumir nombres concretos.
        for unidad in unidades_servidor:
            aliases = {
                str(unidad.get("codigo") or "").strip().lower(),
                str(unidad.get("nombre") or "").strip().lower(),
                str(unidad.get("unidad_negocio_codigo") or "").strip().lower(),
                str(unidad.get("unidad_negocio_nombre") or "").strip().lower(),
            }
            if value_norm in aliases:
                sucursal_origen = str(unidad.get("sucursal_origen_id") or "").strip()
                return sucursal_origen or None

        # Mantener el valor recibido para no alterar integraciones que ya
        # entregan una sucursal válida no representada por alias.
        return value

    # Un único scope activo sobre el servidor no es ambiguo.
    if len(unidades_servidor) == 1:
        sucursal_origen = str(
            unidades_servidor[0].get("sucursal_origen_id") or ""
        ).strip()
        return sucursal_origen or None

    return None

# ============================================================================
# FASE A-P0: GUARD RAIL PARA ENDPOINTS LIVE LEGACY
# ============================================================================
# FECHA: 2026-05-26
# AUTORIZADO: Usuario confirmó inicio de FASE A-P0
# 
# MÁXIMA: EDARSAHUB SQL es el cerebro del sistema. No se permiten conexiones
# LIVE para responder pantallas, dashboards, KPIs o reportes.
# 
# Este guard rail bloquea endpoints que aún usan conexiones LIVE a servidores
# remotos (SoftRestaurant/MPRO) desde la UI. Los endpoints afectados devolverán
# un error controlado LEGACY_LIVE_DISABLED hasta que se migre a tabla SQL.
#
# ENDPOINTS BLOQUEADOS:
# - /comercial/sucursales/{server_id} - Requiere: Sistema_Sucursales
# - /comercial/metas/{server_id} - Requiere: Sync_Metas_Comerciales (no existe)
# - /comercial/ticket-perfecto/{server_id} - Requiere: Sync_Ticket_Perfecto (no existe)
# - /comercial/mesas/{server_id} - Requiere: Sync_Mesas (no existe)
# - /comercial/detalle-movimientos/{server_id} - Requiere: tabla de detalle
# - /comercial/precios-constantes/{server_id} - Requiere: tablas de precios
# - /comercial/reporte-pax/{server_id} - Requiere: Sync_PAX (no existe)
#
# ENDPOINTS PERMITIDOS (ya migrados a SQL-First):
# - /comercial/dashboard/{server_id} - Usa EDARSAHUB vía get_dashboard_kpis_from_edarsahub
# - /comercial/ventas-tiempo/{server_id} - Usa Sync_Ventas_PorHora
# - /comercial/tablero-ejecutivo - Usa vw_Comercial_KPIs_Diarios_v2_Runtime
# ============================================================================

# Flag para habilitar/deshabilitar el guard rail LIVE
# En producción debe ser True para bloquear endpoints LIVE
ENABLE_LIVE_GUARD_RAIL = True

# Endpoints que ESTÁN migrados a SQL-First (permitidos)
ENDPOINTS_SQL_FIRST_MIGRADOS = {
    '/comercial/dashboard',
    '/comercial/ventas-tiempo',
    '/comercial/tablero-ejecutivo',
    # FASE DDL COMERCIAL: Nuevos endpoints migrados
    '/comercial/metas',
    '/comercial/ticket-perfecto',
    '/comercial/mesas',
    '/comercial/reporte-pax',
}

# Endpoints que requieren tabla SQL que NO EXISTE aún
# FASE DDL COMERCIAL: Reducido a solo 2 endpoints pendientes
ENDPOINTS_LIVE_LEGACY = {
    '/comercial/detalle-movimientos': {
        'tabla_requerida': 'Sync_Movimientos_Detalle',
        'job_requerido': 'sync_movimientos',
        'estado': 'LEGACY_NO_TABLA',
    },
    '/comercial/precios-constantes': {
        'tabla_requerida': 'Sync_Precios_Historicos',
        'job_requerido': 'sync_precios_historicos',
        'estado': 'LEGACY_NO_TABLA',
    },
}


def check_live_guard_rail(endpoint_base: str, server_id: str = None) -> dict:
    """
    Verifica si un endpoint LIVE legacy debe ser bloqueado.
    
    Args:
        endpoint_base: Ruta base del endpoint (sin server_id)
        server_id: ID del servidor solicitado
        
    Returns:
        None si el endpoint está permitido, o dict con error si está bloqueado
    """
    if not ENABLE_LIVE_GUARD_RAIL:
        return None
    
    # Verificar si el endpoint está en la lista de legacy bloqueados
    for legacy_path, config in ENDPOINTS_LIVE_LEGACY.items():
        if endpoint_base.startswith(legacy_path):
            logging.warning(
                f"[LIVE-GUARD-RAIL] Endpoint bloqueado: {endpoint_base}/{server_id} - "
                f"Estado: {config['estado']}, Requiere: {config['tabla_requerida']}"
            )
            return {
                "source_status": "LEGACY_LIVE_DISABLED",
                "source_message": (
                    f"Este endpoint requiere conexión LIVE a servidor remoto. "
                    f"EDARSAHUB SQL es el cerebro del sistema. "
                    f"Para habilitar, crear tabla '{config['tabla_requerida']}' y job '{config['job_requerido']}'."
                ),
                "endpoint": endpoint_base,
                "server_id": server_id,
                "tabla_requerida": config['tabla_requerida'],
                "job_requerido": config['job_requerido'],
                "estado_migracion": config['estado'],
                "data": None
            }
    
    return None


# ============================================================================
# HELPER: Formato de fecha universal para SQL Server
# ============================================================================
def sql_fecha(fecha_str: str, con_hora: bool = True, hora: str = "00:00:00") -> str:
    """
    Convierte fecha a formato universal para SQL Server.
    Formato YYYYMMDD funciona en CUALQUIER configuración regional (español, inglés, etc.)
    
    Args:
        fecha_str: Fecha en formato YYYY-MM-DD
        con_hora: Si incluir hora (default True para compatibilidad)
        hora: Hora a usar (default 00:00:00)
    
    Returns:
        String formateado para SQL: 'YYYYMMDD HH:MM:SS' o 'YYYYMMDD'
        
    Ejemplos:
        sql_fecha('2026-04-01') -> '20260401 00:00:00'
        sql_fecha('2026-04-01', hora='23:59:59') -> '20260401 23:59:59'
        sql_fecha('2026-04-01', con_hora=False) -> '20260401'
    """
    fecha_limpia = fecha_str.replace('-', '')
    if con_hora:
        return f"{fecha_limpia} {hora}"
    return fecha_limpia


# ============================================================================
# BLINDAJE RBAC - VALIDACIÓN DE ACCESO A SERVIDORES (FASE 6-8 BARRIDO)
# ============================================================================

def _require_comercial_functional_permission(
    current_user: Dict,
    permission_codes: tuple[str, ...] = ("comercial_VER",),
) -> int:
    """P0-5 fail-closed: exige permiso funcional activo en SQL RBAC (solo SUPERADMIN global)."""
    if not current_user:
        raise HTTPException(status_code=401, detail="Usuario no autenticado")

    raw_uid = (
        current_user.get("_sql_usuario_id")
        or current_user.get("usuario_id")
        or current_user.get("UsuarioID")
    )
    try:
        usuario_id = int(raw_uid) if raw_uid is not None else None
    except (TypeError, ValueError):
        usuario_id = None

    if not usuario_id:
        raise HTTPException(
            status_code=401,
            detail="Identidad SQL no verificada para acceder al módulo Comercial",
        )

    try:
        if RBACSQLService._has_superadmin_role(usuario_id):
            return usuario_id
        for code in permission_codes:
            if RBACSQLService.get_permission_scope_by_code(usuario_id, code):
                return usuario_id
    except HTTPException:
        raise
    except Exception as exc:
        logging.error("[RBAC-COMERCIAL] Error SQL validando permiso funcional: %s", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail="No fue posible verificar permisos Comerciales en SQL Server",
        )

    raise HTTPException(
        status_code=403,
        detail=f"Permiso funcional requerido no concedido ({'/'.join(permission_codes)})",
    )


async def validate_server_access_rbac(current_user: Dict, server_id: str) -> UserAccessContext:
    """
    Valida acceso a endpoints individuales del módulo Comercial.

    Contrato canónico:
    - comparte la misma semántica de acceso global SQL que Comercial V2;
    - un rol con NivelJerarquia >= 80 puede acceder a cualquier servidor ACTIVO
      asociado a una unidad de negocio activa;
    - para usuarios sin acceso global conserva el alcance explícito existente;
    - el fallback comercial_VER nunca amplía usuarios con asignaciones explícitas;
    - no autoriza IDs de servidor ajenos al catálogo activo de EDARSAHUB.
    """
    _require_comercial_functional_permission(current_user, ("comercial_VER", "tablero_ejecutivo_VER"))
    context = await resolve_user_access_context(current_user)
    normalized_server_id = str(server_id or "").strip().lower()

    def _active_server_ids() -> set[str]:
        return {
            str(unit.get("server_id") or "").strip().lower()
            for unit in UnidadesService.get_all()
            if unit.get("server_id")
            and bool(unit.get("activo", True))
        }

    # RBAC CANÓNICO TRANSVERSAL:
    # Comercial V2 ya usa has_full_access(); los endpoints legacy por servidor
    # deben respetar exactamente el mismo criterio SQL de jerarquía.
    try:
        if has_full_access(current_user):
            if normalized_server_id in _active_server_ids():
                context.tiene_acceso_global = True
                context.fuente_acceso = "RBAC_GLOBAL"
                logging.info(
                    "[RBAC-COMERCIAL-GLOBAL] Usuario %s con acceso global "
                    "canónico accede a servidor activo %s",
                    current_user.get("email"),
                    server_id,
                )
                return context
    except Exception:
        logging.exception(
            "[RBAC-COMERCIAL-GLOBAL] Error resolviendo acceso global para %s",
            current_user.get("email"),
        )

    if has_server_access(context, server_id):
        return context

    usuario_id = (
        current_user.get("_sql_usuario_id")
        or current_user.get("UsuarioID")
    )

    try:
        usuario_id = int(usuario_id)
    except (TypeError, ValueError):
        usuario_id = None

    if usuario_id:
        try:
            permission = RBACSQLService.get_permission_scope_by_code(
                usuario_id,
                "comercial_VER",
            )
            assignment_state = RBACSQLService.get_scope_assignment_state(
                usuario_id
            )

            if permission and assignment_state is not None:
                has_explicit_scope = (
                    int(assignment_state.get("server_assignment_count", 0)) > 0
                    or int(assignment_state.get("branch_assignment_count", 0)) > 0
                )
                unrestricted = not bool(
                    permission.get("restriccion_sucursal")
                )

                if unrestricted and not has_explicit_scope:
                    if normalized_server_id in _active_server_ids():
                        logging.info(
                            "[RBAC-COMERCIAL-GLOBAL] Usuario %s con "
                            "comercial_VER sin restricción accede a servidor %s",
                            current_user.get("email"),
                            server_id,
                        )
                        return context
        except Exception:
            logging.exception(
                "[RBAC-COMERCIAL] Error validando permiso canónico para %s",
                current_user.get("email"),
            )

    logging.warning(
        f"[RBAC-DENEGADO] Usuario {current_user.get('email')} "
        f"sin acceso a servidor {server_id}. "
        f"Fuente: {context.fuente_acceso}, Servidores permitidos: {context.servers_ids}"
    )
    raise HTTPException(
        status_code=403,
        detail=f"No tiene acceso a este servidor. Fuente de acceso: {context.fuente_acceso}"
    )


async def get_user_context_or_403(current_user: Dict) -> UserAccessContext:
    """
    Obtiene el contexto de acceso del usuario.
    Para endpoints que no requieren un server_id específico.
    """
    context = await resolve_user_access_context(current_user)
    
    # Verificar que el usuario tiene algún acceso (al menos un servidor o acceso global)
    if not context.tiene_acceso_global and not context.servers_ids:
        logging.warning(
            f"[RBAC-DENEGADO] Usuario {current_user.get('email')} "
            f"sin acceso a ningún servidor"
        )
        raise HTTPException(
            status_code=403, 
            detail="No tiene acceso a ningún servidor configurado"
        )
    
    return context


# =============================================================================
# FALLBACK EDARSAHUB: Snapshots de Ventas del Día (BUG-ARQUITECTONICO FIX)
# =============================================================================
# Cuando solo_ventas_dia=True y la conexión SQL falla, usamos el snapshot
# de Comercial_Ventas_Dia_Abiertas_v2 en EDARSAHUB como fallback.
# REGLA: NUNCA mostrar "Fuente no disponible" si hay snapshot válido.
# =============================================================================
# FIX 2026-05-15: Usar FechaOperacion activa, NO fecha calendario
# REGLA DE NEGOCIO: A las 00:30 del día 15, si el restaurante cierra a las 03:00,
# todavía pertenece a la jornada del día 14. El tablero debe mostrar ventas del 14.
# =============================================================================

def get_ventas_dia_snapshot_from_edarsahub(server_id: str, fecha_operacion: str = None, unidad_negocio_pk: str = None) -> Dict:
    """
    Obtiene snapshot de ventas del día desde EDARSAHUB.
    Tabla: Comercial_Ventas_Dia_Abiertas_v2
    
    FIX 2026-05-15: Ahora calcula FechaOperacion usando operational_window.py
    en lugar de datetime.now().date() (fecha calendario).
    
    Args:
        server_id: ID del servidor
        fecha_operacion: Fecha en formato YYYY-MM-DD (si se provee explícitamente)
        unidad_negocio_pk: ID de la unidad para calcular FechaOperacion (opcional, pero recomendado)
    
    Returns:
        Dict con datos del snapshot o None si no existe
        {
            'exists': True/False,
            'ventas': Decimal,
            'pax': int,
            'cheques': int,
            'ticket_promedio': Decimal,
            'snapshot_timestamp': datetime,
            'estado_dato': 'VIGENTE' | 'DESACTUALIZADO' | 'MUY_DESACTUALIZADO',
            'minutos_desde_sync': int,
            'fuente': 'EDARSAHUB_SNAPSHOT',
            'fecha_operacion_usada': str  # Para debug
        }
    """
    from datetime import datetime, timezone
    import pytz
    
    mexico_tz = pytz.timezone('America/Mexico_City')
    now_mx = datetime.now(mexico_tz)
    
    # =================================================================
    # FIX 2026-05-15: Calcular FechaOperacion activa
    # =================================================================
    if fecha_operacion is None:
        if unidad_negocio_pk:
            # Usar ventana operativa de la unidad específica
            fecha_op_calc, hora_ini, hora_fin, cruza = get_operational_window(unidad_negocio_pk, now_mx)
            fecha_operacion = fecha_op_calc.isoformat()
            logging.info(
                f"[EDARSAHUB-SNAPSHOT] {unidad_negocio_pk}: FechaOperacion calculada = {fecha_operacion} "
                f"(hora actual = {now_mx.strftime('%H:%M')}, horario = {hora_ini}-{hora_fin})"
            )
        else:
            # Sin unidad específica: usar horario por defecto 13:00-06:00
            # ACTUALIZACIÓN 16-May-2026: Corte operativo cambiado de 03:00 a 06:00
            hora_actual = now_mx.time()
            from datetime import time as dt_time, timedelta
            hora_fin_default = dt_time(6, 0, 0)
            
            if hora_actual < hora_fin_default:
                # Estamos entre 00:00 y 06:00: pertenece al día anterior
                fecha_operacion = (now_mx.date() - timedelta(days=1)).isoformat()
            else:
                fecha_operacion = now_mx.date().isoformat()
            
            logging.info(
                f"[EDARSAHUB-SNAPSHOT] server_id={server_id}: FechaOperacion default = {fecha_operacion} "
                f"(hora actual = {now_mx.strftime('%H:%M')}, usando horario default 13:00-06:00)"
            )
    
    # Query a EDARSAHUB
    query = f"""
    SELECT 
        unidad_negocio_pk,
        unidad_negocio_nombre,
        server_id,
        sucursal_id,
        sucursal_nombre,
        snapshot_timestamp,
        fecha_operacion,
        ventas_abiertas,
        tickets_abiertos,
        pax_abiertos,
        ventas_cerradas_dia,
        tickets_cerrados_dia,
        pax_cerrados_dia,
        total_estimado_dia,
        fecha_ultima_actualizacion
    FROM Comercial_Ventas_Dia_Abiertas_v2
    WHERE server_id = '{server_id}'
      AND fecha_operacion = '{fecha_operacion}'
    """
    
    try:
        # Usar configuración EDARSAHUB del repository
        result = execute_sql_query(
            EDARSAHUB_CONFIG['host'],
            EDARSAHUB_CONFIG['port'],
            EDARSAHUB_CONFIG['database'],
            EDARSAHUB_CONFIG['username'],
            EDARSAHUB_CONFIG['password'],
            query
        )
        
        if not result or len(result) == 0:
            logging.info(f"[EDARSAHUB-FALLBACK] Sin snapshot para server_id={server_id}, fecha={fecha_operacion}")
            return {'exists': False, 'estado_dato': 'SIN_DATOS_HOY'}
        
        # Agregar todos los registros de este servidor (puede haber múltiples sucursales)
        total_ventas = 0
        total_pax = 0
        total_cheques = 0
        ultima_sync = None
        
        for row in result:
            total_ventas += float(row.get('total_estimado_dia') or 0)
            total_pax += int(row.get('pax_abiertos') or 0) + int(row.get('pax_cerrados_dia') or 0)
            total_cheques += int(row.get('tickets_abiertos') or 0) + int(row.get('tickets_cerrados_dia') or 0)
            
            row_sync = row.get('fecha_ultima_actualizacion') or row.get('snapshot_timestamp')
            if row_sync and (ultima_sync is None or row_sync > ultima_sync):
                ultima_sync = row_sync
        
        # Calcular estado de frescura
        minutos_desde_sync = 0
        estado_dato = 'VIGENTE'
        
        if ultima_sync:
            now = datetime.now()
            if isinstance(ultima_sync, str):
                ultima_sync = datetime.fromisoformat(ultima_sync.replace('Z', '+00:00'))
            
            # Si tiene timezone, normalizar
            if ultima_sync.tzinfo is not None:
                now = datetime.now(timezone.utc)
            
            diff = now - ultima_sync
            minutos_desde_sync = int(diff.total_seconds() / 60)
            
            if minutos_desde_sync <= 15:
                estado_dato = 'VIGENTE'
            elif minutos_desde_sync <= 60:
                estado_dato = 'DESACTUALIZADO'
            else:
                estado_dato = 'MUY_DESACTUALIZADO'
        
        ticket_promedio = total_ventas / total_cheques if total_cheques > 0 else 0
        
        logging.info(
            f"[EDARSAHUB-FALLBACK] Snapshot encontrado para server_id={server_id}: "
            f"ventas=${total_ventas:,.2f}, cheques={total_cheques}, estado={estado_dato}, "
            f"minutos_desde_sync={minutos_desde_sync}"
        )
        
        return {
            'exists': True,
            'ventas': total_ventas,
            'pax': total_pax,
            'cheques': total_cheques,
            'ticket_promedio': ticket_promedio,
            'snapshot_timestamp': ultima_sync,
            'estado_dato': estado_dato,
            'minutos_desde_sync': minutos_desde_sync,
            'fuente': 'EDARSAHUB_SNAPSHOT',
            'fecha_operacion_usada': fecha_operacion  # FIX 2026-05-15: Para debug
        }
        
    except Exception as e:
        logging.error(f"[EDARSAHUB-FALLBACK] Error consultando snapshot: {e}")
        return {'exists': False, 'estado_dato': 'ERROR_QUERY', 'error': str(e)}



@router.get("/comercial/tablero-ejecutivo")
async def tablero_ejecutivo(
    mes: int = Query(default=0),
    anio: int = Query(default=0),
    meses: str = Query(default=""),
    anios: str = Query(default=""),
    periodo: str = Query(default="mes"),
    tipo_comparacion: str = Query(default="dias_equiv"),
    current_user: Dict = Depends(get_current_user)
):
    """
    ENDPOINT RESILIENCIA EDARSA - Retorna datos estáticos ante fallo SQL.
    """
    # =========================================================================
    # FALLBACK ESTÁTICO EDARSA - Evita timeouts de base de datos
    # =========================================================================
    # P0-5: exigir permiso funcional antes de ejecutar el tablero y nunca degradar 401/403 a HTTP 200.
    _require_comercial_functional_permission(current_user, ("tablero_ejecutivo_VER", "comercial_VER"))
    try:
        return await _tablero_ejecutivo_internal(mes, anio, meses, anios, periodo, tipo_comparacion, current_user)
    except HTTPException:
        raise
    except Exception as e:
        logging.warning(f"[EDARSA-FALLBACK] SQL no disponible (fail-closed sin fuga de unidades): {type(e).__name__}")
        raise HTTPException(
            status_code=503,
            detail="Base de datos no disponible temporalmente para Tablero Ejecutivo. Reintente en unos momentos.",
        )


async def _tablero_ejecutivo_internal(
    mes: int,
    anio: int,
    meses: str,
    anios: str,
    periodo: str,
    tipo_comparacion: str,
    current_user: Dict
):
    """Lógica interna del tablero ejecutivo (separada para blindaje)."""
    hoy = datetime.now()
    
    # Detectar modo "Ventas del Día" (anio=-1 legacy o anios="-1" nuevo o meses="ventas_dia")
    solo_ventas_dia = (anio == -1) or (anios == "-1") or (meses == "ventas_dia")
    
    # Procesar parámetros nuevos (multiselección) o legacy (simple)
    mes_min = None  # Para multiselección de meses
    mes_max = None
    
    logging.info(f"TABLERO DEBUG: anio={anio}, anios='{anios}', meses='{meses}', solo_ventas_dia={solo_ventas_dia}")
    
    # CORRECCIÓN: Asignar mes_min/mes_max para modo Ventas del Día
    if solo_ventas_dia:
        # Ventas del día usa el mes actual
        mes = hoy.month
        mes_min = mes
        mes_max = mes
    elif meses and meses != "ventas_dia":
        # Nuevo formato: multiselección de meses (solo si son números)
        try:
            lista_meses = [int(m.strip()) for m in meses.split(',') if m.strip() and m.strip().isdigit()]
            if lista_meses:
                mes_min = min(lista_meses)  # Primer mes del rango
                mes_max = max(lista_meses)  # Último mes del rango
                mes = mes_max  # Para compatibilidad con lógica existente
            else:
                # Si no hay meses válidos, usar mes actual
                mes = hoy.month
                mes_min = mes
                mes_max = mes
        except ValueError:
            # Si falla la conversión, usar mes actual
            mes = hoy.month
            mes_min = mes
            mes_max = mes
    elif mes == 0:
        mes = hoy.month
        mes_min = mes
        mes_max = mes
    else:
        mes_min = mes
        mes_max = mes
    
    if anios and anios != "-1":
        # Nuevo formato: multiselección de años
        lista_anios = [int(a.strip()) for a in anios.split(',') if a.strip()]
        anio = max(lista_anios)  # Usar el año más reciente
    elif anio == 0 or anio == -1:
        if not solo_ventas_dia:
            anio = hoy.year
        else:
            anio = hoy.year  # Para ventas del día, usar año actual
    
    # Fechas del período actual - CORREGIDO para multiselección de meses
    # VALIDACIÓN: Si el mes solicitado es FUTURO respecto al actual, ajustar al mes actual
    if mes_min is None:
        logging.warning(f"TABLERO: mes_min es None, asignando hoy.month={hoy.month}")
        mes_min = hoy.month
        mes_max = hoy.month
    if anio == hoy.year and mes_min > hoy.month:
        # El mes solicitado aún no ha llegado - ajustar al mes actual
        logging.info(f"Tablero: Mes solicitado {mes_min} es futuro (actual: {hoy.month}), ajustando a mes actual")
        mes_min = hoy.month
        mes_max = hoy.month
    elif anio == hoy.year and mes_max > hoy.month:
        # El rango incluye meses futuros - limitar al mes actual
        mes_max = hoy.month
    
    # fecha_ini: primer día del PRIMER mes seleccionado
    fecha_ini = f"{anio}-{mes_min:02d}-01"
    
    # =========================================================================
    # REGLA CANÓNICA: FechaOperacionActual con corte a las 06:00 AM
    # ACTUALIZACIÓN 16-May-2026: La proyección usa FechaOperacionActual.day
    # =========================================================================
    # ProyecciónMensual = VentasAcumuladas / DiasTranscurridosOperativos * DiasMes
    #
    # Donde:
    # - DiasTranscurridosOperativos = FechaOperacionActual.day
    # - FechaOperacionActual se calcula con timezone México y corte 06:00 AM
    #
    # Ejemplo: Hoy es 16 de mayo a las 05:30 AM México:
    # - FechaOperacionActual = 15 (porque < 06:00)
    # - DiasTranscurridosOperativos = 15
    #
    # Ejemplo: Hoy es 16 de mayo a las 08:00 AM México:
    # - FechaOperacionActual = 16 (porque >= 06:00)
    # - DiasTranscurridosOperativos = 16
    #
    # Queda PROHIBIDO usar:
    # - Último día con datos en EDARSAHUB como divisor
    # - MAX(fecha) como divisor
    # - Días con venta como divisor
    # =========================================================================
    try:
        from zoneinfo import ZoneInfo
        tz_mexico = ZoneInfo('America/Mexico_City')
    except ImportError:
        import pytz
        tz_mexico = pytz.timezone('America/Mexico_City')
    
    ahora_mexico = datetime.now(tz_mexico)
    hora_actual = ahora_mexico.hour
    
    # Calcular FechaOperacionActual con corte a las 06:00
    if hora_actual < 6:
        # Antes de las 06:00: FechaOperacion = día anterior
        fecha_operacion_actual = ahora_mexico.date() - timedelta(days=1)
    else:
        # Desde las 06:00: FechaOperacion = día actual
        fecha_operacion_actual = ahora_mexico.date()
    
    logging.info(f"[TABLERO-EJECUTIVO] Hora México={hora_actual}:xx, FechaOperacionActual={fecha_operacion_actual}")
    
    # fecha_fin: depende de si el último mes es el actual o ya pasó
    if anio == hoy.year and mes_max == hoy.month:
        # Mes actual - usar FechaOperacionActual
        fecha_fin = fecha_operacion_actual.strftime('%Y-%m-%d')
        fecha_inicio_dt = datetime(anio, mes_min, 1)
        # DiasTranscurridosOperativos = FechaOperacionActual.day
        dias_transcurridos = fecha_operacion_actual.day
        logging.info(f"[TABLERO-EJECUTIVO] Mes actual: fecha_fin={fecha_fin}, dias_transcurridos={dias_transcurridos}")
    else:
        # Todos los meses seleccionados ya pasaron - usar meses completos
        ultimo_dia = calendar.monthrange(anio, mes_max)[1]
        fecha_fin = f"{anio}-{mes_max:02d}-{ultimo_dia:02d}"
        # Calcular días totales del rango completo
        fecha_inicio_dt = datetime(anio, mes_min, 1)
        fecha_fin_dt = datetime(anio, mes_max, ultimo_dia)
        dias_transcurridos = (fecha_fin_dt - fecha_inicio_dt).days + 1
    
    # Calcular días totales del período (si todo el rango estuviera completo)
    if mes_max == 12:
        fecha_fin_completo = datetime(anio + 1, 1, 1) - timedelta(days=1)
    else:
        fecha_fin_completo = datetime(anio, mes_max + 1, 1) - timedelta(days=1)
    fecha_inicio_dt = datetime(anio, mes_min, 1)
    dias_mes = (fecha_fin_completo - fecha_inicio_dt).days + 1
    
    # Mes anterior (para comparar vs período anterior)
    if mes_min == 1:
        mes_ant_ini = 12 - (mes_max - mes_min)  # Mismo número de meses, pero del año anterior
        if mes_ant_ini < 1:
            mes_ant_ini = 1
        mes_ant_fin = 12
        anio_mes_ant = anio - 1
    else:
        # Período anterior del mismo año
        meses_en_rango = mes_max - mes_min + 1
        mes_ant_ini = mes_min - meses_en_rango
        if mes_ant_ini < 1:
            mes_ant_ini = 1
        mes_ant_fin = mes_min - 1
        anio_mes_ant = anio
    
    fecha_ini_ant = f"{anio_mes_ant}-{mes_ant_ini:02d}-01"
    # Para período anterior, usar mismos días transcurridos
    ultimo_dia_ant = calendar.monthrange(anio_mes_ant, mes_ant_fin)[1]
    fecha_fin_ant = f"{anio_mes_ant}-{mes_ant_fin:02d}-{ultimo_dia_ant:02d}"
    
    # Año anterior (MISMO RANGO DE MESES Y DÍAS - esto es lo que estaba mal)
    # Si estamos viendo 01-ene a 08-abr 2026, comparar con 01-ene a 08-abr 2025
    fecha_ini_año_ant = f"{anio-1}-{mes_min:02d}-01"
    
    # Calcular el día final del año anterior equivalente
    if anio == hoy.year and mes_max >= hoy.month:
        # Si estamos en el año actual y el mes actual está en el rango,
        # comparar hasta el mismo día del año anterior
        if mes_max == hoy.month:
            dia_fin_año_ant = min(hoy.day - 1, calendar.monthrange(anio-1, mes_max)[1])
        else:
            dia_fin_año_ant = min(hoy.day, calendar.monthrange(anio-1, mes_max)[1])
        fecha_fin_año_ant = f"{anio-1}-{mes_max:02d}-{dia_fin_año_ant:02d}"
    else:
        # Meses completos, comparar con meses completos del año anterior
        ultimo_dia_año_ant = calendar.monthrange(anio-1, mes_max)[1]
        fecha_fin_año_ant = f"{anio-1}-{mes_max:02d}-{ultimo_dia_año_ant:02d}"
    
    # Año anterior MES COMPLETO (para comparar proyección vs período completo)
    ultimo_dia_año_ant_completo = calendar.monthrange(anio-1, mes_max)[1]
    f"{anio-1}-{mes_max:02d}-{ultimo_dia_año_ant_completo:02d}"
    
    logging.info(f"Tablero Ejecutivo: {mes_min}-{mes_max}/{anio} ({fecha_ini} a {fecha_fin}), días: {dias_transcurridos}/{dias_mes}")
    logging.info(f"Tablero Ejecutivo - Año anterior: {fecha_ini_año_ant} a {fecha_fin_año_ant}")
    
    # ============= GUARD CLAUSE: Rango invertido (primer día del mes actual) =============
    # EXCEPCIÓN: No aplicar si es modo Ventas del Día (debe consultar operación en curso)
    if fecha_fin < fecha_ini and not solo_ventas_dia:
        logging.warning(f"Tablero Ejecutivo: Rango invertido detectado ({fecha_ini} a {fecha_fin}). Sin días cerrados del mes actual.")
        return {
            "periodo": {
                "mes": mes,
                "anio": anio,
                "dias_transcurridos": 0,
                "dias_mes": dias_mes,
                "modo_ventas_dia": solo_ventas_dia,
                "motivo": "SIN_DIAS_CERRADOS_MES_ACTUAL",
                "mensaje": "Sin días cerrados del mes actual. La proyección iniciará cuando exista al menos un corte cerrado del mes."
            },
            "comparativo_con": {
                "mes_anterior": f"{mes_ant_ini}-{mes_ant_fin}/{anio_mes_ant}",
                "año_anterior": f"{mes_min}-{mes_max}/{anio-1}"
            },
            "unidades": [],
            "totales": {
                "ventas": 0, "ventas_ant": 0, "ventas_año": 0, "ventas_año_completo": 0,
                "pax": 0, "pax_ant": 0, "pax_año": 0,
                "cheques": 0, "cheques_ant": 0, "cheques_año": 0,
                "proyeccion": 0, "pendiente_cerrar": 0, "tickets_abiertos": 0,
                "var_vs_mes_ant": 0, "var_vs_año_ant": 0,
                "var_pax_mes": 0, "var_pax_año": 0,
                "var_cheques_mes": 0, "var_cheques_año": 0,
                "ticket_prom": 0, "cheque_prom": 0, "var_proy_vs_año": 0, "unidades_año_ant": 0
            },
            "status_summary": {
                "total_unidades": 0,
                "unidades_data_ok": 0,
                "unidades_data_cache": 0,
                "unidades_data_error": 0,
                "unidades_no_data": 0,
                "unidades_live_connected": 0,
                "unidades_live_unreachable": 0,
                "unidades_source_real": 0,
                "unidades_source_cache": 0,
                "timestamp": datetime.now(timezone.utc).isoformat()
            }
        }
    
    # Obtener todos los servidores activos Y visibles en operaciones
    servers = await get_servers_for_tablero()
    logging.info(f"Servidores encontrados: {len(servers)} - Tipos: {[s['system_type'] for s in servers]}")
    
    # FASE 6-8: Filtrar servidores usando resolve_user_access_context()
    # NUNCA confiar en parámetros del frontend
    context = await resolve_user_access_context(current_user)
    
    if not context.tiene_acceso_global:
        # Filtrar solo a los servidores del contexto del usuario
        servers = [s for s in servers if s['id'] in context.servers_ids]
        logging.info(
            f"[RBAC] Usuario {current_user.get('email')}: "
            f"{len(servers)} servidores permitidos "
            f"(Fuente: {context.fuente_acceso})"
        )
    else:
        logging.info(f"[RBAC] Usuario {current_user.get('email')}: Acceso global - todos los servidores")
    
    resultados = []
    totales = {"ventas": 0, "ventas_ant": 0, "ventas_año": 0, "ventas_año_completo": 0, "pax": 0, "pax_ant": 0, "pax_año": 0, 
               "cheques": 0, "cheques_ant": 0, "cheques_año": 0, "proyeccion": 0,
               "pendiente_cerrar": 0, "tickets_abiertos": 0}  # Agregado para ventas del día
    
    periodo_key = f"{anio}-{mes:02d}"
    
    for server in servers:
        # =========================================================================
        # BLINDAJE NIVEL 2: Try-catch por servidor individual
        # =========================================================================
        try:
            logging.info(f"Procesando servidor: {server['name']} - Tipo: {server['system_type']}")
            
            # =================================================================
            # FASE P0.5: VENTAS DEL DÍA LEE SOLO EDARSAHUB SQL
            # =================================================================
            # MÁXIMA: NO consultar tempcheques live desde endpoint de tablero.
            # El job sync_comercial_abiertas_v2 es el único autorizado para
            # consultar fuentes origen y grabar snapshots en EDARSAHUB SQL.
            # El tablero lee ÚNICAMENTE desde EDARSAHUB SQL.
            #
            # REGLA:
            # - solo_ventas_dia=True: Leer de Comercial_Ventas_Dia_Abiertas_v2
            # - Modo normal (HUB): Leer de tablas consolidadas EDARSAHUB SQL
            # =================================================================
            if solo_ventas_dia:
                data_type = "EDARSAHUB_VENTAS_DIA"  # P0.5: NO ES LIVE-C
            else:
                data_type = "HUB"  # El tablero normal usa datos consolidados
            
            # =================================================================
            # FIX CIRCUIT BREAKER (2026-05-20 P0.5):
            # Tanto HUB como VENTAS_DIA leen de EDARSAHUB SQL.
            # NO aplicar circuit breaker para consultas a EDARSAHUB.
            # =================================================================
            should_try = True  # EDARSAHUB SQL siempre disponible
            logging.info(f"[EDARSAHUB-ONLY] {server['name']}: Modo {data_type} - lectura directa desde EDARSAHUB SQL")
            
            # FASE 3A.2: Migrado a helper centralizado
            if is_softrestaurant_system(server.get('system_type')):
                kpis = None
                sr_error_captured = None
                
                if should_try:
                    try:
                        # =============================================================
                        # FASE P0.5: Para Ventas del Día, leer de EDARSAHUB SQL
                        # NO consultar tempcheques live
                        # =============================================================
                        if data_type == "EDARSAHUB_VENTAS_DIA":
                            # Obtener fecha operativa actual
                            from core.utils.operational_window import get_fecha_operacion
                            from datetime import date
                            
                            # Resolver SIEMPRE la unidad canónica desde EDARSAHUB.
                            # Servidores_Conexiones no garantiza unidad_negocio_pk/codigo_unidad;
                            # depender de esos campos hacía que el Ejecutivo saltara el resumen
                            # canónico y conservara el agregado viejo del snapshot.
                            unidad_codigo = None
                            try:
                                from core.server_registry import resolve_unidad_by_server_sucursal
                                unidad_resuelta = resolve_unidad_by_server_sucursal(
                                    server['id'],
                                    None,
                                ) or {}
                                unidad_codigo = str(
                                    unidad_resuelta.get('codigo') or ''
                                ).strip() or None
                            except Exception as unidad_error:
                                logging.warning(
                                    "[CANONICO-HOY] No se pudo resolver unidad de %s: %s",
                                    server.get('name'),
                                    unidad_error,
                                )

                            # Compatibilidad temporal con configuraciones que sí traen código.
                            if not unidad_codigo:
                                unidad_codigo = (
                                    server.get('unidad_negocio_pk')
                                    or server.get('codigo_unidad')
                                )
                            
                            if unidad_codigo:
                                fecha_op = get_fecha_operacion(unidad_codigo)
                            else:
                                # Fallback: usar fecha actual de México
                                import pytz
                                mexico_tz = pytz.timezone('America/Mexico_City')
                                fecha_op = datetime.now(mexico_tz).date()
                            
                            # Leer de Comercial_Ventas_Dia_Abiertas_v2
                            ventas_dia_snapshot = get_ventas_dia_abiertas(fecha_op, [unidad_codigo] if unidad_codigo else None)
                            
                            # Buscar este servidor en los datos usando múltiples criterios
                            servidor_data = None
                            server_name_lower = server.get('name', '').lower().strip()
                            for vd in ventas_dia_snapshot:
                                # Criterio 1: Match por server_id exacto
                                if vd.get('server_id') == server['id']:
                                    servidor_data = vd
                                    break
                                # Criterio 2: Match por unidad_negocio_pk
                                if unidad_codigo and vd.get('unidad_negocio_pk') == unidad_codigo:
                                    servidor_data = vd
                                    break
                                # Criterio 3: Match por nombre de unidad (normalizado)
                                vd_nombre = (vd.get('unidad_negocio_nombre') or '').lower().strip()
                                if vd_nombre and server_name_lower and (
                                    vd_nombre == server_name_lower or
                                    vd_nombre in server_name_lower or
                                    server_name_lower in vd_nombre
                                ):
                                    servidor_data = vd
                                    break
                            
                            # Antes de agregar KPIs, usar exactamente el mismo conjunto
                            # atomico del Detalle de Ventas cuando exista. Esto evita que
                            # Ejecutivo y Comercial diverjan por agregados distintos.
                            try:
                                from modules.comercial_analytics.repository_tickets import (
                                    summarize_current_day_tickets,
                                )
                                if unidad_codigo:
                                    resumen_canonico = summarize_current_day_tickets(
                                        operation_date=str(fecha_op),
                                        unit_code=unidad_codigo,
                                    )
                                    if resumen_canonico.get("cheques", 0) > 0:
                                        servidor_data = {
                                            'total_estimado_dia': resumen_canonico['ventas'],
                                            'ventas_abiertas': resumen_canonico['ventas'],
                                            'ventas_cerradas_dia': 0,
                                            'tickets_abiertos': resumen_canonico['cheques'],
                                            'tickets_cerrados_dia': 0,
                                            'pax_abiertos': resumen_canonico['pax'],
                                            'pax_cerrados_dia': 0,
                                            'snapshot_timestamp': '',
                                            'fecha_operacion': str(fecha_op),
                                            '_source': 'DETALLE_VENTAS_CANONICO',
                                        }
                                        logging.info(
                                            "[CANONICO-HOY] Tablero Ejecutivo %s: "
                                            "ventas=$%s cheques=%s pax=%s",
                                            unidad_codigo,
                                            f"{resumen_canonico['ventas']:,.2f}",
                                            resumen_canonico['cheques'],
                                            resumen_canonico['pax'],
                                        )
                            except Exception as canon_error:
                                logging.warning(
                                    "[CANONICO-HOY] No se pudo usar resumen atomico en Ejecutivo %s: %s. "
                                    "Se conserva Comercial_Ventas_Dia_Abiertas_v2 como fallback.",
                                    server.get('name'),
                                    canon_error,
                                )

                            if servidor_data:
                                # Convertir al formato de KPIs
                                total_estimado = float(servidor_data.get('total_estimado_dia') or 0)
                                ventas_abiertas = float(servidor_data.get('ventas_abiertas') or 0)
                                ventas_cerradas = float(servidor_data.get('ventas_cerradas_dia') or 0)
                                tickets_abiertos = int(servidor_data.get('tickets_abiertos') or 0)
                                pax = int(servidor_data.get('pax_abiertos') or 0) + int(servidor_data.get('pax_cerrados_dia') or 0)
                                
                                kpis = {
                                    'ventas': total_estimado,
                                    'pendiente_cerrar': ventas_abiertas,
                                    'ventas_cerradas': ventas_cerradas,
                                    'tickets_abiertos': tickets_abiertos,
                                    'pax': pax,
                                    'cheques': tickets_abiertos + int(servidor_data.get('tickets_cerrados_dia') or 0),
                                    'ventas_ant': 0,  # No disponible en snapshot de ventas del día
                                    'ventas_año': 0,
                                    'pax_ant': 0,
                                    'pax_año': 0,
                                    'cheques_ant': 0,
                                    'cheques_año': 0,
                                    'proyeccion': total_estimado,  # En ventas del día, proyección = total actual
                                    'snapshot_timestamp': str(servidor_data.get('snapshot_timestamp', '')),
                                    'fecha_operacion': str(servidor_data.get('fecha_operacion', fecha_op)),
                                    'fuente': 'EDARSAHUB_SQL',
                                    '_source': servidor_data.get('_source') or 'Comercial_Ventas_Dia_Abiertas_v2',
                                }
                                logging.info(f"[P0.5-EDARSAHUB] {server['name']}: Ventas del día desde EDARSAHUB SQL = ${total_estimado:,.2f}")
                            else:
                                # No hay datos para este servidor en Ventas del Día
                                logging.warning(f"[P0.5-EDARSAHUB] {server['name']}: Sin datos en Comercial_Ventas_Dia_Abiertas_v2")
                                kpis = {
                                    'ventas': 0,
                                    'pendiente_cerrar': 0,
                                    'pax': 0,
                                    'cheques': 0,
                                    'ventas_ant': 0,
                                    'ventas_año': 0,
                                    'pax_ant': 0,
                                    'pax_año': 0,
                                    'cheques_ant': 0,
                                    'cheques_año': 0,
                                    'proyeccion': 0,
                                    '_warning': 'Sin datos sincronizados',
                                    '_source': 'EMPTY',
                                }
                        else:
                            # Modo HUB: usar la función existente
                            kpis = get_kpis_softrestaurant(server, fecha_ini, fecha_fin, fecha_ini_ant, fecha_fin_ant,
                                                           fecha_ini_año_ant, fecha_fin_año_ant, dias_transcurridos, dias_mes, solo_ventas_dia)
                    except Exception as sr_error:
                        logging.warning(f"[BLINDAJE] Error SoftRestaurant {server['name']}: {sr_error}")
                        sr_error_captured = sr_error
                        kpis = None
                    
                    # =================================================================
                    # FASE P0.5: NO guardar estado de conexión para EDARSAHUB SQL
                    # La consulta no es a servidor local, es a EDARSAHUB.
                    # =================================================================
                    # (Eliminada la lógica de circuit breaker para modo LIVE-C)
                else:
                    # Este bloque ya no se ejecuta (should_try siempre True para EDARSAHUB)
                    logging.info(f"[FASE P0] Servidor {server['name']} offline - usando caché (tipo: {data_type})")
                
                # ================================================================
                # P0: CONSTRUIR RESPUESTA CON ESTRUCTURA ESTÁNDAR
                # ================================================================
                if kpis and not kpis.get('error'):
                    # CASO A: Consulta exitosa desde EDARSAHUB SQL
                    # FASE P0.5: Tanto HUB como VENTAS_DIA leen de EDARSAHUB SQL
                    source_period = "EDARSAHUB_SQL"
                    source_live = "EDARSAHUB_SQL" if data_type in ["HUB", "EDARSAHUB_VENTAS_DIA"] else "SQL"
                    
                    logging.info(f"[P0-LOG] tablero_real_source_success: server={server['name']}, ventas={kpis.get('ventas', 0)}, source={source_period}, data_type={data_type}")
                    
                    unit_response = build_unit_response(
                        server=server,
                        kpis=kpis,
                        data_status=DataStatus.DATA_OK,
                        live_status=LiveStatus.LIVE_NOT_APPLICABLE,  # P0.5: No hay LIVE, solo EDARSAHUB
                        cache_status=CacheStatus.NOT_USED,
                        source_used=SourceUsed.REAL_SOURCE,
                        source_real_attempted=True,
                        source_real_status=SourceRealStatus.SUCCESS,
                        source_period=source_period,
                        source_live=source_live,
                        data_type=data_type,  # P0: Campo auditoría obligatorio
                    )
                    resultados.append(unit_response)
                    
                    # Guardar en caché (solo si NO es ventas del día)
                    if not solo_ventas_dia:
                        await save_kpis_cache(server['id'], periodo_key, kpis)
                    
                    # Acumular totales
                    for k in ["ventas", "ventas_ant", "ventas_año", "pax", "pax_ant", "pax_año", 
                              "cheques", "cheques_ant", "cheques_año", "proyeccion"]:
                        totales[k] += kpis.get(k, 0)
                    
                    # Acumular pendiente por cerrar (solo ventas del día)
                    if solo_ventas_dia:
                        totales["pendiente_cerrar"] += kpis.get("pendiente_cerrar", 0)
                        totales["tickets_abiertos"] += kpis.get("tickets_abiertos", 0)
                        
                elif kpis and kpis.get('error'):
                    # CASO E: Error específico devuelto por el servicio (query error, etc.)
                    error_code = kpis.get('error', 'UNKNOWN_ERROR')
                    error_mensaje = kpis.get('mensaje', 'Error desconocido')
                    logging.warning(f"[P0-LOG] tablero_real_source_query_error: server={server['name']}, error={error_code}")
                    
                    # P0 REGLA: NO usar caché si hay error de query/mapping/permisos
                    unit_response = build_unit_response(
                        server=server,
                        kpis=None,  # NO incluir KPIs por error de query
                        data_status=DataStatus.DATA_ERROR,
                        live_status=LiveStatus.LIVE_CONNECTED,  # Conectado pero error de query
                        cache_status=CacheStatus.NOT_USED,
                        source_used=SourceUsed.NONE,
                        source_real_attempted=True,
                        source_real_status=SourceRealStatus.QUERY_ERROR,
                        source_period="NONE",
                        source_live="ERROR",
                        data_type=data_type,  # P0: Campo auditoría obligatorio
                        error_code=error_code,
                        error_message=error_mensaje,
                    )
                    resultados.append(unit_response)
                    
                elif sr_error_captured:
                    # CASO con excepción capturada - determinar tipo de error
                    live_status, source_real_status = classify_connection_error(sr_error_captured, server)
                    logging.warning(f"[P0-LOG] tablero_real_source_connection_error: server={server['name']}, live_status={live_status}")
                    
                    if solo_ventas_dia:
                        # =================================================================
                        # BUG-ARQUITECTONICO FIX: Fallback a EDARSAHUB para Ventas del Día
                        # REGLA: Nunca mostrar "Fuente no disponible" si hay snapshot válido
                        # =================================================================
                        snapshot = get_ventas_dia_snapshot_from_edarsahub(server['id'])
                        
                        if snapshot.get('exists'):
                            # SNAPSHOT ENCONTRADO: Usar datos de EDARSAHUB
                            estado_dato = snapshot.get('estado_dato', 'DESACTUALIZADO')
                            minutos = snapshot.get('minutos_desde_sync', 0)
                            
                            # Construir KPIs desde el snapshot
                            kpis_snapshot = {
                                'ventas': snapshot.get('ventas', 0),
                                'pax': snapshot.get('pax', 0),
                                'cheques': snapshot.get('cheques', 0),
                                'ticket_promedio': snapshot.get('ticket_promedio', 0),
                                'pendiente_cerrar': snapshot.get('ventas', 0),  # Ventas abiertas = pendiente
                                'tickets_abiertos': snapshot.get('cheques', 0),
                                # Comparativos no disponibles en snapshot
                                'ventas_ant': 0,
                                'ventas_año': 0,
                                'pax_ant': 0,
                                'pax_año': 0,
                                'cheques_ant': 0,
                                'cheques_año': 0,
                                'proyeccion': 0,
                            }
                            
                            # Determinar mensaje según frescura
                            if estado_dato == 'VIGENTE':
                                cache_warning = f"Último dato sincronizado hace {minutos} min"
                                data_status_val = DataStatus.DATA_FROM_CACHE  # Reusamos el status
                            elif estado_dato == 'DESACTUALIZADO':
                                cache_warning = f"Última sincronización: hace {minutos} min (desactualizado)"
                                data_status_val = DataStatus.DATA_FROM_CACHE
                            else:
                                cache_warning = f"Última sincronización fallida, mostrando último dato válido ({minutos} min)"
                                data_status_val = DataStatus.DATA_FROM_CACHE
                            
                            logging.info(f"[EDARSAHUB-FALLBACK] Usando snapshot para {server['name']}: ventas=${kpis_snapshot['ventas']:,.2f}, estado={estado_dato}")
                            
                            unit_response = build_unit_response(
                                server=server,
                                kpis=kpis_snapshot,
                                data_status=data_status_val,
                                live_status=live_status,
                                cache_status=CacheStatus.USED_CONNECTION_FALLBACK,
                                source_used=SourceUsed.CACHE,  # Semánticamente es EDARSAHUB snapshot
                                source_real_attempted=True,
                                source_real_status=source_real_status,
                                source_period="EDARSAHUB_SNAPSHOT",
                                source_live="NOT_AVAILABLE",
                                data_type=data_type,  # P0: Campo auditoría obligatorio
                                cache_warning=cache_warning,
                            )
                            resultados.append(unit_response)
                            
                            # Acumular totales del snapshot
                            totales["ventas"] += kpis_snapshot.get('ventas', 0)
                            totales["pax"] += kpis_snapshot.get('pax', 0)
                            totales["cheques"] += kpis_snapshot.get('cheques', 0)
                            totales["pendiente_cerrar"] += kpis_snapshot.get('pendiente_cerrar', 0)
                            totales["tickets_abiertos"] += kpis_snapshot.get('tickets_abiertos', 0)
                        else:
                            # SIN SNAPSHOT: Mostrar mensaje específico (no genérico)
                            estado_sin_datos = snapshot.get('estado_dato', 'SIN_DATOS_HOY')
                            logging.warning(f"[EDARSAHUB-FALLBACK] Sin snapshot para {server['name']}: estado={estado_sin_datos}")
                            
                            unit_response = build_unit_response(
                                server=server,
                                kpis=None,
                                data_status=DataStatus.NO_DATA_CONFIRMED,
                                live_status=live_status,
                                cache_status=CacheStatus.MISSING,
                                source_used=SourceUsed.NONE,
                                source_real_attempted=True,
                                source_real_status=source_real_status,
                                source_period="NONE",
                                source_live="NOT_AVAILABLE",
                                data_type=data_type,  # P0: Campo auditoría obligatorio
                                error_code="NO_SNAPSHOT",
                                error_message="Sin datos del día en EDARSAHUB",
                            )
                            resultados.append(unit_response)
                    else:
                        # =================================================================
                        # FIX CIRCUIT BREAKER HUB (2026-05-17):
                        # Para modo HUB, NO usar caché MongoDB como fallback.
                        # Si EDARSAHUB SQL falla, reportar error SQL directamente.
                        # MongoDB NO debe ser fuente productiva de datos.
                        # =================================================================
                        if data_type == "HUB":
                            # HUB: Reportar error SQL, NO usar caché MongoDB
                            logging.warning(f"[HUB-EDARSAHUB-ERROR] {server['name']}: Error leyendo EDARSAHUB SQL - NO hay fallback MongoDB")
                            
                            unit_response = build_unit_response(
                                server=server,
                                kpis=None,
                                data_status=DataStatus.DATA_ERROR,
                                live_status=LiveStatus.LIVE_NOT_APPLICABLE,
                                cache_status=CacheStatus.NOT_USED,
                                source_used=SourceUsed.NONE,
                                source_real_attempted=True,
                                source_real_status=source_real_status,
                                source_period="EDARSAHUB_SQL_ERROR",
                                source_live="NOT_APPLICABLE",
                                error_code="EDARSAHUB_SQL_ERROR",
                                error_message=f"Error consultando EDARSAHUB SQL: {str(sr_error_captured)[:100]}",
                            )
                            resultados.append(unit_response)
                        else:
                            # LIVE-C: Mantener fallback a caché MongoDB (conexión real fallida)
                            cached = await get_cached_kpis(server['id'], periodo_key)
                            if cached and cached.get('kpis'):
                                kpis_cached = cached['kpis']
                                logging.info(f"[P0-LOG] tablero_cache_used_connection_fallback: server={server['name']}")
                                
                                unit_response = build_unit_response(
                                    server=server,
                                    kpis=kpis_cached,
                                    data_status=DataStatus.DATA_FROM_CACHE,
                                    live_status=live_status,
                                    cache_status=CacheStatus.USED_CONNECTION_FALLBACK,
                                    source_used=SourceUsed.CACHE,
                                    source_real_attempted=True,
                                    source_real_status=source_real_status,
                                    source_period="CACHE_VALIDATED",
                                    source_live="NOT_USED",
                                    cache_warning=f"Mostrando último dato disponible (cache: {cached.get('updated_at', 'N/A')})",
                                )
                                resultados.append(unit_response)
                                
                                # Acumular totales del caché
                                for k in ["ventas", "ventas_ant", "ventas_año", "pax", "pax_ant", "pax_año", 
                                          "cheques", "cheques_ant", "cheques_año", "proyeccion"]:
                                    totales[k] += kpis_cached.get(k, 0)
                            else:
                                # Sin caché disponible
                                unit_response = build_unit_response(
                                    server=server,
                                    kpis=None,
                                    data_status=DataStatus.DATA_ERROR,
                                    live_status=live_status,
                                    cache_status=CacheStatus.MISSING,
                                    source_used=SourceUsed.NONE,
                                    source_real_attempted=True,
                                    source_real_status=source_real_status,
                                    source_period="NONE",
                                    source_live="ERROR",
                                    error_code="NO_CACHE",
                                    error_message="Conexión no disponible y sin datos en caché",
                                )
                                resultados.append(unit_response)
                            
                elif not should_try:
                    # CASO: No se intentó conexión (servidor marcado como offline)
                    logging.info(f"[P0-LOG] tablero_cache_lookup: server={server['name']}, reason=server_offline")
                    
                    cached = await get_cached_kpis(server['id'], periodo_key)
                    if cached and cached.get('kpis'):
                        kpis_cached = cached['kpis']
                        
                        unit_response = build_unit_response(
                            server=server,
                            kpis=kpis_cached,
                            data_status=DataStatus.DATA_FROM_CACHE,
                            live_status=LiveStatus.LIVE_UNREACHABLE_REAL,
                            cache_status=CacheStatus.USED_CONNECTION_FALLBACK,
                            source_used=SourceUsed.CACHE,
                            source_real_attempted=False,
                            source_real_status=SourceRealStatus.CONNECTION_ERROR,
                            source_period="CACHE_VALIDATED",
                            source_live="NOT_USED",
                            cache_warning=f"Servidor marcado offline - usando caché ({cached.get('updated_at', 'N/A')})",
                        )
                        resultados.append(unit_response)
                        
                        for k in ["ventas", "ventas_ant", "ventas_año", "pax", "pax_ant", "pax_año", 
                                  "cheques", "cheques_ant", "cheques_año", "proyeccion"]:
                            totales[k] += kpis_cached.get(k, 0)
                    else:
                        unit_response = build_unit_response(
                            server=server,
                            kpis=None,
                            data_status=DataStatus.NO_DATA_CONFIRMED,
                            live_status=LiveStatus.LIVE_UNREACHABLE_REAL,
                            cache_status=CacheStatus.MISSING,
                            source_used=SourceUsed.NONE,
                            source_real_attempted=False,
                            source_real_status=SourceRealStatus.CONNECTION_ERROR,
                            source_period="NONE",
                            source_live="NOT_USED",
                            error_code="NO_DATA",
                            error_message="Sin datos disponibles - servidor offline y sin caché",
                        )
                        resultados.append(unit_response)
                else:
                    # CASO: kpis es None sin excepción (conexión fallida silenciosa)
                    logging.warning(f"[P0-LOG] tablero_real_source_connection_error: server={server['name']}, silent_fail=True")
                    
                    if solo_ventas_dia:
                        # =================================================================
                        # BUG-ARQUITECTONICO FIX: Fallback a EDARSAHUB (caso silent fail)
                        # =================================================================
                        snapshot = get_ventas_dia_snapshot_from_edarsahub(server['id'])
                        
                        if snapshot.get('exists'):
                            estado_dato = snapshot.get('estado_dato', 'DESACTUALIZADO')
                            minutos = snapshot.get('minutos_desde_sync', 0)
                            
                            kpis_snapshot = {
                                'ventas': snapshot.get('ventas', 0),
                                'pax': snapshot.get('pax', 0),
                                'cheques': snapshot.get('cheques', 0),
                                'ticket_promedio': snapshot.get('ticket_promedio', 0),
                                'pendiente_cerrar': snapshot.get('ventas', 0),
                                'tickets_abiertos': snapshot.get('cheques', 0),
                                'ventas_ant': 0, 'ventas_año': 0,
                                'pax_ant': 0, 'pax_año': 0,
                                'cheques_ant': 0, 'cheques_año': 0,
                                'proyeccion': 0,
                            }
                            
                            if estado_dato == 'VIGENTE':
                                cache_warning = f"Último dato sincronizado hace {minutos} min"
                            else:
                                cache_warning = f"Última sincronización: hace {minutos} min (desactualizado)"
                            
                            logging.info(f"[EDARSAHUB-FALLBACK] Usando snapshot (silent) para {server['name']}: ventas=${kpis_snapshot['ventas']:,.2f}")
                            
                            unit_response = build_unit_response(
                                server=server,
                                kpis=kpis_snapshot,
                                data_status=DataStatus.DATA_FROM_CACHE,
                                live_status=LiveStatus.LIVE_UNREACHABLE_PREVIEW_ENV,
                                cache_status=CacheStatus.USED_CONNECTION_FALLBACK,
                                source_used=SourceUsed.CACHE,
                                source_real_attempted=True,
                                source_real_status=SourceRealStatus.CONNECTION_ERROR,
                                source_period="EDARSAHUB_SNAPSHOT",
                                source_live="NOT_AVAILABLE",
                                cache_warning=cache_warning,
                            )
                            resultados.append(unit_response)
                            
                            totales["ventas"] += kpis_snapshot.get('ventas', 0)
                            totales["pax"] += kpis_snapshot.get('pax', 0)
                            totales["cheques"] += kpis_snapshot.get('cheques', 0)
                            totales["pendiente_cerrar"] += kpis_snapshot.get('pendiente_cerrar', 0)
                            totales["tickets_abiertos"] += kpis_snapshot.get('tickets_abiertos', 0)
                        else:
                            unit_response = build_unit_response(
                                server=server,
                                kpis=None,
                                data_status=DataStatus.NO_DATA_CONFIRMED,
                                live_status=LiveStatus.LIVE_UNREACHABLE_PREVIEW_ENV,
                                cache_status=CacheStatus.MISSING,
                                source_used=SourceUsed.NONE,
                                source_real_attempted=True,
                                source_real_status=SourceRealStatus.CONNECTION_ERROR,
                                source_period="NONE",
                                source_live="NOT_AVAILABLE",
                                error_code="NO_SNAPSHOT",
                                error_message="Sin datos del día en EDARSAHUB",
                            )
                            resultados.append(unit_response)
                    else:
                        # HUB: Intentar caché
                        cached = await get_cached_kpis(server['id'], periodo_key)
                        if cached and cached.get('kpis'):
                            kpis_cached = cached['kpis']
                            
                            unit_response = build_unit_response(
                                server=server,
                                kpis=kpis_cached,
                                data_status=DataStatus.DATA_FROM_CACHE,
                                live_status=LiveStatus.LIVE_UNREACHABLE_PREVIEW_ENV,
                                cache_status=CacheStatus.USED_CONNECTION_FALLBACK,
                                source_used=SourceUsed.CACHE,
                                source_real_attempted=True,
                                source_real_status=SourceRealStatus.CONNECTION_ERROR,
                                source_period="CACHE_VALIDATED",
                                source_live="NOT_USED",
                                cache_warning=f"Usando caché - conexión no disponible ({cached.get('updated_at', 'N/A')})",
                            )
                            resultados.append(unit_response)
                            
                            for k in ["ventas", "ventas_ant", "ventas_año", "pax", "pax_ant", "pax_año", 
                                      "cheques", "cheques_ant", "cheques_año", "proyeccion"]:
                                totales[k] += kpis_cached.get(k, 0)
                        else:
                            unit_response = build_unit_response(
                                server=server,
                                kpis=None,
                                data_status=DataStatus.NO_DATA_CONFIRMED,
                                live_status=LiveStatus.LIVE_UNREACHABLE_PREVIEW_ENV,
                                cache_status=CacheStatus.MISSING,
                                source_used=SourceUsed.NONE,
                                source_real_attempted=True,
                                source_real_status=SourceRealStatus.CONNECTION_ERROR,
                                source_period="NONE",
                                source_live="NOT_USED",
                                error_code="NO_CACHE",
                                error_message="Sin datos disponibles - fuente caída y sin histórico",
                            )
                            resultados.append(unit_response)
            
            # FASE 3A.2: Migrado a helper centralizado
            elif is_mpro_system(server.get('system_type')):
                # =================================================================
                # FASE P0.5 MPRO: Ventas del Día lee EDARSAHUB SQL (NO API_LOCAL)
                # =================================================================
                logging.info(f"Procesando servidor MPRO: {server['name']}")
                
                if data_type == "EDARSAHUB_VENTAS_DIA":
                    # MPRO Ventas del Día: Leer de EDARSAHUB SQL (NO API_LOCAL)
                    try:
                        from core.utils.operational_window import get_fecha_operacion
                        
                        server_name_upper = (server.get('name', '') or '').upper()
                        
                        # Mapeo canónico servidor → unidad_negocio_pk
                        if UnidadesService.resolver_codigo('ORIGEN') or 'ORIGEN' in server_name_upper:
                            unidad_codigo_mpro = UnidadesService.resolver_codigo('ORIGEN') or 'ORIGEN'
                        elif 'QRO' in server_name_upper or 'QUERETARO' in server_name_upper:
                            unidad_codigo_mpro = UnidadesService.resolver_codigo('130QRO') or '130QRO'
                        else:
                            unidad_codigo_mpro = server.get('unidad_negocio_pk') or server_name_upper.replace(' LOCAL', '').strip()
                        
                        try:
                            fecha_op = get_fecha_operacion(unidad_codigo_mpro)
                        except Exception:
                            import pytz
                            mexico_tz = pytz.timezone('America/Mexico_City')
                            fecha_op = datetime.now(mexico_tz).date()
                        
                        ventas_dia_snapshot = get_ventas_dia_abiertas(fecha_op, [unidad_codigo_mpro])
                        
                        # Buscar por múltiples criterios: ID, código o nombre
                        unidad_data = None
                        server_name_lower = server.get('name', '').lower().strip()
                        for vd in ventas_dia_snapshot:
                            vd_id = vd.get('unidad_negocio_pk', '')
                            vd_nombre = (vd.get('unidad_negocio_nombre') or '').lower().strip()
                            
                            # Criterio 1: Match exacto por ID
                            if vd_id == unidad_codigo_mpro:
                                unidad_data = vd
                                break
                            # Criterio 2: Match por nombre normalizado
                            if vd_nombre and server_name_lower and (
                                vd_nombre == server_name_lower or
                                vd_nombre in server_name_lower or
                                server_name_lower in vd_nombre or
                                vd_id.lower() in server_name_lower
                            ):
                                unidad_data = vd
                                break
                        
                        if unidad_data:
                            total_estimado = float(unidad_data.get('total_estimado_dia') or 0)
                            ventas_abiertas = float(unidad_data.get('ventas_abiertas') or 0)
                            tickets_abiertos = int(unidad_data.get('tickets_abiertos') or 0)
                            pax = int(unidad_data.get('pax_abiertos') or 0) + int(unidad_data.get('pax_cerrados_dia') or 0)
                            
                            kpis_mpro = {
                                'ventas': total_estimado, 'pendiente_cerrar': ventas_abiertas,
                                'pax': pax, 'cheques': tickets_abiertos,
                                'ventas_ant': 0, 'ventas_año': 0, 'pax_ant': 0, 'pax_año': 0,
                                'cheques_ant': 0, 'cheques_año': 0, 'proyeccion': total_estimado,
                                'unidad': unidad_codigo_mpro, 'fuente': 'EDARSAHUB_SQL',
                            }
                            
                            logging.info(f"[P0.5-MPRO] {server['name']}: EDARSAHUB SQL = ${total_estimado:,.2f}")
                            
                            unit_response = build_unit_response(
                                server=server, kpis=kpis_mpro,
                                data_status=DataStatus.DATA_OK,
                                live_status=LiveStatus.LIVE_NOT_APPLICABLE,
                                cache_status=CacheStatus.NOT_USED,
                                source_used=SourceUsed.REAL_SOURCE,
                                source_real_attempted=True,
                                source_real_status=SourceRealStatus.SUCCESS,
                                source_period="EDARSAHUB_SQL",
                                source_live="EDARSAHUB_SQL",
                                sucursal=unidad_codigo_mpro,
                            )
                            resultados.append(unit_response)
                            
                            for k in ["ventas", "ventas_ant", "ventas_año", "pax", "pax_ant", "pax_año", 
                                      "cheques", "cheques_ant", "cheques_año", "proyeccion"]:
                                totales[k] += kpis_mpro.get(k, 0)
                            totales["pendiente_cerrar"] += kpis_mpro.get("pendiente_cerrar", 0)
                        else:
                            logging.warning(f"[P0.5-MPRO] {server['name']}: Sin datos en EDARSAHUB")
                            unit_response = build_unit_response(
                                server=server, kpis={'ventas': 0, 'pax': 0, 'cheques': 0},
                                data_status=DataStatus.NO_DATA_CONFIRMED,
                                live_status=LiveStatus.LIVE_NOT_APPLICABLE,
                                cache_status=CacheStatus.MISSING,
                                source_used=SourceUsed.NONE,
                                source_real_attempted=True,
                                source_real_status=SourceRealStatus.SUCCESS,
                                source_period="EDARSAHUB_SQL",
                                source_live="EDARSAHUB_SQL",
                                sucursal=unidad_codigo_mpro,
                            )
                            resultados.append(unit_response)
                            
                    except Exception as mpro_error:
                        logging.error(f"[P0.5-MPRO] Error: {mpro_error}")
                        unit_response = build_unit_response(
                            server=server, kpis=None,
                            data_status=DataStatus.ERROR,
                            live_status=LiveStatus.LIVE_NOT_APPLICABLE,
                            cache_status=CacheStatus.MISSING,
                            source_used=SourceUsed.NONE,
                            source_real_attempted=True,
                            source_real_status=SourceRealStatus.QUERY_ERROR,
                            source_period="EDARSAHUB_SQL",
                            source_live="EDARSAHUB_SQL",
                            error_code="MPRO_EDARSAHUB_ERROR",
                            error_message=str(mpro_error)[:100],
                        )
                        resultados.append(unit_response)
                else:
                    # MPRO modo HUB: leer exclusivamente desde EDARSAHUB SQL canonico.
                    # No API local, no SQL directo a MPRO, no cache legacy, no PAX inventado.
                    try:
                        periodo_ini_dt = datetime.strptime(fecha_ini, "%Y-%m-%d").date()
                        periodo_fin_dt = datetime.strptime(fecha_fin, "%Y-%m-%d").date()
                        periodo_ant_ini_dt = datetime.strptime(fecha_ini_ant, "%Y-%m-%d").date()
                        periodo_ant_fin_dt = datetime.strptime(fecha_fin_ant, "%Y-%m-%d").date()
                        periodo_anio_ini_dt = datetime.strptime(fecha_ini_año_ant, "%Y-%m-%d").date()
                        periodo_anio_fin_dt = datetime.strptime(fecha_fin_año_ant, "%Y-%m-%d").date()

                        server_id_actual = str(server.get('id') or '')

                        def _filtrar_server(rows):
                            return [
                                row for row in rows
                                if str(row.get('server_id') or '') == server_id_actual
                            ]

                        def _agrupar_por_unidad(rows):
                            agrupado = {}
                            for row in rows:
                                unidad_pk = str(
                                    row.get('unidad_negocio_pk')
                                    or row.get('unidad_negocio_id')
                                    or row.get('unidad_negocio_nombre')
                                    or 'unknown'
                                )
                                item = agrupado.setdefault(unidad_pk, {
                                    'unidad_negocio_pk': unidad_pk,
                                    'unidad_negocio_codigo': row.get('unidad_negocio_id') or unidad_pk,
                                    'unidad_negocio_nombre': row.get('unidad_negocio_nombre') or unidad_pk,
                                    'unidad': row.get('unidad_negocio_nombre') or unidad_pk,
                                    'sistema_origen': row.get('sistema_origen') or 'MPRO',
                                    'ventas': 0.0,
                                    'pax': 0,
                                    'cheques': 0,
                                    '_rows': 0,
                                })
                                item['ventas'] += float(row.get('ventas_total') or 0)
                                item['pax'] += int(row.get('pax_total') or 0)
                                item['cheques'] += int(row.get('tickets_total') or 0)
                                item['_rows'] += 1
                            return agrupado

                        rows_actual = _filtrar_server(get_kpis_diarios(periodo_ini_dt, periodo_fin_dt, None))
                        rows_ant = _filtrar_server(get_kpis_diarios(periodo_ant_ini_dt, periodo_ant_fin_dt, None))
                        rows_anio = _filtrar_server(get_kpis_diarios(periodo_anio_ini_dt, periodo_anio_fin_dt, None))

                        actual_por_unidad = _agrupar_por_unidad(rows_actual)
                        ant_por_unidad = _agrupar_por_unidad(rows_ant)
                        anio_por_unidad = _agrupar_por_unidad(rows_anio)

                        unidades_keys = sorted(
                            set(actual_por_unidad.keys())
                            | set(ant_por_unidad.keys())
                            | set(anio_por_unidad.keys())
                        )

                        unidades_canonicas = []
                        for unidad_key in unidades_keys:
                            actual = actual_por_unidad.get(unidad_key, {})
                            ant = ant_por_unidad.get(unidad_key, {})
                            anio_ref = anio_por_unidad.get(unidad_key, {})
                            base = actual or ant or anio_ref

                            ventas = float(actual.get('ventas') or 0)
                            cheques = int(actual.get('cheques') or 0)
                            pax = int(actual.get('pax') or 0)

                            kpis_mpro = {
                                'unidad': base.get('unidad') or unidad_key,
                                'unidad_negocio_pk': base.get('unidad_negocio_pk') or unidad_key,
                                'unidad_negocio_codigo': base.get('unidad_negocio_codigo') or unidad_key,
                                'unidad_negocio_nombre': base.get('unidad_negocio_nombre') or unidad_key,
                                'ventas': ventas,
                                'ventas_ant': float(ant.get('ventas') or 0),
                                'ventas_año': float(anio_ref.get('ventas') or 0),
                                'pax': pax,
                                'pax_ant': int(ant.get('pax') or 0),
                                'pax_año': int(anio_ref.get('pax') or 0),
                                'cheques': cheques,
                                'cheques_ant': int(ant.get('cheques') or 0),
                                'cheques_año': int(anio_ref.get('cheques') or 0),
                                'ticket_prom': round(ventas / cheques, 2) if cheques > 0 else 0,
                                'cheque_prom': round(ventas / cheques, 2) if cheques > 0 else 0,
                                'pax_prom': round(pax / cheques, 2) if cheques > 0 else 0,
                                'proyeccion': round((ventas / dias_transcurridos) * dias_mes, 2) if dias_transcurridos > 0 else ventas,
                                'origen': 'EDARSAHUB_SQL',
                                'fuente': 'EDARSAHUB_SQL',
                                '_rows_actual': int(actual.get('_rows') or 0),
                            }
                            unidades_canonicas.append(kpis_mpro)

                        unidades_canonicas = await filtrar_unidades_por_visibilidad(unidades_canonicas, server['id'])
                        logging.info(f"[MPRO-CANONICO] {server['name']}: {len(unidades_canonicas)} unidades desde EDARSAHUB SQL")

                        if not unidades_canonicas:
                            unit_response = build_unit_response(
                                server=server,
                                kpis={'ventas': 0, 'pax': 0, 'cheques': 0},
                                data_status=DataStatus.NO_DATA_CONFIRMED,
                                live_status=LiveStatus.LIVE_NOT_APPLICABLE,
                                cache_status=CacheStatus.MISSING,
                                source_used=SourceUsed.NONE,
                                source_real_attempted=True,
                                source_real_status=SourceRealStatus.SUCCESS,
                                source_period="EDARSAHUB_SQL",
                                source_live="EDARSAHUB_SQL",
                                sucursal=server.get('name', 'MPRO'),
                            )
                            resultados.append(unit_response)
                        else:
                            for unidad in unidades_canonicas:
                                tiene_dato_actual = unidad.get('_rows_actual', 0) > 0

                                unit_response = build_unit_response(
                                    server=server,
                                    kpis=unidad,
                                    data_status=DataStatus.DATA_OK if tiene_dato_actual else DataStatus.NO_DATA_CONFIRMED,
                                    live_status=LiveStatus.LIVE_NOT_APPLICABLE,
                                    cache_status=CacheStatus.NOT_USED,
                                    source_used=SourceUsed.REAL_SOURCE if tiene_dato_actual else SourceUsed.NONE,
                                    source_real_attempted=True,
                                    source_real_status=SourceRealStatus.SUCCESS,
                                    source_period="EDARSAHUB_SQL",
                                    source_live="EDARSAHUB_SQL",
                                    sucursal=unidad.get('unidad', 'MPRO'),
                                )
                                resultados.append(unit_response)

                                for k in ["ventas", "ventas_ant", "ventas_año", "pax", "pax_ant", "pax_año",
                                          "cheques", "cheques_ant", "cheques_año", "proyeccion"]:
                                    totales[k] += unidad.get(k, 0) or 0

                    except Exception as mpro_error:
                        logging.error(f"[MPRO-CANONICO] Error EDARSAHUB SQL: {server['name']}: {mpro_error}")
                        unit_response = build_unit_response(
                            server=server,
                            kpis=None,
                            data_status=DataStatus.DATA_ERROR,
                            live_status=LiveStatus.LIVE_NOT_APPLICABLE,
                            cache_status=CacheStatus.MISSING,
                            source_used=SourceUsed.NONE,
                            source_real_attempted=True,
                            source_real_status=SourceRealStatus.QUERY_ERROR,
                            source_period="EDARSAHUB_SQL",
                            source_live="EDARSAHUB_SQL",
                            error_code="MPRO_EDARSAHUB_SQL_ERROR",
                            error_message=str(mpro_error)[:100],
                        )
                        resultados.append(unit_response)
        except Exception as server_error:
            # =========================================================================
            # BLINDAJE NIVEL 2: Captura de error por servidor individual
            # =========================================================================
            logging.error(f"[P0-LOG] tablero_server_error: server={server.get('name', 'UNKNOWN')}, error={server_error}")
            
            # P0: Construir respuesta con estructura estándar
            live_status, source_real_status = classify_connection_error(server_error, server)
            
            unit_response = build_unit_response(
                server=server,
                kpis=None,  # NO incluir KPIs para evitar ceros falsos
                data_status=DataStatus.DATA_ERROR,
                live_status=live_status,
                cache_status=CacheStatus.NOT_USED,
                source_used=SourceUsed.NONE,
                source_real_attempted=True,
                source_real_status=source_real_status,
                source_period="NONE",
                source_live="ERROR",
                error_code="SERVER_ERROR",
                error_message=f"Error temporal: {str(server_error)[:80]}",
            )
            resultados.append(unit_response)
    
    # Calcular variaciones de totales
    totales["var_vs_mes_ant"] = round(((totales["ventas"] - totales["ventas_ant"]) / totales["ventas_ant"] * 100), 1) if totales["ventas_ant"] > 0 else 0
    totales["var_vs_año_ant"] = round(((totales["ventas"] - totales["ventas_año"]) / totales["ventas_año"] * 100), 1) if totales["ventas_año"] > 0 else 0
    totales["var_pax_mes"] = round(((totales["pax"] - totales["pax_ant"]) / totales["pax_ant"] * 100), 1) if totales["pax_ant"] > 0 else 0
    totales["var_pax_año"] = round(((totales["pax"] - totales["pax_año"]) / totales["pax_año"] * 100), 1) if totales["pax_año"] > 0 else 0
    totales["var_cheques_mes"] = round(((totales["cheques"] - totales["cheques_ant"]) / totales["cheques_ant"] * 100), 1) if totales["cheques_ant"] > 0 else 0
    totales["var_cheques_año"] = round(((totales["cheques"] - totales["cheques_año"]) / totales["cheques_año"] * 100), 1) if totales["cheques_año"] > 0 else 0
    totales["ticket_prom"] = round(totales["ventas"] / totales["cheques"], 2) if totales["cheques"] > 0 else 0
    totales["cheque_prom"] = round(totales["ventas"] / totales["cheques"], 2) if totales["cheques"] > 0 else 0
    
    # Estimar ventas del año anterior MES COMPLETO (proyección proporcional)
    # Si tenemos 7 días de año anterior con X ventas, el mes completo sería X * (días_mes / días_transcurridos)
    ventas_año_completo_estimado = (totales["ventas_año"] / dias_transcurridos * dias_mes) if dias_transcurridos > 0 and totales["ventas_año"] > 0 else 0
    totales["ventas_año_completo"] = round(ventas_año_completo_estimado, 0)
    
    # Proyección vs ventas año anterior MES COMPLETO (no solo los días equivalentes)
    totales["var_proy_vs_año"] = round(((totales["proyeccion"] - ventas_año_completo_estimado) / ventas_año_completo_estimado * 100), 1) if ventas_año_completo_estimado > 0 else 0
    
    # Contar unidades que tenían ventas el año anterior (ventas_año > 0)
    totales["unidades_año_ant"] = sum(1 for u in resultados if (u.get("ventas_año") or 0) > 0)
    
    # =========================================================================
    # P1 FIX (Dic 2025): DEDUPLICACIÓN POR unidad_negocio_codigo
    # REGLA: Cada unidad de negocio canónica debe aparecer UNA SOLA VEZ
    # CASO: LA ESTELAR aparecía 2 veces (caché válido + error de conexión)
    # =========================================================================
    
    # Construir mapa de server_id → codigo para resolver entradas con código vacío
    # FUENTE: EDARSAHUB.Unidades_Negocio (NO MongoDB)
    try:
        unidades_edarsahub = list_unidades_negocio(active_only=True)
        server_to_codigo_map = {}
        for u in unidades_edarsahub:
            sid = u.get('server_id', '')
            suc = u.get('sucursal_origen_id', '')
            codigo = u.get('codigo', '')
            # Para SoftRestaurant: 1 unidad por servidor (sucursal_origen_id es NULL)
            # Para MPRO: usar server_id + sucursal_origen_id (ya corregido en P0)
            if sid and not suc:  # SoftRestaurant
                server_to_codigo_map[sid] = codigo
    except Exception as e:
        logging.warning(f"[P1-DEDUP] Error cargando unidades EDARSAHUB: {e}")
        server_to_codigo_map = {}
    
    # Función para resolver código de deduplicación
    def resolver_codigo_dedup(unidad: Dict) -> str:
        """
        Resuelve el código canónico para deduplicación.
        Prioridad:
        1. unidad_negocio_codigo si existe
        2. Resolver desde EDARSAHUB por server_id (SoftRestaurant)
        3. Fallback defensivo: UNKNOWN:{server_id}
        """
        codigo = unidad.get('unidad_negocio_codigo', '').strip()
        if codigo:
            return codigo
        
        # Intentar resolver por server_id desde EDARSAHUB
        server_id = unidad.get('server_id', '')
        if server_id and server_id in server_to_codigo_map:
            codigo_resuelto = server_to_codigo_map[server_id]
            logging.info(f"[P1-DEDUP] Código resuelto via EDARSAHUB: server_id={server_id[:8]}... → {codigo_resuelto}")
            return codigo_resuelto
        
        # Fallback defensivo (no debería ocurrir si EDARSAHUB está bien configurado)
        logging.warning(f"[P1-DEDUP] No se pudo resolver código para server_id={server_id[:8]}...")
        return f"UNKNOWN:{server_id}" if server_id else "UNKNOWN"
    
    # Prioridad de estados para elegir la mejor entrada
    prioridad_status = {
        DataStatus.DATA_OK: 1,
        DataStatus.DATA_FROM_CACHE: 2,
        DataStatus.NO_DATA_CONFIRMED: 3,
        DataStatus.DATA_ERROR: 4,
    }
    
    # Deduplicar por código canónico
    resultados_dedup = {}
    for unidad in resultados:
        codigo_key = resolver_codigo_dedup(unidad)
        
        if codigo_key not in resultados_dedup:
            resultados_dedup[codigo_key] = unidad
        else:
            # Ya existe: comparar prioridad de data_status
            existente = resultados_dedup[codigo_key]
            prioridad_existente = prioridad_status.get(existente.get('data_status'), 99)
            prioridad_nueva = prioridad_status.get(unidad.get('data_status'), 99)
            
            if prioridad_nueva < prioridad_existente:
                # La nueva entrada tiene mejor estado → reemplazar
                logging.info(f"[P1-DEDUP] Reemplazando entrada: {codigo_key} ({existente.get('data_status')} → {unidad.get('data_status')})")
                resultados_dedup[codigo_key] = unidad
            else:
                # Conservar la existente (mejor o igual prioridad)
                # Opcionalmente guardar warning del error si la perdedora tiene error
                if unidad.get('data_status') == DataStatus.DATA_ERROR and unidad.get('error_message'):
                    logging.info(f"[P1-DEDUP] Descartando entrada duplicada con error: {codigo_key}")
    
    # Reemplazar resultados con lista deduplicada
    resultados_antes = len(resultados)
    resultados = list(resultados_dedup.values())
    if resultados_antes != len(resultados):
        logging.info(f"[P1-DEDUP] Deduplicación aplicada: {resultados_antes} → {len(resultados)} unidades")
    
    # =========================================================================
    # FIN P1 FIX DEDUPLICACIÓN
    # =========================================================================
    
    # =========================================================================
    # P0.H FIX: INCLUIR UNIDADES API_LOCAL DESDE EDARSAHUB SQL
    # Los servidores con tipo_conexion=API_LOCAL no se incluyen en /api/servers
    # pero sus datos SÍ existen en Comercial_Ventas_Dia_Abiertas_v2.
    # Esta sección añade esas unidades al resultado si solo_ventas_dia=True.
    # =========================================================================
    if solo_ventas_dia:
        try:
            # Obtener todos los snapshots del día
            import pytz
            mexico_tz = pytz.timezone('America/Mexico_City')
            fecha_hoy = datetime.now(mexico_tz).date()
            
            all_snapshots = get_ventas_dia_abiertas(fecha_hoy, None)
            
            # IDs de unidades ya incluidas
            unidades_incluidas = set()
            for r in resultados:
                uid = r.get('unidad_negocio_pk') or r.get('server_id')
                if uid:
                    unidades_incluidas.add(uid)
                # También por nombre normalizado
                nombre = (r.get('nombre') or '').upper().strip()
                if nombre:
                    unidades_incluidas.add(nombre)
            
            allowed_servers_lower = {
                str(s).strip().lower() for s in (context.servers_ids or []) if str(s or "").strip()
            }
            allowed_units_lower = {
                str(u).strip().lower() for u in (getattr(context, "unidades_ids", None) or []) if str(u or "").strip()
            }

            # Añadir unidades de SQL que no están incluidas (respetando aislamiento interempresa P0-5)
            for snapshot in all_snapshots:
                uid = snapshot.get('unidad_negocio_pk', '')
                sid = snapshot.get('server_id', '')
                nombre_sql = (snapshot.get('unidad_negocio_nombre') or uid or '').upper().strip()

                if not context.tiene_acceso_global:
                    sid_norm = str(sid or "").strip().lower()
                    uid_norm = str(uid or "").strip().lower()
                    in_server_scope = bool(sid_norm and sid_norm in allowed_servers_lower)
                    in_unit_scope = bool(uid_norm and uid_norm in allowed_units_lower)
                    if not (in_server_scope or in_unit_scope):
                        continue

                # Verificar si ya está incluida
                if uid in unidades_incluidas or sid in unidades_incluidas or nombre_sql in unidades_incluidas:
                    continue
                
                # Verificar que tenga datos válidos (total > 0 o es sync reciente)
                total = float(snapshot.get('total_estimado_dia') or 0)
                
                # Crear entrada para esta unidad desde SQL
                logging.info(f"[P0.H] Añadiendo unidad API_LOCAL desde SQL: {uid} ({nombre_sql}) = ${total:,.2f}")
                
                unit_response = {
                    'unidad_key': f"{uid}:SQL_SNAPSHOT",
                    'unidad_negocio_pk': uid,
                    'unidad_negocio_codigo': uid,
                    'unidad_negocio_nombre': snapshot.get('unidad_negocio_nombre', uid),
                    'server_id': sid,
                    'unidad': uid,
                    'nombre': snapshot.get('unidad_negocio_nombre', uid),
                    'system_type': snapshot.get('sistema_origen', 'MPRO'),
                    'connection_type': 'API_LOCAL',
                    'data_status': DataStatus.DATA_OK if total > 0 else DataStatus.NO_DATA_CONFIRMED,
                    'live_status': LiveStatus.LIVE_NOT_APPLICABLE,
                    'cache_status': CacheStatus.NOT_USED,
                    'source_used': SourceUsed.REAL_SOURCE,
                    'source_real_attempted': True,
                    'source_real_status': SourceRealStatus.SUCCESS,
                    'source_period': 'EDARSAHUB_SQL',
                    'source_live': 'EDARSAHUB_SQL',
                    'last_data_refresh_at': str(snapshot.get('fecha_ultima_actualizacion', '')),
                    'last_live_check_at': None,
                    'status_ttl_seconds': 120,
                    'updated_at': str(snapshot.get('fecha_ultima_actualizacion', '')),
                    'ventas': total,
                    'ventas_ant': 0,
                    'ventas_año': 0,
                    'pax': int(snapshot.get('pax_abiertos') or 0) + int(snapshot.get('pax_cerrados_dia') or 0),
                    'pax_ant': 0,
                    'pax_año': 0,
                    'cheques': int(snapshot.get('tickets_abiertos') or 0) + int(snapshot.get('tickets_cerrados_dia') or 0),
                    'cheques_ant': 0,
                    'cheques_año': 0,
                    'ticket_prom': 0,
                    'proyeccion': total,
                    'var_vs_mes_ant': 0,
                    'var_vs_año_ant': 0,
                    'cache_warning': None,
                    'error_code': None,
                    'error_message': None,
                    'status': 'ok' if total > 0 else 'no_data',
                    'source_status': 'SQL_SNAPSHOT',
                    'config_origin': 'EDARSAHUB_SQL',
                    '_sql_snapshot': True,
                    '_fecha_operacion': str(snapshot.get('fecha_operacion', '')),
                }
                
                resultados.append(unit_response)
                
                # Añadir a totales
                totales['ventas'] += total
                totales['pax'] += unit_response['pax']
                totales['cheques'] += unit_response['cheques']
                totales['proyeccion'] += total
                
        except Exception as sql_err:
            logging.error(f"[P0.H] Error añadiendo unidades API_LOCAL: {sql_err}")
    # =========================================================================
    # FIN P0.H FIX
    # =========================================================================
    
    # ================================================================
    # P0 TAREA 9: CONSOLIDADO SUPERIOR CON ESTADOS SEPARADOS
    # ================================================================
    status_summary = {
        "total_unidades": len(resultados),
        "unidades_data_ok": sum(1 for u in resultados if u.get("data_status") == DataStatus.DATA_OK),
        "unidades_data_cache": sum(1 for u in resultados if u.get("data_status") == DataStatus.DATA_FROM_CACHE),
        "unidades_data_error": sum(1 for u in resultados if u.get("data_status") == DataStatus.DATA_ERROR),
        "unidades_no_data": sum(1 for u in resultados if u.get("data_status") == DataStatus.NO_DATA_CONFIRMED),
        "unidades_live_connected": sum(1 for u in resultados if u.get("live_status") == LiveStatus.LIVE_CONNECTED),
        "unidades_live_unreachable": sum(1 for u in resultados if u.get("live_status") in [
            LiveStatus.LIVE_UNREACHABLE_PREVIEW_ENV, 
            LiveStatus.LIVE_UNREACHABLE_REAL,
            LiveStatus.LIVE_API_UNREACHABLE
        ]),
        "unidades_source_real": sum(1 for u in resultados if u.get("source_used") == SourceUsed.REAL_SOURCE),
        "unidades_source_cache": sum(1 for u in resultados if u.get("source_used") == SourceUsed.CACHE),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    
    # Ordenar unidades de mayor a menor venta
    resultados_ordenados = sorted(resultados, key=lambda x: x.get('ventas') or 0, reverse=True)
    
    # Período para respuesta
    periodo_info = {
        "mes": mes, 
        "anio": anio, 
        "dias_transcurridos": dias_transcurridos, 
        "dias_mes": dias_mes,
        "modo_ventas_dia": solo_ventas_dia
    }
    
    # Si es modo ventas del día, ajustar el período para mostrarlo diferente
    if solo_ventas_dia:
        periodo_info["mes"] = 0
        periodo_info["anio"] = -1
        periodo_info["label"] = "Ventas del Día (sin corte)"
    
    logging.info(f"[P0-LOG] tablero_response_sent: unidades={len(resultados)}, data_ok={status_summary['unidades_data_ok']}, cache={status_summary['unidades_data_cache']}, error={status_summary['unidades_data_error']}")
    
    return {
        "periodo": periodo_info,
        "comparativo_con": {"mes_anterior": f"{mes_ant_ini}-{mes_ant_fin}/{anio_mes_ant}", "año_anterior": f"{mes_min}-{mes_max}/{anio-1}"},
        "unidades": resultados_ordenados,
        "totales": totales,
        "status_summary": status_summary,  # P0 TAREA 9: Resumen de estados
    }


# ============================================================================
# ENDPOINTS MIGRADOS FASE 5B-4A (Abril 2026)
# ============================================================================

@router.get("/comercial/sucursales/{server_id}")
async def obtener_sucursales(
    server_id: str,
    include_hidden: bool = Query(default=False, description="Incluir sucursales ocultas (para admin)"),
    current_user: Dict = Depends(get_current_user)
):
    """
    Obtiene las sucursales/empresas de un servidor.
    
    FASE A-P1 (2026-05-26): MIGRADO A SQL-FIRST
    - Lee de Sistema_Sucursales + Sistema_SucursalServidorMapeo en EDARSAHUB
    - CERO conexiones LIVE a servidores remotos
    - Guard rail removido para este endpoint
    """
    server = await get_server_by_id(server_id)
    if not server:
        raise HTTPException(status_code=404, detail="Servidor no encontrado")
    
    # BLINDAJE RBAC: Validar acceso unificado
    await validate_server_access_rbac(current_user, server_id)
    
    # FASE A-P1: LEER DESDE EDARSAHUB SQL (Sistema_Sucursales + mapeo)
    try:
        # P2-01: Configuración EDARSAHUB centralizada
        from core.config.edarsahub_config import get_edarsahub_sql_config
        cfg = get_edarsahub_sql_config()
        edarsahub_host = cfg.host
        edarsahub_port = cfg.port
        edarsahub_database = cfg.database
        edarsahub_username = cfg.user
        edarsahub_password = cfg.password
        
        # Query para obtener sucursales mapeadas al servidor
        query_sucursales = '''
        SELECT 
            ss.SucursalID as id,
            ss.CodigoSucursal as codigo,
            ss.NombreSucursal as nombre,
            ss.EmpresaID,
            sm.ServidorID,
            sm.SucursalOrigenID
        FROM Sistema_Sucursales ss
        JOIN Sistema_SucursalServidorMapeo sm ON ss.SucursalID = sm.SucursalID
        WHERE CAST(sm.ServidorID AS VARCHAR(50)) = %s
          AND ss.Activo = 1
          AND sm.Activo = 1
        ORDER BY ss.NombreSucursal
        '''
        
        result = execute_sql_query_params(
            edarsahub_host,
            edarsahub_port,
            edarsahub_database,
            edarsahub_username,
            edarsahub_password,
            query_sucursales,
            (str(server_id),)
        ) or []
        
        if result:
            # Hay sucursales mapeadas en SQL
            sucursales = [
                {
                    "id": str(r.get('SucursalOrigenID') or r.get('id') or 'all'),
                    "nombre": r.get('nombre', 'Sin nombre'),
                    "codigo": r.get('codigo'),
                    "empresa_id": r.get('EmpresaID')
                }
                for r in result
            ]
            
            return {
                "servidor": server['name'],
                "system_type": server.get('system_type'),
                "sucursales": sucursales,
                "source_status": "SUCCESS",
                "source_type": "EDARSAHUB_SQL",
                "source_message": f"Datos desde Sistema_Sucursales ({len(sucursales)} sucursales)"
            }
        else:
            # No hay sucursales mapeadas, devolver el servidor como única opción
            return {
                "servidor": server['name'],
                "system_type": server.get('system_type'),
                "sucursales": [{"id": "all", "nombre": server['name']}],
                "source_status": "SUCCESS",
                "source_type": "DEFAULT_SERVER",
                "source_message": "Sin sucursales mapeadas en EDARSAHUB, usando servidor como única opción"
            }
            
    except Exception as e:
        logging.error(f"[SUCURSALES-SQL] Error leyendo de EDARSAHUB: {e}")
        # Fallback: devolver servidor como única opción (NO usar LIVE)
        return {
            "servidor": server['name'],
            "system_type": server.get('system_type'),
            "sucursales": [{"id": "all", "nombre": server['name']}],
            "source_status": "DEGRADED",
            "source_type": "FALLBACK_DEFAULT",
            "source_message": f"Error SQL: {str(e)[:100]}"
        }


@router.get("/comercial/metas/{server_id}")
async def comercial_metas(
    server_id: str, 
    sucursal: str = Query(default=""),
    current_user: Dict = Depends(get_current_user)
):
    """
    Metas de ventas por sucursal/mes.
    
    FASE DDL COMERCIAL: MIGRADO A SQL-FIRST
    Consulta tabla Sync_Metas_Comerciales en EDARSAHUB.
    """
    from modules.comercial.cache_service import (
        SourceStatus, build_envelope_response
    )
    
    server = await get_server_by_id(server_id)
    if not server:
        return build_envelope_response(
            source_status=SourceStatus.ERROR,
            data={"metas": []},
            source_message="Servidor no encontrado"
        )
    
    # BLINDAJE RBAC: Validar acceso unificado
    await validate_server_access_rbac(current_user, server_id)
    
    # SQL-FIRST: Consultar tabla sincronizada
    try:
        import pymssql
        conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10)  # noqa: F821
        cursor = conn.cursor()
        
        now = datetime.now()
        anio = now.year
        mes = now.month
        
        if sucursal:
            cursor.execute("""
                SELECT * FROM Sync_Metas_Comerciales
                WHERE ServerID = %s AND SucursalID = %s AND Anio = %s AND Mes = %s
                ORDER BY SucursalNombre
            """, (server_id, sucursal, anio, mes))
        else:
            cursor.execute("""
                SELECT * FROM Sync_Metas_Comerciales
                WHERE ServerID = %s AND Anio = %s AND Mes = %s
                ORDER BY SucursalNombre
            """, (server_id, anio, mes))
        
        rows = cursor.fetchall()
        cursor.close()
        conn.close()
        
        metas = []
        for row in rows:
            metas.append({
                "sucursal_id": row.get("SucursalID"),
                "sucursal_nombre": row.get("SucursalNombre"),
                "anio": row.get("Anio"),
                "mes": row.get("Mes"),
                "meta_venta_bruta": float(row.get("MetaVentaBruta") or 0),
                "meta_venta_neta": float(row.get("MetaVentaNeta") or 0),
                "venta_bruta_actual": float(row.get("VentaBrutaActual") or 0),
                "venta_neta_actual": float(row.get("VentaNetaActual") or 0),
                "ticket_promedio_actual": float(row.get("TicketPromedioActual") or 0),
                "cuentas_actual": int(row.get("CuentasActual") or 0),
                "comensales_actual": int(row.get("ComensalesActual") or 0),
                "porcentaje_cumplimiento": float(row.get("PorcentajeCumplimiento") or 0),
                "dias_transcurridos": int(row.get("DiasTranscurridos") or 0),
                "dias_restantes": int(row.get("DiasRestantes") or 0),
                "proyeccion_mes": float(row.get("ProyeccionMes") or 0),
                "fecha_sync": row.get("FechaSync").isoformat() if row.get("FechaSync") else None,
            })
        
        return build_envelope_response(
            source_status=SourceStatus.SUCCESS if metas else SourceStatus.SUCCESS,
            data={"metas": metas, "periodo": f"{anio}-{mes:02d}"},
            source_message=f"SQL-First: {len(metas)} registros desde Sync_Metas_Comerciales",
            cache_used=False
        )
        
    except Exception as e:
        logging.error(f"[METAS] Error SQL: {e}")
        return build_envelope_response(
            source_status=SourceStatus.ERROR,
            data={"metas": []},
            source_message=f"Error consultando metas: {str(e)}"
        )
    
    # CÓDIGO LEGACY (solo se ejecuta si ENABLE_LIVE_GUARD_RAIL = False)
    # Construir clave de cache
    # FASE 3A.3: Incluir system_type para evitar colisiones MPRO/SoftRestaurant
    hoy = datetime.now()
    cache_key = build_cache_key(
        modulo="comercial",
        endpoint="metas",
        server_id=server_id,
        sucursal=sucursal,
        fecha=hoy.strftime('%Y-%m-%d'),
        system_type=server.get('system_type', '')
    )
    
    # Función de respuesta vacía
    def empty_response():
        return {"por_producto": [], "por_vendedor": []}
    
    try:
        fecha_ini = hoy.replace(day=1).strftime('%Y-%m-%d')
        fecha_fin = hoy.strftime('%Y-%m-%d')
        
        metas_producto = []
        metas_vendedor = []
        query_success = False
        
        # FASE 3A.2: Migrado a helper centralizado
        if is_softrestaurant_system(server.get('system_type')):
            # Formato YYYYMMDD universal para SQL Server
            f_ini = fecha_ini.replace('-', '')
            f_fin = fecha_fin.replace('-', '')
            
            # Verificar si la tabla cheques tiene columna 'propina'
            has_propina = check_column_exists(
                server['host'], server['port'], server['database'],
                server['username'], server['password'], 'cheques', 'propina'
            )
            propina_expr = get_propina_safe_column(has_propina)
            
            # Ventas por producto (top 10)
            query_productos = f"""
SELECT TOP 10
    p.descripcion as producto,
    SUM(cd.cantidad * cd.precio) as real_ventas
FROM cheqdet cd
INNER JOIN cheques ON cheques.folio = cd.foliodet
INNER JOIN productos p ON p.idproducto = cd.idproducto
INNER JOIN turnos ON turnos.idturno = cheques.idturno
WHERE CONVERT(varchar, turnos.apertura, 112) >= '{f_ini}'
  AND CONVERT(varchar, turnos.apertura, 112) <= '{f_fin}'
  AND cheques.cancelado = 0
GROUP BY p.descripcion
ORDER BY SUM(cd.cantidad * cd.precio) DESC
"""
            result_prod = execute_sql_query(
                server['host'], server['port'], server['database'],
                server['username'], server['password'], query_productos
            )
            
            if result_prod is not None:
                query_success = True
                for r in (result_prod or []):
                    real_ventas = float(r['real_ventas'] or 0)
                    meta_estimada = real_ventas * 1.1
                    cumplimiento = round((real_ventas / meta_estimada * 100), 0) if meta_estimada > 0 else 0
                    metas_producto.append({
                        "producto": r['producto'],
                        "meta": meta_estimada,
                        "real": real_ventas,
                        "cumplimiento": cumplimiento
                    })
            
            # Ventas por mesero/vendedor (excluyendo propinas SI existe la columna)
            query_vendedor = f"""
SELECT TOP 10
    ISNULL(m.nombre, 'Sin asignar') as vendedor,
    SUM(cheques.total{propina_expr}) as real_ventas
FROM cheques
LEFT JOIN meseros m ON m.idmesero = cheques.idmesero
INNER JOIN turnos ON turnos.idturno = cheques.idturno
WHERE CONVERT(varchar, turnos.apertura, 112) >= '{f_ini}'
  AND CONVERT(varchar, turnos.apertura, 112) <= '{f_fin}'
  AND cheques.cancelado = 0
GROUP BY m.nombre
ORDER BY SUM(cheques.total{propina_expr}) DESC
"""
            result_vend = execute_sql_query(
                server['host'], server['port'], server['database'],
                server['username'], server['password'], query_vendedor
            )
            
            if result_vend is not None:
                for r in (result_vend or []):
                    real_ventas = float(r['real_ventas'] or 0)
                    meta_estimada = real_ventas * 1.1
                    cumplimiento = round((real_ventas / meta_estimada * 100), 0) if meta_estimada > 0 else 0
                    metas_vendedor.append({
                        "vendedor": r['vendedor'],
                        "meta": meta_estimada,
                        "real": real_ventas,
                        "cumplimiento": cumplimiento
                    })
        
        # FASE 3A.2: Migrado a helper centralizado
        elif is_mpro_system(server.get('system_type')):
            # IMPLEMENTACIÓN MPRO (Abril 2026)
            # Formato YYYYMMDD para SQL Server
            f_ini = fecha_ini.replace('-', '')
            f_fin = fecha_fin.replace('-', '')
            
            # Filtro de sucursal para MPRO
            NOMBRE_A_CODIGO_SUCURSAL = {
                UnidadesService.resolver_codigo('ORIGEN') or 'ORIGEN': '0023',
                'QUERETARO': '0021',
                '130 QRO': '0021',
                'QRO': '0021',
            }
            sucursal_codigo = sucursal
            if sucursal and sucursal.upper() in NOMBRE_A_CODIGO_SUCURSAL:
                sucursal_codigo = NOMBRE_A_CODIGO_SUCURSAL[sucursal.upper()]
            filtro_sucursal = f"AND VE.Sc_Cve_Sucursal = '{sucursal_codigo}'" if sucursal and sucursal != 'all' else ""
            
            # Ventas por producto (top 10)
            # NOTA: En MPRO, la tabla Venta tiene Vn_Cantidad_1 y Vn_Precio_Neto_Importe
            query_productos = f"""
SELECT TOP 10
    P.Pr_Descripcion as producto,
    SUM(V.Vn_Precio_Neto_Importe) as real_ventas
FROM Venta V
INNER JOIN Venta_Encabezado VE ON VE.Vn_Folio = V.Vn_Folio AND VE.Sc_Cve_Sucursal = V.Sc_Cve_Sucursal
INNER JOIN Producto P ON P.Pr_Cve_Producto = V.Pr_Cve_Producto
WHERE CONVERT(varchar, VE.Vn_Fecha, 112) >= '{f_ini}'
  AND CONVERT(varchar, VE.Vn_Fecha, 112) <= '{f_fin}'
  AND ISNULL(VE.Es_Cve_Estado, '') <> 'CA'
  AND V.Vn_Precio_Neto_Importe > 0
  {filtro_sucursal}
GROUP BY P.Pr_Descripcion
ORDER BY SUM(V.Vn_Precio_Neto_Importe) DESC
"""
            result_prod = execute_sql_query(
                server['host'], server['port'], server['database'],
                server['username'], server['password'], query_productos
            )
            
            if result_prod is not None:
                query_success = True
                for r in (result_prod or []):
                    real_ventas = float(r['real_ventas'] or 0)
                    meta_estimada = real_ventas * 1.1
                    cumplimiento = round((real_ventas / meta_estimada * 100), 0) if meta_estimada > 0 else 0
                    metas_producto.append({
                        "producto": r['producto'],
                        "meta": meta_estimada,
                        "real": real_ventas,
                        "cumplimiento": cumplimiento
                    })
            
            # Ventas por vendedor (top 10) - En MPRO usar tabla Vendedor
            query_vendedor = f"""
SELECT TOP 10
    ISNULL(VND.Vn_Descripcion, 'Sin asignar') as vendedor,
    SUM(VE.Vn_Precio_Neto_Importe) as real_ventas
FROM Venta_Encabezado VE
LEFT JOIN Vendedor VND ON VND.Vn_Cve_Vendedor = VE.Vn_Cve_Vendedor
WHERE CONVERT(varchar, VE.Vn_Fecha, 112) >= '{f_ini}'
  AND CONVERT(varchar, VE.Vn_Fecha, 112) <= '{f_fin}'
  AND ISNULL(VE.Es_Cve_Estado, '') <> 'CA'
  AND VE.Vn_Precio_Neto_Importe > 0
  {filtro_sucursal}
GROUP BY VND.Vn_Descripcion
ORDER BY SUM(VE.Vn_Precio_Neto_Importe) DESC
"""
            result_vend = execute_sql_query(
                server['host'], server['port'], server['database'],
                server['username'], server['password'], query_vendedor
            )
            
            if result_vend is not None:
                if not query_success:
                    query_success = True
                for r in (result_vend or []):
                    real_ventas = float(r['real_ventas'] or 0)
                    meta_estimada = real_ventas * 1.1
                    cumplimiento = round((real_ventas / meta_estimada * 100), 0) if meta_estimada > 0 else 0
                    metas_vendedor.append({
                        "vendedor": r['vendedor'],
                        "meta": meta_estimada,
                        "real": real_ventas,
                        "cumplimiento": cumplimiento
                    })
        
        data = {"por_producto": metas_producto, "por_vendedor": metas_vendedor}
        
        if query_success:
            # Query exitosa - guardar en cache
            await save_to_cache(cache_key, data, "metas", server['name'], server['system_type'])
            
            has_data = len(metas_producto) > 0 or len(metas_vendedor) > 0
            return build_envelope_response(
                source_status=SourceStatus.SUCCESS if has_data else SourceStatus.NO_DATA,
                data=data,
                server_name=server['name'],
                server_type=server['system_type'],
                cache_used=False,
                fecha_inicio=fecha_ini,
                fecha_fin=fecha_fin
            )
        else:
            # Query falló - intentar cache
            raise Exception("Query no retornó datos válidos")
        
    except Exception as e:
        logging.warning(f"Error en metas para {server['name']}: {e}")
        
        # Intentar cache como fallback
        cached = await get_cached_response(cache_key)
        
        if cached and cached.get("data"):
            return build_envelope_response(
                source_status=SourceStatus.DEGRADED_CACHE,
                data=cached["data"],
                server_name=server['name'],
                server_type=server['system_type'],
                cache_used=True,
                last_successful_sync=cached.get("cached_at"),
                source_message=f"Datos de cache (última actualización: {cached.get('cached_at', 'desconocido')})"
            )
        
        # Sin cache - devolver estructura vacía controlada
        return build_envelope_response(
            source_status=SourceStatus.SOURCE_UNREACHABLE,
            data=empty_response(),
            server_name=server['name'],
            server_type=server['system_type'],
            cache_used=False,
            source_message=f"No se pudo conectar a {server['name']} y no hay cache disponible"
        )


# ============================================================================
# ENDPOINTS MIGRADOS FASE 5B-4C (Abril 2026)
# ============================================================================

@router.get("/comercial/ticket-perfecto/{server_id}")
async def comercial_ticket_perfecto(
    server_id: str, 
    sucursal: str = Query(default=""),
    fecha_inicio: str = Query(default=""),
    fecha_fin: str = Query(default=""),
    current_user: Dict = Depends(get_current_user)
):
    """
    Análisis de ticket perfecto por sucursal.
    
    FASE DDL COMERCIAL: MIGRADO A SQL-FIRST
    Consulta tabla Sync_Ticket_Perfecto en EDARSAHUB.
    """
    from modules.comercial.cache_service import (
        SourceStatus, build_envelope_response
    )
    
    server = await get_server_by_id(server_id)
    if not server:
        return build_envelope_response(
            source_status=SourceStatus.ERROR,
            data={"tickets": []},
            source_message="Servidor no encontrado"
        )
    
    # FASE 6-8: Validación centralizada de acceso
    await validate_server_access_rbac(current_user, server_id)
    
    # SQL-FIRST: Consultar tabla sincronizada
    try:
        import pymssql
        conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10)  # noqa: F821
        cursor = conn.cursor()
        
        # Determinar rango de fechas (default últimos 7 días)
        hoy = datetime.now().date()
        if fecha_inicio:
            f_inicio = datetime.strptime(fecha_inicio, '%Y-%m-%d').date()
        else:
            f_inicio = hoy - timedelta(days=7)
        
        if fecha_fin:
            f_fin = datetime.strptime(fecha_fin, '%Y-%m-%d').date()
        else:
            f_fin = hoy
        
        if sucursal:
            cursor.execute("""
                SELECT * FROM Sync_Ticket_Perfecto
                WHERE ServerID = %s AND SucursalID = %s 
                  AND FechaOperacion BETWEEN %s AND %s
                ORDER BY FechaOperacion DESC
            """, (server_id, sucursal, f_inicio, f_fin))
        else:
            cursor.execute("""
                SELECT * FROM Sync_Ticket_Perfecto
                WHERE ServerID = %s AND FechaOperacion BETWEEN %s AND %s
                ORDER BY SucursalNombre, FechaOperacion DESC
            """, (server_id, f_inicio, f_fin))
        
        rows = cursor.fetchall()
        cursor.close()
        conn.close()
        
        tickets = []
        for row in rows:
            tickets.append({
                "sucursal_id": row.get("SucursalID"),
                "sucursal_nombre": row.get("SucursalNombre"),
                "fecha": row.get("FechaOperacion").isoformat() if row.get("FechaOperacion") else None,
                "total_cuentas": int(row.get("TotalCuentas") or 0),
                "total_comensales": int(row.get("TotalComensales") or 0),
                "venta_total": float(row.get("VentaTotal") or 0),
                "ticket_promedio_real": float(row.get("TicketPromedioReal") or 0),
                "ticket_perfecto_objetivo": float(row.get("TicketPerfectoObjetivo") or 0),
                "porcentaje_cumplimiento": float(row.get("PorcentajeCumplimiento") or 0),
                "cuentas_bajo_objetivo": int(row.get("CuentasBajoObjetivo") or 0),
                "cuentas_sobre_objetivo": int(row.get("CuentasSobreObjetivo") or 0),
                "cuentas_en_rango": int(row.get("CuentasEnRango") or 0),
                "promedio_entradas": float(row.get("PromedioEntradas") or 0),
                "promedio_fuertes": float(row.get("PromedioFuertes") or 0),
                "promedio_bebidas": float(row.get("PromedioBebidas") or 0),
                "promedio_postres": float(row.get("PromedioPostres") or 0),
            })
        
        return build_envelope_response(
            source_status=SourceStatus.SUCCESS if tickets else SourceStatus.SUCCESS,
            data={"tickets": tickets, "periodo": f"{f_inicio} a {f_fin}"},
            source_message=f"SQL-First: {len(tickets)} registros desde Sync_Ticket_Perfecto",
            cache_used=False
        )
        
    except Exception as e:
        logging.error(f"[TICKET_PERFECTO] Error SQL: {e}")
        return build_envelope_response(
            source_status=SourceStatus.ERROR,
            data={"tickets": []},
            source_message=f"Error consultando ticket perfecto: {str(e)}"
        )
    
    # CÓDIGO LEGACY (solo se ejecuta si ENABLE_LIVE_GUARD_RAIL = False)
    # Construir clave de cache
    # FASE 3A.3: Incluir system_type para evitar colisiones MPRO/SoftRestaurant
    hoy = datetime.now()
    cache_key = build_cache_key(
        modulo="comercial",
        endpoint="ticket_perfecto",
        server_id=server_id,
        sucursal=sucursal,
        fecha=hoy.strftime('%Y-%m-%d'),
        system_type=server.get('system_type', '')
    )
    
    def empty_response():
        return {
            "ticket": {"tickets_totales": 0, "tickets_completos": 0, "pct_completos": 0},
            "rentabilidad": []
        }
    
    try:
        fecha_ini = hoy.replace(day=1).strftime('%Y-%m-%d')
        fecha_fin = hoy.strftime('%Y-%m-%d')
        
        ticket_data = empty_response()["ticket"]
        rentabilidad = []
        query_success = False
        
        # FASE 3A.2: Migrado a helper centralizado
        if is_softrestaurant_system(server.get('system_type')):
            # Formato YYYYMMDD universal para SQL Server
            f_ini = fecha_ini.replace('-', '')
            f_fin = fecha_fin.replace('-', '')
            
            # =========================================================================
            # BLINDAJE: Query de ticket perfecto con manejo de columnas opcionales
            # clasificacionventa puede no existir en algunas versiones de SoftRestaurant
            # =========================================================================
            try:
                query_categorias = f"""
SELECT 
    COUNT(DISTINCT cheques.folio) as tickets_totales,
    COUNT(DISTINCT CASE WHEN p.clasificacionventa = 1 THEN cheques.folio END) as con_alimentos,
    COUNT(DISTINCT CASE WHEN p.clasificacionventa = 2 THEN cheques.folio END) as con_bebidas
FROM cheques
INNER JOIN cheqdet cd ON cd.foliodet = cheques.folio
INNER JOIN productos p ON p.idproducto = cd.idproducto
INNER JOIN turnos ON turnos.idturno = cheques.idturno
WHERE CONVERT(varchar, turnos.apertura, 112) >= '{f_ini}'
  AND CONVERT(varchar, turnos.apertura, 112) <= '{f_fin}'
  AND cheques.cancelado = 0
  AND cheques.total > 0
"""
                result = execute_sql_query(
                    server['host'], server['port'], server['database'],
                    server['username'], server['password'], query_categorias
                )
                
                if result is not None:
                    query_success = True
                    tickets_totales = int(result[0]['tickets_totales'] or 0) if result else 0
                    con_alimentos = int(result[0]['con_alimentos'] or 0) if result else 0
                    con_bebidas = int(result[0]['con_bebidas'] or 0) if result else 0
                    tickets_completos = min(con_alimentos, con_bebidas)
                    
                    ticket_data = {
                        "tickets_totales": tickets_totales,
                        "tickets_completos": tickets_completos,
                        "pct_completos": round((tickets_completos / tickets_totales * 100), 0) if tickets_totales > 0 else 0,
                        "con_entrada": con_alimentos,
                        "pct_entrada": round((con_alimentos / tickets_totales * 100), 0) if tickets_totales > 0 else 0,
                        "con_plato_fuerte": con_alimentos,
                        "pct_plato_fuerte": round((con_alimentos / tickets_totales * 100), 0) if tickets_totales > 0 else 0,
                        "con_postre": 0,
                        "pct_postre": 0,
                        "con_digestivo": con_bebidas,
                        "pct_digestivo": round((con_bebidas / tickets_totales * 100), 0) if tickets_totales > 0 else 0,
                        "oportunidad_perdida": 0
                    }
            except Exception as cat_error:
                # Si clasificacionventa no existe, usar query simplificada
                logging.warning(f"[BLINDAJE] Ticket perfecto {server['name']}: columna opcional no existe ({cat_error})")
                try:
                    query_simple = f"""
SELECT COUNT(DISTINCT cheques.folio) as tickets_totales
FROM cheques
INNER JOIN turnos ON turnos.idturno = cheques.idturno
WHERE CONVERT(varchar, turnos.apertura, 112) >= '{f_ini}'
  AND CONVERT(varchar, turnos.apertura, 112) <= '{f_fin}'
  AND cheques.cancelado = 0 AND cheques.total > 0
"""
                    result_simple = execute_sql_query(
                        server['host'], server['port'], server['database'],
                        server['username'], server['password'], query_simple
                    )
                    if result_simple:
                        tickets_totales = int(result_simple[0]['tickets_totales'] or 0)
                        ticket_data = {
                            "tickets_totales": tickets_totales,
                            "tickets_completos": 0,
                            "pct_completos": 0,
                            "con_entrada": 0, "pct_entrada": 0,
                            "con_plato_fuerte": 0, "pct_plato_fuerte": 0,
                            "con_postre": 0, "pct_postre": 0,
                            "con_digestivo": 0, "pct_digestivo": 0,
                            "oportunidad_perdida": 0
                        }
                        query_success = True
                except Exception as simple_error:
                    logging.warning(f"[BLINDAJE] Query simplificada también falló: {simple_error}")
            
            # Top productos por rentabilidad - TAMBIÉN CORREGIR FORMATO DE FECHA
            query_rentabilidad = f"""
SELECT TOP 20
    p.idproducto as codigo,
    p.descripcion as producto,
    SUM(cd.cantidad * cd.precio) as ventas,
    SUM(cd.cantidad * ISNULL(p.costo, 0)) as costo
FROM cheqdet cd
INNER JOIN cheques ON cheques.folio = cd.foliodet
INNER JOIN productos p ON p.idproducto = cd.idproducto
INNER JOIN turnos ON turnos.idturno = cheques.idturno
WHERE CONVERT(varchar, turnos.apertura, 112) >= '{f_ini}'
  AND CONVERT(varchar, turnos.apertura, 112) <= '{f_fin}'
  AND cheques.cancelado = 0
GROUP BY p.idproducto, p.descripcion
HAVING SUM(cd.cantidad * cd.precio) > 0
ORDER BY SUM(cd.cantidad * cd.precio) DESC
"""
            result_rent = execute_sql_query(
                server['host'], server['port'], server['database'],
                server['username'], server['password'], query_rentabilidad
            )
            
            if result_rent is not None:
                for r in (result_rent or []):
                    ventas = float(r['ventas'] or 0)
                    costo = float(r['costo'] or 0)
                    margen = round(((ventas - costo) / ventas * 100), 0) if ventas > 0 else 0
                    categoria = 'A' if margen >= 60 else ('B' if margen >= 40 else 'C')
                    rentabilidad.append({
                        "codigo": str(r['codigo']),
                        "producto": r['producto'],
                        "ventas": ventas,
                        "costo": costo,
                        "margen": margen,
                        "categoria": categoria
                    })
        
        data = {"ticket": ticket_data, "rentabilidad": rentabilidad}
        
        if query_success:
            await save_to_cache(cache_key, data, "ticket_perfecto", server['name'], server['system_type'])
            
            has_data = ticket_data.get("tickets_totales", 0) > 0 or len(rentabilidad) > 0
            return build_envelope_response(
                source_status=SourceStatus.SUCCESS if has_data else SourceStatus.NO_DATA,
                data=data,
                server_name=server['name'],
                server_type=server['system_type'],
                cache_used=False,
                fecha_inicio=fecha_ini,
                fecha_fin=fecha_fin
            )
        else:
            raise Exception("Query no retornó datos válidos")
        
    except Exception as e:
        logging.warning(f"Error en ticket perfecto para {server['name']}: {e}")
        
        cached = await get_cached_response(cache_key)
        
        if cached and cached.get("data"):
            return build_envelope_response(
                source_status=SourceStatus.DEGRADED_CACHE,
                data=cached["data"],
                server_name=server['name'],
                server_type=server['system_type'],
                cache_used=True,
                last_successful_sync=cached.get("cached_at"),
                source_message=f"Datos de cache (última actualización: {cached.get('cached_at', 'desconocido')})"
            )
        
        return build_envelope_response(
            source_status=SourceStatus.SOURCE_UNREACHABLE,
            data=empty_response(),
            server_name=server['name'],
            server_type=server['system_type'],
            cache_used=False,
            source_message=f"No se pudo conectar a {server['name']} y no hay cache disponible"
        )


@router.get("/comercial/ventas-tiempo/{server_id}")
async def comercial_ventas_tiempo(
    server_id: str, 
    sucursal: str = Query(default=""),
    current_user: Dict = Depends(get_current_user)
):
    """
    Ventas por hora y día de la semana.
    
    FASE 1B-R2: Migrado a EDARSAHUB SQL - NO conexiones remotas
    Fuente: Sync_Ventas_PorHora
    """
    server = await get_server_by_id(server_id)
    if not server:
        raise HTTPException(status_code=404, detail="Servidor no encontrado")
    
    # FASE 6-8: Validación centralizada de acceso
    await validate_server_access_rbac(current_user, server_id)
    
    try:
        # ============================================================================
        # FASE 1B-R2: EDARSAHUB-ONLY - NO CONEXIONES REMOTAS
        # ============================================================================
        # PROHIBIDO: Abrir conexión a SoftRestaurant/MPRO/Enterprise
        # OBLIGATORIO: Leer desde Sync_Ventas_PorHora de EDARSAHUB SQL
        # ============================================================================
        
        import pymssql
        from datetime import datetime, timedelta
        
        hoy = datetime.now()
        # Última semana
        fecha_ini = (hoy - timedelta(days=7)).strftime('%Y-%m-%d')
        fecha_fin = hoy.strftime('%Y-%m-%d')
        
        logging.info(f"[NO-LIVE] ventas-tiempo {server.get('name')}: Consultando EDARSAHUB SQL, período {fecha_ini} a {fecha_fin}")
        
        try:
            conn = get_edarsahub_pymssql_connection(timeout=15, login_timeout=10)  # noqa: F821
            cursor = conn.cursor(as_dict=True)
            
            # Ventas por hora desde Sync_Ventas_PorHora
            cursor.execute("""
                SELECT 
                    Hora,
                    SUM(VentaHora) as ventas,
                    SUM(NumTicketsHora) as tickets
                FROM Sync_Ventas_PorHora
                WHERE ServerID = %s
                  AND FechaOperacion >= %s
                  AND FechaOperacion <= %s
                GROUP BY Hora
                ORDER BY SUM(VentaHora) DESC
            """, (server_id, fecha_ini, fecha_fin))
            
            result_hora = cursor.fetchall()
            
            # Ventas por día de semana desde Sync_Ventas_PorHora
            cursor.execute("""
                SELECT 
                    DATEPART(WEEKDAY, FechaOperacion) as dia_num,
                    SUM(VentaHora) as ventas
                FROM Sync_Ventas_PorHora
                WHERE ServerID = %s
                  AND FechaOperacion >= %s
                  AND FechaOperacion <= %s
                GROUP BY DATEPART(WEEKDAY, FechaOperacion)
                ORDER BY DATEPART(WEEKDAY, FechaOperacion)
            """, (server_id, fecha_ini, fecha_fin))
            
            result_dia = cursor.fetchall()
            
            # Obtener última sincronización
            cursor.execute("""
                SELECT TOP 1 SyncedAtMexico, FechaOperacion
                FROM Sync_Ventas_PorHora
                WHERE ServerID = %s
                ORDER BY FechaOperacion DESC
            """, (server_id,))
            
            ultima_sync = cursor.fetchone()
            conn.close()
            
            # Verificar si hay datos
            if not result_hora and not result_dia:
                logging.warning(f"[NO-LIVE] ventas-tiempo {server.get('name')}: Sin datos en EDARSAHUB para el período")
                return {
                    "source_status": "SIN_DATOS_EDARSAHUB",
                    "source_type": "SIN_DATOS_EDARSAHUB",
                    "source_message": f"No hay datos de ventas por hora en EDARSAHUB para {server.get('name')} en el período {fecha_ini} a {fecha_fin}. Verifique sincronización.",
                    "server_name": server.get('name'),
                    "ventas_por_hora": [],
                    "ventas_por_dia": [],
                    "pax_hoy": 0,
                    "ventas_hoy": 0,
                    "cheques_hoy": 0
                }
            
            # Verificar si datos son stale (más de 1 día de antigüedad)
            is_stale = False
            stale_message = ""
            if ultima_sync:
                ultima_fecha = ultima_sync['FechaOperacion']
                if hasattr(ultima_fecha, 'date'):
                    ultima_fecha = ultima_fecha
                else:
                    from datetime import datetime as dt
                    ultima_fecha = dt.strptime(str(ultima_fecha), '%Y-%m-%d').date()
                
                dias_antiguedad = (hoy.date() - ultima_fecha).days if hasattr(hoy, 'date') else (hoy - ultima_fecha).days
                if dias_antiguedad > 1:
                    is_stale = True
                    stale_message = f"Datos de hace {dias_antiguedad} días. Última sincronización: {ultima_sync['SyncedAtMexico']}"
            
            # Formatear ventas por hora
            ventas_por_hora = []
            for r in (result_hora or [])[:6]:  # Top 6 horas
                hora_int = int(r['Hora'] or 0)
                ventas_por_hora.append({
                    "hora": f"{hora_int:02d}:00",
                    "ventas": float(r['ventas'] or 0),
                    "tickets": int(r['tickets'] or 0),
                    "cheques": int(r['tickets'] or 0)
                })
            
            # Formatear ventas por día
            dias_semana = ['Domingo', 'Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado']
            ventas_por_dia = []
            for r in (result_dia or []):
                dia_num = int(r['dia_num'] or 1)
                dia_idx = dia_num - 1 if 0 <= dia_num - 1 < 7 else 0
                ventas_por_dia.append({
                    "dia": dias_semana[dia_idx],
                    "ventas": float(r['ventas'] or 0)
                })
            
            # Calcular totales del día actual (si hay datos de hoy) desde fuente canónica
            hoy_str = hoy.strftime('%Y-%m-%d')
            cursor_hoy = None
            ventas_hoy = 0
            cheques_hoy = 0
            pax_hoy = 0
            fuente_pax_hoy = "SIN_DATOS_CANONICOS_DIA"

            try:
                conn_hoy = get_edarsahub_pymssql_connection(timeout=10, login_timeout=10)  # noqa: F821
                cursor_hoy = conn_hoy.cursor(as_dict=True)

                # Intentar leer desde Comercial_Ventas_Dia_Abiertas_v2 (canónica)
                cursor_hoy.execute("""
                    SELECT 
                        SUM(ISNULL(ventas_abiertas, 0) + ISNULL(ventas_cerradas_dia, 0)) as ventas,
                        SUM(ISNULL(tickets_abiertos, 0) + ISNULL(tickets_cerrados_dia, 0)) as tickets,
                        SUM(ISNULL(pax_abiertos, 0) + ISNULL(pax_cerrados_dia, 0)) as pax
                    FROM Comercial_Ventas_Dia_Abiertas_v2
                    WHERE server_id = %s
                      AND fecha_operacion = %s
                """, (server_id, hoy_str))

                hoy_data = cursor_hoy.fetchone()
                conn_hoy.close()

                if hoy_data and (hoy_data['ventas'] is not None or hoy_data['tickets'] is not None or hoy_data['pax'] is not None):
                    ventas_hoy = float(hoy_data['ventas'] or 0)
                    cheques_hoy = int(hoy_data['tickets'] or 0)
                    pax_hoy = int(hoy_data['pax'] or 0)
                    fuente_pax_hoy = "EDARSAHUB_SQL_CANONICA_DIA"
            except Exception as e:
                logging.error(f"Error consultando Comercial_Ventas_Dia_Abiertas_v2: {e}")
            
            # Determinar source_type
            if is_stale:
                source_status = "STALE_EDARSAHUB_SQL"
                source_type = "STALE_EDARSAHUB_SQL"
                source_message = f"Datos históricos de EDARSAHUB. {stale_message}"
            else:
                source_status = "SUCCESS"
                source_type = "EDARSAHUB_SQL"
                source_message = f"Datos consolidados de EDARSAHUB SQL"
            
            logging.info(f"[NO-LIVE] ventas-tiempo {server.get('name')}: {source_status} - {len(ventas_por_hora)} horas, {len(ventas_por_dia)} días")
            
            return {
                "source_status": source_status,
                "source_type": source_type,
                "source_message": source_message,
                "server_name": server.get('name'),
                "por_hora": ventas_por_hora,
                "por_dia": ventas_por_dia,
                "ventas_por_hora": ventas_por_hora,
                "ventas_por_dia": ventas_por_dia,
                "pax_hoy": pax_hoy,
                "ventas_hoy": ventas_hoy,
                "cheques_hoy": cheques_hoy,
                "fuente_pax_hoy": fuente_pax_hoy
            }
            
        except Exception as e:
            logging.error(f"[NO-LIVE] ventas-tiempo {server.get('name')}: Error EDARSAHUB: {e}")
            return {
                "source_status": "ERROR",
                "source_type": "ERROR_EDARSAHUB",
                "source_message": f"Error consultando EDARSAHUB: {str(e)[:100]}",
                "server_name": server.get('name'),
                "ventas_por_hora": [],
                "ventas_por_dia": [],
                "pax_hoy": 0,
                "ventas_hoy": 0,
                "cheques_hoy": 0
            }
    
    except Exception as e:
        logging.error(f"Error en ventas-tiempo: {e}")
        raise HTTPException(status_code=500, detail="Error interno del servidor")




# ============================================================================
# ENDPOINTS MIGRADOS FASE 5B-4E (Abril 2026)
# ============================================================================

@router.get("/comercial/mesas/{server_id}")
async def comercial_mesas(
    server_id: str,
    sucursal: str = Query(default=""),
    fecha: str = Query(default=""),
    current_user: Dict = Depends(get_current_user)
):
    """
    Análisis de mesas por sucursal.

    Fuente única:
    - dbo.Sync_Mesas en EDARSAHUB SQL.

    Sin MongoDB, sin live, sin queries a SoftRestaurant/MPRO,
    sin estimaciones desde servidores fuente.
    """

    def _safe_int(value, default=0):
        try:
            return int(value or default)
        except Exception:
            return default

    def _safe_float(value, default=0.0):
        try:
            return float(value or default)
        except Exception:
            return default

    def _empty_mesas_unidad(nombre="Unidad"):
        return {
            "nombre": nombre or "Unidad",
            "total_mesas": 0,
            "capacidad_total": 0,
            "mesas_atendidas_mes": 0,
            "comensales_mes": 0,
            "rotacion_promedio": 0,
            "ticket_promedio": 0,
            "cheque_promedio": 0,
            "pax_promedio": 0,
            "vueltas_por_dia": 0,
            "vueltas_por_hora_pico": 0
        }

    server = await get_server_by_id(server_id)
    server_name = server.get("name") if server else "Servidor no encontrado"

    if not server:
        return {
            "success": False,
            "source_status": "ERROR",
            "source_type": "ERROR",
            "source_message": "Servidor no encontrado",
            "unidad": _empty_mesas_unidad(server_name),
            "rotacion": [],
            "mesas": []
        }

    await validate_server_access_rbac(current_user, server_id)

    conn = None
    try:
        conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10)  # noqa: F821
        cursor = conn.cursor(as_dict=True)

        sucursal_val = (sucursal or "").strip()
        filtrar_sucursal = bool(
            sucursal_val and sucursal_val.lower() not in ("all", "default", "todas", "todos")
        )

        if fecha:
            fecha_op = datetime.strptime(fecha[:10], "%Y-%m-%d").date()
        else:
            if filtrar_sucursal:
                cursor.execute("""
                    SELECT MAX(FechaOperacion) AS fecha_op
                    FROM dbo.Sync_Mesas
                    WHERE ServerID = %s AND SucursalID = %s
                """, (server_id, sucursal_val))
            else:
                cursor.execute("""
                    SELECT MAX(FechaOperacion) AS fecha_op
                    FROM dbo.Sync_Mesas
                    WHERE ServerID = %s
                """, (server_id,))

            fecha_row = cursor.fetchone() or {}
            fecha_op = fecha_row.get("fecha_op")

            if hasattr(fecha_op, "date"):
                fecha_op = fecha_op.date()
            elif isinstance(fecha_op, str) and len(fecha_op) >= 10:
                fecha_op = datetime.strptime(fecha_op[:10], "%Y-%m-%d").date()

        if not fecha_op:
            cursor.close()
            conn.close()
            conn = None
            return {
                "success": True,
                "source_status": "SIN_DATOS_EDARSAHUB",
                "source_type": "EDARSAHUB_SQL_SYNC_MESAS",
                "source_table": "dbo.Sync_Mesas",
                "source_message": "Sin datos en dbo.Sync_Mesas para el servidor solicitado",
                "server_name": server_name,
                "fecha": None,
                "unidad": _empty_mesas_unidad(server_name),
                "rotacion": [],
                "mesas": []
            }

        if filtrar_sucursal:
            cursor.execute("""
                SELECT *
                FROM dbo.Sync_Mesas
                WHERE ServerID = %s
                  AND SucursalID = %s
                  AND FechaOperacion = %s
                ORDER BY MesaNumero
            """, (server_id, sucursal_val, fecha_op))
        else:
            cursor.execute("""
                SELECT *
                FROM dbo.Sync_Mesas
                WHERE ServerID = %s
                  AND FechaOperacion = %s
                ORDER BY SucursalNombre, MesaNumero
            """, (server_id, fecha_op))

        rows = list(cursor.fetchall() or [])
        cursor.close()
        conn.close()
        conn = None

        if not rows:
            return {
                "success": True,
                "source_status": "SIN_DATOS_EDARSAHUB",
                "source_type": "EDARSAHUB_SQL_SYNC_MESAS",
                "source_table": "dbo.Sync_Mesas",
                "source_message": f"Sin mesas sincronizadas en dbo.Sync_Mesas para {fecha_op}",
                "server_name": server_name,
                "fecha": str(fecha_op),
                "unidad": _empty_mesas_unidad(server_name),
                "rotacion": [],
                "mesas": []
            }

        total_mesas = len(rows)
        total_capacidad = 0
        total_cuentas = 0
        total_comensales = 0
        total_venta = 0.0
        mesas = []
        rotacion_por_mesa = []

        nombre_unidad = rows[0].get("SucursalNombre") or server_name

        for row in rows:
            capacidad = _safe_int(row.get("Capacidad"), 0)
            cuentas = _safe_int(row.get("TotalCuentas"), 0)
            comensales = _safe_int(row.get("TotalComensales"), 0)
            venta = _safe_float(row.get("VentaTotal"), 0.0)
            rotacion_dia = _safe_float(row.get("RotacionDia"), cuentas)
            mesa_nombre = row.get("MesaNombre") or row.get("MesaNumero") or "SIN_MESA"

            total_capacidad += capacidad
            total_cuentas += cuentas
            total_comensales += comensales
            total_venta += venta

            capacidad_servicio = capacidad * max(cuentas, 1)
            ocupacion = round((comensales / capacidad_servicio) * 100, 1) if capacidad_servicio > 0 else 0
            ocupacion = max(0, min(100, ocupacion))

            mesas.append({
                "mesa_numero": row.get("MesaNumero"),
                "mesa_nombre": mesa_nombre,
                "zona_id": row.get("ZonaID"),
                "zona_nombre": row.get("ZonaNombre"),
                "capacidad": capacidad,
                "total_cuentas": cuentas,
                "total_comensales": comensales,
                "venta_total": round(venta, 2),
                "ticket_promedio": round(_safe_float(row.get("TicketPromedio"), 0.0), 2),
                "tiempo_promedio_ocupacion": _safe_int(row.get("TiempoPromedioOcupacion"), 0),
                "rotacion_dia": round(rotacion_dia, 2),
                "estado_actual": row.get("EstadoActual") or "DESCONOCIDO",
                "sucursal_id": row.get("SucursalID"),
                "sucursal_nombre": row.get("SucursalNombre"),
            })

            rotacion_por_mesa.append({
                "mesa": mesa_nombre,
                "capacidad": capacidad,
                "vueltas": round(rotacion_dia, 2),
                "ocupacion": ocupacion
            })

        ticket_promedio = total_venta / total_cuentas if total_cuentas > 0 else 0
        pax_promedio = total_venta / total_comensales if total_comensales > 0 else 0
        pax_por_cheque = total_comensales / total_cuentas if total_cuentas > 0 else 0
        rotacion_promedio = total_cuentas / total_mesas if total_mesas > 0 else 0
        vueltas_por_hora_pico = max([_safe_float(m.get("vueltas"), 0) for m in rotacion_por_mesa], default=0)

        unidad_data = {
            "nombre": nombre_unidad,
            "total_mesas": total_mesas,
            "capacidad_total": total_capacidad,
            "mesas_atendidas_mes": total_cuentas,
            "comensales_mes": total_comensales,
            "rotacion_promedio": round(rotacion_promedio, 2),
            "ticket_promedio": round(ticket_promedio, 2),
            "cheque_promedio": round(ticket_promedio, 2),
            "pax_promedio": round(pax_promedio, 2),
            "pax_por_cheque": round(pax_por_cheque, 2),
            "vueltas_por_dia": round(total_cuentas, 2),
            "vueltas_por_hora_pico": round(vueltas_por_hora_pico, 2)
        }

        return {
            "success": True,
            "source_status": "SUCCESS",
            "source_type": "EDARSAHUB_SQL_SYNC_MESAS",
            "source_table": "dbo.Sync_Mesas",
            "source_message": f"{total_mesas} mesas desde dbo.Sync_Mesas",
            "server_name": server_name,
            "fecha": str(fecha_op),
            "unidad": unidad_data,
            "rotacion": rotacion_por_mesa,
            "mesas": mesas,
            "resumen": {
                "total_mesas": total_mesas,
                "total_cuentas": total_cuentas,
                "total_comensales": total_comensales,
                "venta_total": round(total_venta, 2),
                "ticket_promedio": round(ticket_promedio, 2)
            }
        }

    except Exception as e:
        logging.error(f"[MESAS-SQL-CANONICO] Error consultando dbo.Sync_Mesas: {e}")
        if conn:
            try:
                conn.close()
            except Exception:
                pass

        return {
            "success": False,
            "source_status": "ERROR",
            "source_type": "ERROR_EDARSAHUB_SQL_SYNC_MESAS",
            "source_table": "dbo.Sync_Mesas",
            "source_message": f"Error consultando dbo.Sync_Mesas: {str(e)[:180]}",
            "server_name": server_name,
            "unidad": _empty_mesas_unidad(server_name),
            "rotacion": [],
            "mesas": []
        }


@router.get("/comercial/detalle-ventas-agrupado/{server_id}")
async def comercial_detalle_ventas_agrupado(
    server_id: str,
    sucursal: str = Query(default=""),
    periodo: str = Query(default="mes"),
    meses: str = Query(default=""),
    anios: str = Query(default=""),
    nivel: str = Query(default="auto"),
    anio_filtro: int = Query(default=0, ge=0),
    mes_filtro: int = Query(default=0, ge=0, le=12),
    fecha_filtro: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=5000, ge=1, le=5000),
    current_user: Dict = Depends(get_current_user),
):
    """Jerarquia de ventas del drill-down Comercial. Solo EDARSAHUB SQL."""
    server = await get_server_by_id(server_id)
    if not server:
        raise HTTPException(status_code=404, detail="Servidor no encontrado")
    await validate_server_access_rbac(current_user, server_id)

    try:
        from .service import _query_edarsahub_tablero

        hoy = datetime.now(ZoneInfo("America/Mexico_City"))
        hoy_inicio = datetime(hoy.year, hoy.month, hoy.day)
        lista_anios = sorted(set(
            int(a.strip()) for a in anios.split(",")
            if a.strip() and a.strip().isdigit()
        )) if anios else [hoy.year]
        lista_anios = [a for a in lista_anios if 2000 <= a <= 2100] or [hoy.year]
        lista_meses = sorted(set(
            int(m.strip()) for m in meses.split(",")
            if m.strip() and m.strip().isdigit()
        )) if meses else [hoy.month]
        lista_meses = [m for m in lista_meses if 1 <= m <= 12] or [hoy.month]

        if periodo == "dia":
            fecha_ini_dt = hoy_inicio
            fecha_fin_excl_dt = hoy_inicio + timedelta(days=1)
            lista_anios = [hoy.year]
            lista_meses = [hoy.month]
        elif periodo == "semana":
            fecha_ini_dt = hoy_inicio - timedelta(days=hoy.weekday())
            fecha_fin_excl_dt = hoy_inicio + timedelta(days=1)
            lista_anios = sorted(set([fecha_ini_dt.year, hoy.year]))
            lista_meses = sorted(set([fecha_ini_dt.month, hoy.month]))
        else:
            anio_min = min(lista_anios)
            anio_max = max(lista_anios)
            mes_min = min(lista_meses)
            mes_max = max(lista_meses)
            fecha_ini_dt = datetime(anio_min, mes_min, 1)
            fecha_fin_excl_dt = (
                datetime(anio_max + 1, 1, 1)
                if mes_max == 12 else datetime(anio_max, mes_max + 1, 1)
            )
            if hoy.year in lista_anios and hoy.month in lista_meses:
                fecha_fin_excl_dt = min(fecha_fin_excl_dt, hoy_inicio)

        fecha_ini = fecha_ini_dt.strftime("%Y-%m-%d")
        fecha_fin_excl = fecha_fin_excl_dt.strftime("%Y-%m-%d")
        fecha_fin = (
            (fecha_fin_excl_dt - timedelta(days=1)).strftime("%Y-%m-%d")
            if fecha_fin_excl_dt > fecha_ini_dt else fecha_ini
        )

        safe_server = str(server_id).replace("'", "''")
        safe_sucursal = str(sucursal or "").replace("'", "''")
        unidad_query = f"""
        SELECT TOP 1 codigo, nombre
        FROM dbo.Unidades_Negocio WITH (NOLOCK)
        WHERE CONVERT(VARCHAR(100), server_id) = '{safe_server}'
          AND ISNULL(activo,1) = 1
        """
        if safe_sucursal and safe_sucursal.upper() not in ("DEFAULT", "ALL", "TODAS"):
            unidad_query += f"""
              AND (
                    CONVERT(VARCHAR(100), sucursal_origen_id) = '{safe_sucursal}'
                 OR UPPER(ISNULL(codigo,'')) = UPPER('{safe_sucursal}')
                 OR UPPER(ISNULL(nombre,'')) = UPPER('{safe_sucursal}')
              )
            """
        unidad_query += " ORDER BY nombre"
        unidad_rows = _query_edarsahub_tablero(unidad_query)
        if not unidad_rows:
            raise ValueError("No se pudo resolver la unidad de negocio del servidor")

        unidad_codigo = str(unidad_rows[0].get("codigo") or "").replace("'", "''")
        unidad_nombre = unidad_rows[0].get("nombre") or server.get("name")
        anios_sql = ",".join(str(a) for a in lista_anios)
        meses_sql = ",".join(str(m) for m in lista_meses)

        filtro_base = f"""
            unidad_negocio_id = '{unidad_codigo}'
            AND ISNULL(activo,1) = 1
            AND ISNULL(es_kpi_valido,1) = 1
            AND ISNULL(cancelado_origen,0) = 0
            AND fecha_operacion >= '{fecha_ini}'
            AND fecha_operacion < '{fecha_fin_excl}'
        """
        if periodo == "mes":
            filtro_base += f"""
            AND YEAR(fecha_operacion) IN ({anios_sql})
            AND MONTH(fecha_operacion) IN ({meses_sql})
            """

        def cte_para(filtro_sql: str) -> str:
            return f"""
            WITH tickets AS (
                SELECT
                    id_transaccion,
                    numero_ticket,
                    MIN(COALESCE(fecha_hora, CAST(fecha_operacion AS DATETIME2))) AS fecha,
                    SUM(ISNULL(importe_neto,0)) AS total_venta,
                    SUM(ISNULL(descuento,0)) AS descuento_total,
                    MAX(ISNULL(pax,0)) AS pax,
                    COUNT(*) AS num_productos
                FROM dbo.Comercial_Inteligencia_VentasDetalleProducto WITH (NOLOCK)
                WHERE {filtro_sql}
                GROUP BY id_transaccion, numero_ticket
            )
            """

        resumen_rows = _query_edarsahub_tablero(
            cte_para(filtro_base) + """
            SELECT COUNT(*) AS folios,
                   SUM(ISNULL(pax,0)) AS pax,
                   SUM(ISNULL(total_venta,0)) AS total_venta
            FROM tickets
            """
        )
        resumen = resumen_rows[0] if resumen_rows else {}
        total_folios_periodo = int(resumen.get("folios") or 0)
        total_pax_periodo = int(resumen.get("pax") or 0)
        total_venta_periodo = float(resumen.get("total_venta") or 0)

        if nivel == "auto":
            if periodo == "dia":
                nivel_resuelto = "detalle"
            elif len(lista_anios) > 1:
                nivel_resuelto = "anio"
            elif len(lista_meses) > 1:
                nivel_resuelto = "mes"
            else:
                nivel_resuelto = "dia"
        elif nivel in {"anio", "mes", "dia", "detalle"}:
            nivel_resuelto = nivel
        else:
            raise HTTPException(status_code=400, detail="Nivel de agrupacion invalido")

        filtro_drill = filtro_base
        if anio_filtro:
            filtro_drill += f" AND YEAR(fecha_operacion) = {int(anio_filtro)}"
        if mes_filtro:
            filtro_drill += f" AND MONTH(fecha_operacion) = {int(mes_filtro)}"
        if fecha_filtro:
            try:
                fecha_obj = datetime.strptime(fecha_filtro, "%Y-%m-%d")
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Fecha de detalle invalida") from exc
            fecha_siguiente = (fecha_obj + timedelta(days=1)).strftime("%Y-%m-%d")
            filtro_drill += (
                f" AND fecha_operacion >= '{fecha_obj.strftime('%Y-%m-%d')}'"
                f" AND fecha_operacion < '{fecha_siguiente}'"
            )

        cte_drill = cte_para(filtro_drill)
        nombres_meses = [
            "", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
            "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"
        ]
        items = []
        rows = []

        if nivel_resuelto == "anio":
            rows = _query_edarsahub_tablero(
                cte_drill + """
                SELECT YEAR(fecha) AS anio, COUNT(*) AS folios,
                       SUM(ISNULL(pax,0)) AS pax,
                       SUM(ISNULL(total_venta,0)) AS total_venta
                FROM tickets
                GROUP BY YEAR(fecha)
                ORDER BY anio ASC
                """
            )
            for row in rows or []:
                anio_row = int(row.get("anio") or 0)
                items.append({
                    "nivel": "anio", "clave": f"anio:{anio_row}",
                    "label": str(anio_row), "anio": anio_row, "mes": None,
                    "fecha": None, "folios": int(row.get("folios") or 0),
                    "pax": int(row.get("pax") or 0),
                    "total_venta": float(row.get("total_venta") or 0),
                    "expandible": True, "siguiente_nivel": "mes",
                })
        elif nivel_resuelto == "mes":
            rows = _query_edarsahub_tablero(
                cte_drill + """
                SELECT YEAR(fecha) AS anio, MONTH(fecha) AS mes,
                       COUNT(*) AS folios, SUM(ISNULL(pax,0)) AS pax,
                       SUM(ISNULL(total_venta,0)) AS total_venta
                FROM tickets
                GROUP BY YEAR(fecha), MONTH(fecha)
                ORDER BY anio ASC, mes ASC
                """
            )
            for row in rows or []:
                anio_row = int(row.get("anio") or 0)
                mes_row = int(row.get("mes") or 0)
                items.append({
                    "nivel": "mes", "clave": f"mes:{anio_row}:{mes_row:02d}",
                    "label": f"{nombres_meses[mes_row]} {anio_row}",
                    "anio": anio_row, "mes": mes_row, "fecha": None,
                    "folios": int(row.get("folios") or 0),
                    "pax": int(row.get("pax") or 0),
                    "total_venta": float(row.get("total_venta") or 0),
                    "expandible": True, "siguiente_nivel": "dia",
                })
        elif nivel_resuelto == "dia":
            rows = _query_edarsahub_tablero(
                cte_drill + """
                SELECT CAST(fecha AS DATE) AS fecha_dia, COUNT(*) AS folios,
                       SUM(ISNULL(pax,0)) AS pax,
                       SUM(ISNULL(total_venta,0)) AS total_venta
                FROM tickets
                GROUP BY CAST(fecha AS DATE)
                ORDER BY fecha_dia ASC
                """
            )
            for row in rows or []:
                fecha_row = row.get("fecha_dia")
                fecha_texto = (
                    fecha_row.strftime("%Y-%m-%d")
                    if hasattr(fecha_row, "strftime") else str(fecha_row)[:10]
                )
                items.append({
                    "nivel": "dia", "clave": f"dia:{fecha_texto}",
                    "label": fecha_texto, "anio": int(fecha_texto[:4]),
                    "mes": int(fecha_texto[5:7]), "fecha": fecha_texto,
                    "folios": int(row.get("folios") or 0),
                    "pax": int(row.get("pax") or 0),
                    "total_venta": float(row.get("total_venta") or 0),
                    "expandible": True, "siguiente_nivel": "detalle",
                })
        else:
            offset = (page - 1) * limit
            rows = _query_edarsahub_tablero(
                cte_drill + f"""
                SELECT numero_ticket, fecha, total_venta, descuento_total, pax, num_productos,
                       COUNT(*) OVER() AS total_folios
                FROM tickets
                ORDER BY
                    CASE WHEN TRY_CONVERT(BIGINT, numero_ticket) IS NULL THEN 1 ELSE 0 END,
                    TRY_CONVERT(BIGINT, numero_ticket) ASC,
                    numero_ticket ASC, fecha ASC
                OFFSET {offset} ROWS FETCH NEXT {limit} ROWS ONLY
                """
            )
            for row in rows or []:
                fecha_row = row.get("fecha")
                fecha_texto = (
                    fecha_row.strftime("%Y-%m-%d %H:%M:%S")
                    if hasattr(fecha_row, "strftime") else str(fecha_row)
                )
                total_venta_row = float(row.get("total_venta") or 0)
                descuento_total_row = max(0.0, float(row.get("descuento_total") or 0))
                tiene_descuento = descuento_total_row > 0.005
                total_cero_por_descuento = (
                    abs(total_venta_row) <= 0.005 and tiene_descuento
                )
                items.append({
                    "nivel": "detalle", "clave": None,
                    "label": str(row.get("numero_ticket") or ""),
                    "folio": str(row.get("numero_ticket") or ""),
                    "fecha": fecha_texto, "folios": 1,
                    "pax": int(row.get("pax") or 0),
                    "total_venta": total_venta_row,
                    "importe": total_venta_row,
                    "descuento_total": descuento_total_row,
                    "tiene_descuento": tiene_descuento,
                    "total_cero_por_descuento": total_cero_por_descuento,
                    "num_productos": int(row.get("num_productos") or 0),
                    "expandible": False, "siguiente_nivel": None,
                })

        if periodo == "dia" and nivel_resuelto == "detalle":
            items = merge_open_snapshot_tickets(
                items,
                unidad_codigo,
                safe_sucursal,
                fecha_ini,
            )
            total_folios_periodo = len(items)
            total_pax_periodo = sum(int(item.get("pax") or 0) for item in items)
            total_venta_periodo = sum(
                float(item.get("total_venta") or 0)
                for item in items
            )

        total_nivel = len(items)
        if nivel_resuelto == "detalle" and rows and periodo != "dia":
            total_nivel = int(rows[0].get("total_folios") or len(items))

        return {
            "source_status": "SUCCESS" if total_folios_periodo > 0 else "NO_DATA",
            "source_message": "Ventas agrupadas desde detalle canonico EDARSAHUB",
            "source": "Comercial_Inteligencia_VentasDetalleProducto",
            "nivel": nivel_resuelto, "items": items, "movimientos": items,
            "total": total_nivel, "page": page, "limit": limit,
            "pages": (
                (total_nivel + limit - 1) // limit
                if nivel_resuelto == "detalle" and total_nivel > 0 else 1
            ),
            "periodo": {"inicio": fecha_ini, "fin": fecha_fin},
            "resumen_periodo": {
                "folios": total_folios_periodo, "pax": total_pax_periodo,
                "total_venta": total_venta_periodo,
            },
            "servidor": server.get("name"), "unidad": unidad_nombre,
        }
    except HTTPException:
        raise
    except Exception as exc:
        logging.exception("[DETALLE_VENTAS_AGRUPADO] Error consultando EDARSAHUB")
        return {
            "source_status": "ERROR", "source_message": str(exc)[:300],
            "source": "Comercial_Inteligencia_VentasDetalleProducto",
            "nivel": nivel, "items": [], "movimientos": [], "total": 0,
            "page": page, "limit": limit, "pages": 0,
            "resumen_periodo": {"folios": 0, "pax": 0, "total_venta": 0},
        }


@router.get("/comercial/ticket-venta/{server_id}")
async def comercial_ticket_venta(
    server_id: str,
    sucursal: str = Query(default=""),
    folio: str = Query(..., min_length=1, max_length=128),
    fecha: str = Query(..., min_length=10, max_length=10),
    current_user: Dict = Depends(get_current_user),
):
    """Reconstruye un ticket desde EDARSAHUB; nunca consulta el POS."""
    server = await get_server_by_id(server_id)
    if not server:
        raise HTTPException(status_code=404, detail="Servidor no encontrado")

    await validate_server_access_rbac(current_user, server_id)

    try:
        datetime.strptime(fecha, "%Y-%m-%d")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Fecha de ticket invalida") from exc

    from .service import _query_edarsahub_tablero

    safe_server = str(server_id).replace("'", "''")
    safe_sucursal = str(sucursal or "").replace("'", "''")
    unidad_query = f"""
    SELECT TOP 1 codigo, nombre
    FROM dbo.Unidades_Negocio WITH (NOLOCK)
    WHERE CONVERT(varchar(100), server_id) = '{safe_server}'
      AND ISNULL(activo,1) = 1
    """
    if safe_sucursal and safe_sucursal.upper() not in ("DEFAULT", "ALL", "TODAS"):
        unidad_query += f"""
          AND (
                CONVERT(varchar(100), sucursal_origen_id) = '{safe_sucursal}'
             OR UPPER(ISNULL(codigo,'')) = UPPER('{safe_sucursal}')
             OR UPPER(ISNULL(nombre,'')) = UPPER('{safe_sucursal}')
          )
        """
    unidad_query += " ORDER BY nombre"
    unidades = _query_edarsahub_tablero(unidad_query)
    if not unidades:
        raise HTTPException(status_code=404, detail="Unidad de negocio no encontrada")

    unidad_codigo = str(unidades[0].get("codigo") or "")
    unidad_nombre = unidades[0].get("nombre") or server.get("name")

    payload = build_ticket_venta(
        unidad_codigo,
        unidad_nombre,
        safe_sucursal,
        folio,
        fecha,
    )
    if not payload:
        raise HTTPException(status_code=404, detail="Ticket no encontrado")
    return payload


@router.get("/comercial/detalle-movimientos/{server_id}")
async def comercial_detalle_movimientos(
    server_id: str,
    sucursal: str = Query(default=""),
    tipo: str = Query(default="ventas"),
    periodo: str = Query(default="mes"),
    meses: str = Query(default=""),
    anios: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, le=200),
    current_user: Dict = Depends(get_current_user)
):
    """
    Drill-down del Dashboard Comercial exclusivamente desde EDARSAHUB.
    No abre conexiones LIVE ni ejecuta sincronizadores.

    R3:
    - filtros de fecha sargables;
    - una sola agregación/paginación para evitar timeout;
    - total de folios con COUNT(*) OVER();
    - conserva separación por unidad para servidores MPRO compartidos.
    """
    server = await get_server_by_id(server_id)
    if not server:
        raise HTTPException(status_code=404, detail="Servidor no encontrado")

    await validate_server_access_rbac(current_user, server_id)

    try:
        from .service import _query_edarsahub_tablero

        hoy = datetime.now()
        lista_anios = (
            [int(a.strip()) for a in anios.split(",") if a.strip()]
            if anios else [hoy.year]
        )
        lista_meses = (
            [int(m.strip()) for m in meses.split(",") if m.strip()]
            if meses else [hoy.month]
        )
        year = max(lista_anios)
        lista_meses = sorted(set(m for m in lista_meses if 1 <= m <= 12))
        if not lista_meses:
            lista_meses = [hoy.month]

        mes_min = min(lista_meses)
        mes_max = max(lista_meses)
        fecha_ini = f"{year}-{mes_min:02d}-01"

        if year == hoy.year and mes_max == hoy.month:
            fecha_fin_inclusiva = hoy - timedelta(days=1)
        else:
            fecha_fin_inclusiva = datetime(
                year,
                mes_max,
                calendar.monthrange(year, mes_max)[1],
            )
        fecha_fin = fecha_fin_inclusiva.strftime("%Y-%m-%d")
        fecha_fin_excl = (fecha_fin_inclusiva + timedelta(days=1)).strftime("%Y-%m-%d")

        safe_server = str(server_id).replace("'", "''")
        safe_sucursal = str(sucursal or "").replace("'", "''")

        unidad_query = f"""
        SELECT TOP 1 codigo, nombre
        FROM dbo.Unidades_Negocio WITH (NOLOCK)
        WHERE CONVERT(VARCHAR(100), server_id) = '{safe_server}'
          AND ISNULL(activo,1) = 1
        """
        if safe_sucursal and safe_sucursal.upper() not in ("DEFAULT", "ALL", "TODAS"):
            unidad_query += f"""
              AND (
                    CONVERT(VARCHAR(100), sucursal_origen_id) = '{safe_sucursal}'
                 OR UPPER(ISNULL(codigo,'')) = UPPER('{safe_sucursal}')
                 OR UPPER(ISNULL(nombre,'')) = UPPER('{safe_sucursal}')
              )
            """
        unidad_query += " ORDER BY nombre"

        unidad_rows = _query_edarsahub_tablero(unidad_query)
        if not unidad_rows:
            unidad_rows = _query_edarsahub_tablero(
                f"""
                SELECT TOP 1 codigo, nombre
                FROM dbo.Unidades_Negocio WITH (NOLOCK)
                WHERE CONVERT(VARCHAR(100), server_id) = '{safe_server}'
                  AND ISNULL(activo,1) = 1
                ORDER BY nombre
                """
            )
        if not unidad_rows:
            raise ValueError("No se pudo resolver la unidad de negocio del servidor")

        unidad_codigo = str(unidad_rows[0].get("codigo") or "").replace("'", "''")
        unidad_nombre = unidad_rows[0].get("nombre") or server.get("name")
        meses_sql = ",".join(str(m) for m in lista_meses)

        # Mantener IN(meses) para selecciones no contiguas, pero usar rango sargable
        # como primer filtro para que SQL Server pueda usar índice por fecha.
        filtro_base = f"""
            unidad_negocio_id = '{unidad_codigo}'
            AND ISNULL(activo,1) = 1
            AND ISNULL(es_kpi_valido,1) = 1
            AND ISNULL(cancelado_origen,0) = 0
            AND fecha_operacion >= '{fecha_ini}'
            AND fecha_operacion < '{fecha_fin_excl}'
            AND MONTH(fecha_operacion) IN ({meses_sql})
        """

        if tipo == "rotacion":
            rows = _query_edarsahub_tablero(
                f"""
                WITH tickets AS (
                    SELECT
                        YEAR(fecha_operacion) AS anio,
                        MONTH(fecha_operacion) AS mes,
                        id_transaccion,
                        numero_ticket,
                        MAX(ISNULL(pax,0)) AS pax
                    FROM dbo.Comercial_Inteligencia_VentasDetalleProducto WITH (NOLOCK)
                    WHERE {filtro_base}
                    GROUP BY
                        YEAR(fecha_operacion),
                        MONTH(fecha_operacion),
                        id_transaccion,
                        numero_ticket
                )
                SELECT
                    anio,
                    mes,
                    COUNT(*) AS cheques,
                    SUM(pax) AS pax,
                    CASE WHEN SUM(pax) > 0
                         THEN CAST(COUNT(*) AS DECIMAL(18,6)) / SUM(pax)
                         ELSE 0 END AS rotacion
                FROM tickets
                GROUP BY anio, mes
                ORDER BY anio ASC, mes ASC
                """
            )
            nombres_meses = [
                "", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
                "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"
            ]
            movimientos = []
            for r in rows or []:
                anio_row = int(r.get("anio") or year)
                mes_row = int(r.get("mes") or 0)
                label = f"{nombres_meses[mes_row]} {anio_row}"
                movimientos.append({
                    "folio": f"{anio_row}-{mes_row:02d}",
                    "fecha": label,
                    "mes_label": label,
                    "rotacion": round(float(r.get("rotacion") or 0), 4),
                    "cheques": int(r.get("cheques") or 0),
                    "pax": int(r.get("pax") or 0),
                    "importe": 0,
                    "pax_promedio": None,
                })

            total = len(movimientos)
            return {
                "source_status": "SUCCESS" if total else "NO_DATA",
                "source_message": "Rotación mensual desde detalle canónico EDARSAHUB",
                "source": "Comercial_Inteligencia_VentasDetalleProducto",
                "movimientos": movimientos,
                "items": movimientos,
                "total": total,
                "page": 1,
                "limit": 12,
                "pages": 1 if total else 0,
                "periodo": {"inicio": fecha_ini, "fin": fecha_fin},
                "servidor": server.get("name"),
                "unidad": unidad_nombre,
            }

        order_sql = (
            "ORDER BY CASE WHEN TRY_CONVERT(BIGINT, numero_ticket) IS NULL THEN 1 ELSE 0 END, "
            "TRY_CONVERT(BIGINT, numero_ticket) ASC, numero_ticket ASC, fecha ASC"
        )
        if tipo == "pax":
            order_sql = "ORDER BY pax DESC, total_venta DESC, fecha ASC, numero_ticket ASC"
        elif tipo == "pax_promedio":
            order_sql = (
                "ORDER BY CASE WHEN pax > 0 THEN total_venta / pax ELSE 0 END DESC, "
                "pax DESC, total_venta DESC, numero_ticket ASC"
            )
        elif tipo == "ticket":
            order_sql = "ORDER BY total_venta DESC, fecha ASC, numero_ticket ASC"

        offset = (page - 1) * limit
        rows = _query_edarsahub_tablero(
            f"""
            WITH tickets AS (
                SELECT
                    id_transaccion,
                    numero_ticket,
                    MIN(COALESCE(fecha_hora, CAST(fecha_operacion AS DATETIME2))) AS fecha,
                    SUM(ISNULL(importe_neto,0)) AS total_venta,
                    MAX(ISNULL(pax,0)) AS pax,
                    COUNT(*) AS num_productos
                FROM dbo.Comercial_Inteligencia_VentasDetalleProducto WITH (NOLOCK)
                WHERE {filtro_base}
                GROUP BY id_transaccion, numero_ticket
            )
            SELECT
                numero_ticket,
                fecha,
                total_venta,
                pax,
                num_productos,
                CASE WHEN pax > 0 THEN total_venta / pax ELSE NULL END AS pax_promedio,
                COUNT(*) OVER() AS total_folios
            FROM tickets
            {order_sql}
            OFFSET {offset} ROWS FETCH NEXT {limit} ROWS ONLY
            """
        )

        total = int(rows[0].get("total_folios") or 0) if rows else 0
        movimientos = []
        for r in rows or []:
            fecha = r.get("fecha")
            fecha_str = (
                fecha.strftime("%Y-%m-%d %H:%M:%S")
                if hasattr(fecha, "strftime")
                else str(fecha)
            )
            movimientos.append({
                "folio": str(r.get("numero_ticket") or ""),
                "fecha": fecha_str,
                "importe": float(r.get("total_venta") or 0),
                "pax": int(r.get("pax") or 0),
                "pax_promedio": (
                    float(r.get("pax_promedio"))
                    if r.get("pax_promedio") is not None else None
                ),
                "num_productos": int(r.get("num_productos") or 0),
            })

        return {
            "source_status": "SUCCESS" if total > 0 else "NO_DATA",
            "source_message": "Folios consultados desde detalle canónico EDARSAHUB",
            "source": "Comercial_Inteligencia_VentasDetalleProducto",
            "movimientos": movimientos,
            "items": movimientos,
            "total": total,
            "page": page,
            "limit": limit,
            "pages": (total + limit - 1) // limit if total > 0 else 0,
            "periodo": {"inicio": fecha_ini, "fin": fecha_fin},
            "servidor": server.get("name"),
            "unidad": unidad_nombre,
        }

    except Exception as e:
        logging.exception(
            "[DETALLE_COMERCIAL_CANONICO] Error consultando detalle EDARSAHUB"
        )
        return {
            "source_status": "ERROR",
            "source_message": str(e)[:300],
            "source": "Comercial_Inteligencia_VentasDetalleProducto",
            "movimientos": [],
            "items": [],
            "total": 0,
            "page": page,
            "limit": limit,
            "pages": 0,
        }


# ============================================================================
# ENDPOINTS MIGRADOS FASE 5B-4G (Abril 2026)
# ============================================================================

@router.get("/comercial/precios-constantes/{server_id}")
async def ventas_precios_constantes(
    server_id: str,
    sucursal: str = Query(default=""),
    producto_id: str = Query(default=""),
    fecha_inicio: str = Query(default=""),
    fecha_fin: str = Query(default=""),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=100, le=500),
    current_user: Dict = Depends(get_current_user)
):
    """
    Precios constantes SQL-FIRST.

    FIX P1 2026-06-04:
    Lee exclusivamente desde Sync_Precios_Historicos en EDARSAHUB SQL.
    Prohibido conexión LIVE a SoftRestaurant/MPRO.
    """
    server = await get_server_by_id(server_id)
    if not server:
        raise HTTPException(status_code=404, detail="Servidor no encontrado")

    await validate_server_access_rbac(current_user, server_id)

    try:
        from .service import _query_edarsahub_tablero

        hoy = datetime.now()
        if not fecha_inicio:
            fecha_inicio = hoy.replace(day=1).strftime("%Y-%m-%d")
        if not fecha_fin:
            fecha_fin = hoy.strftime("%Y-%m-%d")

        offset = (page - 1) * limit

        filtros = [f"ServerID = '{server_id}'"]
        if sucursal and sucursal.upper() not in ("DEFAULT", "ALL", "TODAS"):
            filtros.append(f"SucursalID = '{sucursal}'")
        if producto_id:
            filtros.append(f"ProductoID = '{producto_id}'")

        filtros.append(f"FechaVigencia <= '{fecha_fin}'")
        filtros.append(f"(FechaFinVigencia IS NULL OR FechaFinVigencia >= '{fecha_inicio}')")

        where_sql = " AND ".join(filtros)

        query_total = f"""
        SELECT COUNT(*) AS total
        FROM Sync_Precios_Historicos
        WHERE {where_sql}
        """

        total_rows = _query_edarsahub_tablero(query_total)
        total = int(total_rows[0].get("total") or 0) if total_rows else 0

        query_data = f"""
        SELECT
            PrecioHistoricoID,
            ServerID,
            SucursalID,
            ProductoID,
            ProductoCodigo,
            ProductoNombre,
            FechaVigencia,
            FechaFinVigencia,
            PrecioBase,
            PrecioFinal,
            ImpuestoIncluido,
            TasaImpuesto,
            PrecioAnterior,
            VariacionPorcentaje,
            MotivosCambio,
            UsuarioModificacion,
            FechaSync
        FROM Sync_Precios_Historicos
        WHERE {where_sql}
        ORDER BY ProductoNombre ASC, FechaVigencia DESC
        OFFSET {offset} ROWS FETCH NEXT {limit} ROWS ONLY
        """

        rows = _query_edarsahub_tablero(query_data)

        precios = []
        for r in rows or []:
            fv = r.get("FechaVigencia")
            ff = r.get("FechaFinVigencia")
            fs = r.get("FechaSync")

            precios.append({
                "precio_historico_id": r.get("PrecioHistoricoID"),
                "server_id": r.get("ServerID"),
                "sucursal_id": r.get("SucursalID"),
                "producto_id": r.get("ProductoID"),
                "producto_codigo": r.get("ProductoCodigo"),
                "producto_nombre": r.get("ProductoNombre"),
                "fecha_vigencia": fv.strftime("%Y-%m-%d") if hasattr(fv, "strftime") else str(fv) if fv else None,
                "fecha_fin_vigencia": ff.strftime("%Y-%m-%d") if hasattr(ff, "strftime") else str(ff) if ff else None,
                "precio_base": float(r.get("PrecioBase") or 0),
                "precio_final": float(r.get("PrecioFinal") or 0),
                "impuesto_incluido": bool(r.get("ImpuestoIncluido")) if r.get("ImpuestoIncluido") is not None else None,
                "tasa_impuesto": float(r.get("TasaImpuesto") or 0),
                "precio_anterior": float(r.get("PrecioAnterior") or 0) if r.get("PrecioAnterior") is not None else None,
                "variacion_porcentaje": float(r.get("VariacionPorcentaje") or 0) if r.get("VariacionPorcentaje") is not None else None,
                "motivos_cambio": r.get("MotivosCambio"),
                "usuario_modificacion": r.get("UsuarioModificacion"),
                "fecha_sync": fs.strftime("%Y-%m-%d %H:%M:%S") if hasattr(fs, "strftime") else str(fs) if fs else None
            })

        return {
            "source_status": "SUCCESS" if total > 0 else "NO_DATA",
            "source_message": "Precios constantes consultados desde EDARSAHUB SQL",
            "source": "EDARSAHUB_SQL_V2",
            "data": precios,
            "precios": precios,
            "total": total,
            "page": page,
            "limit": limit,
            "pages": (total + limit - 1) // limit if total > 0 else 0,
            "periodo": {
                "inicio": fecha_inicio,
                "fin": fecha_fin
            },
            "servidor": server.get("name")
        }

    except Exception as e:
        logging.error("[PRECIOS_CONSTANTES_SQL_FIRST] Error: %s", e)
        return {
            "source_status": "ERROR",
            "source_message": str(e),
            "source": "EDARSAHUB_SQL_V2",
            "data": [],
            "precios": [],
            "total": 0,
            "page": page,
            "limit": limit,
            "pages": 0
        }


@router.get("/comercial/reporte-pax/{server_id}")
async def comercial_reporte_pax(
    server_id: str, 
    sucursal: str = Query(default=""),
    fecha_inicio: str = Query(default=""),
    fecha_fin: str = Query(default=""),
    current_user: Dict = Depends(get_current_user)
):
    raise HTTPException(
        status_code=410,
        detail={
            "success": False,
            "status": "deprecated",
            "code": "COMERCIAL_REPORTE_PAX_ENDPOINT_DEPRECATED",
            "message": (
                "Endpoint deshabilitado: dependía de "
                "Sync_PAX_Detalle, una fuente comercial "
                "paralela no autorizada."
            ),
        },
    )

    """
    Reporte de PAX (comensales) por sucursal.
    
    FASE DDL COMERCIAL: MIGRADO A SQL-FIRST
    Consulta tabla Sync_PAX_Detalle en EDARSAHUB.
    """
    from modules.comercial.cache_service import (
        SourceStatus, build_envelope_response
    )
    
    server = await get_server_by_id(server_id)
    if not server:
        return build_envelope_response(
            source_status=SourceStatus.ERROR,
            data={"pax_detalle": [], "resumen": {}},
            source_message="Servidor no encontrado"
        )
    
    # FASE 6-8: Validación centralizada de acceso
    await validate_server_access_rbac(current_user, server_id)
    
    # SQL-FIRST: Consultar tabla sincronizada
    try:
        import pymssql
        conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10)  # noqa: F821
        cursor = conn.cursor()
        
        # Determinar rango de fechas (default últimos 7 días)
        hoy = datetime.now().date()
        if fecha_inicio:
            f_inicio = datetime.strptime(fecha_inicio, '%Y-%m-%d').date()
        else:
            f_inicio = hoy - timedelta(days=7)
        
        if fecha_fin:
            f_fin = datetime.strptime(fecha_fin, '%Y-%m-%d').date()
        else:
            f_fin = hoy
        
        if sucursal:
            cursor.execute("""
                SELECT * FROM Sync_PAX_Detalle
                WHERE ServerID = %s AND SucursalID = %s 
                  AND FechaOperacion BETWEEN %s AND %s
                ORDER BY FechaOperacion DESC
            """, (server_id, sucursal, f_inicio, f_fin))
        else:
            cursor.execute("""
                SELECT * FROM Sync_PAX_Detalle
                WHERE ServerID = %s AND FechaOperacion BETWEEN %s AND %s
                ORDER BY SucursalNombre, FechaOperacion DESC
            """, (server_id, f_inicio, f_fin))
        
        rows = cursor.fetchall()
        cursor.close()
        conn.close()
        
        pax_detalle = []
        total_comensales = 0
        total_venta = 0
        
        for row in rows:
            comensales = int(row.get("NumeroComensales") or 0)
            venta = float(row.get("VentaCuenta") or 0)
            
            total_comensales += comensales
            total_venta += venta
            
            pax_detalle.append({
                "sucursal_id": row.get("SucursalID"),
                "sucursal_nombre": row.get("SucursalNombre"),
                "fecha": row.get("FechaOperacion").isoformat() if row.get("FechaOperacion") else None,
                "numero_comensales": comensales,
                "tipo_pax": row.get("TipoPAX") or "NORMAL",
                "venta_cuenta": venta,
                "consumo_promedio_pax": float(row.get("ConsumoPromedioPAX") or 0),
                "tiempo_mesa": int(row.get("TiempoMesa") or 0),
                "turno": row.get("Turno"),
                "dia_semana": row.get("DiaSemana"),
            })
        
        resumen = {
            "total_registros": len(pax_detalle),
            "total_comensales": total_comensales,
            "venta_total": total_venta,
            "consumo_promedio_global": total_venta / total_comensales if total_comensales > 0 else 0,
            "periodo": f"{f_inicio} a {f_fin}",
        }
        
        return build_envelope_response(
            source_status=SourceStatus.SUCCESS if pax_detalle else SourceStatus.SUCCESS,
            data={"pax_detalle": pax_detalle, "resumen": resumen},
            source_message=f"SQL-First: {len(pax_detalle)} registros desde Sync_PAX_Detalle",
            cache_used=False
        )
        
    except Exception as e:
        logging.error(f"[REPORTE_PAX] Error SQL: {e}")
        return build_envelope_response(
            source_status=SourceStatus.ERROR,
            data={"pax_detalle": [], "resumen": {}},
            source_message=f"Error consultando PAX: {str(e)}"
        )


# ============================================================================
# NOTA: Código legacy de reporte PAX eliminado (líneas 4211-4622)
# El endpoint ahora usa exclusivamente SQL-First vía EDARSAHUB.
# ============================================================================


# ============================================================================
# ENDPOINTS MIGRADOS FASE 5B-5B (Abril 2026)
# ============================================================================

@router.get("/comercial/dashboard/{server_id}")
async def comercial_dashboard(
    server_id: str, 
    sucursal: str = Query(default=""), 
    periodo: str = Query(default="dia"),  # dia, semana, mes
    meses: str = Query(default=""),  # "01,02,03" - Lista de meses separados por coma
    anio: str = Query(default=""),  # "2025" - Año específico (compatibilidad)
    anios: str = Query(default=""),  # "2025,2024" - Múltiples años separados por coma
    tipo_comparacion: str = Query(default="dias_equiv"),  # dias_equiv o mes_completo
    current_user: Dict = Depends(get_current_user)
):
    """
    Dashboard principal de ventas con KPIs y comparativos.
    Soporta SoftRestaurant y MPRO.
    Ahora soporta multiselección de meses y múltiples años.
    tipo_comparacion: 'dias_equiv' compara días 1-N vs días 1-N del período anterior
                      'mes_completo' compara vs el mes completo anterior
    
    RESPUESTA INCLUYE:
    - source_status: 'SUCCESS' | 'NO_DATA' | 'SOURCE_UNREACHABLE' | 'ERROR'
    - source_message: Mensaje descriptivo del estado
    """
    server = await get_server_by_id(server_id)
    if not server:
        return {
            "source_status": "ERROR",
            "source_message": "Servidor no encontrado en configuración",
            "kpis": None,
            "comparativo": None,
            "alertas": []
        }
    
    # FASE 6-8: Validación centralizada de acceso
    await validate_server_access_rbac(current_user, server_id)
    
    # ============================================================================
    # NOTA: La verificación de conectividad se realiza implícitamente cuando
    # se ejecutan las queries de datos reales. Si hay error de conexión, se
    # captura en el bloque except y se retorna SOURCE_UNREACHABLE.
    # ============================================================================
    
    try:
        # Calcular fechas según período con calendario local de México.
        hoy = datetime.now(ZoneInfo("America/Mexico_City"))
        
        # Obtener lista de años (priorizar 'anios' sobre 'anio')
        if anios:
            lista_anios = [int(a.strip()) for a in anios.split(',') if a.strip()]
        elif anio:
            lista_anios = [int(anio)]
        else:
            lista_anios = [hoy.year]
        
        # Si se proporcionan meses y años específicos, usar esos
        # BLINDAJE: Definir variables al inicio para evitar errores de variable no definida
        year = hoy.year  # Default: año actual
        mes_min = hoy.month
        mes_max = hoy.month
        lista_meses = [str(hoy.month)]  # Default para logging
        if periodo == "mes" and meses and lista_anios:
            lista_meses = [m.strip() for m in meses.split(',') if m.strip()]
            
            # Usar el año más reciente para la consulta principal
            year = max(lista_anios)
            
            # Para múltiples meses, calcular rango de fechas
            mes_min = min([int(m) for m in lista_meses])
            mes_max = max([int(m) for m in lista_meses])
            
            # Verificar si estamos consultando el mes actual
            es_mes_actual = (year == hoy.year and mes_max == hoy.month)
            
            fecha_ini = f"{year}-{str(mes_min).zfill(2)}-01"
            
            # ============= HOMOLOGACIÓN: Usar fecha_fin = AYER para mes actual (igual que Tablero Ejecutivo) =============
            if es_mes_actual:
                ayer = hoy - timedelta(days=1)
                fecha_fin = ayer.strftime('%Y-%m-%d')
                logging.info(f"Dashboard Comercial: Mes actual - usando fecha_fin=AYER ({fecha_fin}) para homologar con Tablero Ejecutivo")
            else:
                if mes_max == 12:
                    ultimo_dia = datetime(year + 1, 1, 1) - timedelta(days=1)
                else:
                    ultimo_dia = datetime(year, mes_max + 1, 1) - timedelta(days=1)
                fecha_fin = ultimo_dia.strftime('%Y-%m-%d')
            
            # Comparativos correctos para uno o varios meses.
            span_meses = mes_max - mes_min + 1
            dia_corte_actual = int(fecha_fin[-2:])

            # Mismo período del año anterior.
            fecha_ini_ano_ant = f"{year - 1}-{mes_min:02d}-01"
            if tipo_comparacion == "dias_equiv" and es_mes_actual:
                dia_ano_ant = min(
                    dia_corte_actual,
                    calendar.monthrange(year - 1, mes_max)[1],
                )
                fecha_fin_ano_ant = f"{year - 1}-{mes_max:02d}-{dia_ano_ant:02d}"
            else:
                fecha_fin_ano_ant = (
                    f"{year - 1}-{mes_max:02d}-"
                    f"{calendar.monthrange(year - 1, mes_max)[1]:02d}"
                )

            # Período inmediatamente anterior con la misma cantidad de meses.
            indice_inicio = year * 12 + (mes_min - 1)
            indice_inicio_ant = indice_inicio - span_meses
            indice_fin_ant = indice_inicio - 1
            anio_ini_ant, mes_ini_ant_0 = divmod(indice_inicio_ant, 12)
            anio_fin_ant, mes_fin_ant_0 = divmod(indice_fin_ant, 12)
            mes_ini_ant = mes_ini_ant_0 + 1
            mes_fin_ant = mes_fin_ant_0 + 1
            fecha_ini_ant = f"{anio_ini_ant}-{mes_ini_ant:02d}-01"
            if tipo_comparacion == "dias_equiv" and es_mes_actual:
                dia_fin_ant = min(
                    dia_corte_actual,
                    calendar.monthrange(anio_fin_ant, mes_fin_ant)[1],
                )
            else:
                dia_fin_ant = calendar.monthrange(anio_fin_ant, mes_fin_ant)[1]
            fecha_fin_ant = f"{anio_fin_ant}-{mes_fin_ant:02d}-{dia_fin_ant:02d}"

            logging.info(f"Comercial Dashboard (multiselección): {server['name']} - Meses: {lista_meses} Año: {year} ({fecha_ini} a {fecha_fin}) - Tipo: {tipo_comparacion}")
            
            # ============= GUARD CLAUSE: Rango invertido (primer día del mes actual) =============
            if fecha_fin < fecha_ini:
                logging.warning(f"Dashboard Comercial: Rango invertido detectado ({fecha_ini} a {fecha_fin}). Sin días cerrados del mes actual.")
                return {
                    "source_status": "NO_DATA",
                    "source_message": "Sin días cerrados del mes actual. La proyección iniciará cuando exista al menos un corte cerrado del mes.",
                    "server_name": server.get('name', 'Desconocido'),
                    "server_type": server.get('system_type', 'Desconocido'),
                    "fecha_inicio": fecha_ini,
                    "fecha_fin": fecha_ini,
                    "kpis": {
                        "ventas_periodo": 0,
                        "ticket_promedio": 0,
                        "cheques_total": 0,
                        "pax_total": 0,
                        "pax_promedio": 0,
                        "consumo_persona": 0,
                        "mesas_atendidas": 0,
                        "rotacion_mesas": 0,
                        "venta_por_hora": 0
                    },
                    "comparativo": {
                        "vs_periodo_anterior": 0,
                        "vs_ano_anterior": 0,
                        "vs_presupuesto": 0,
                        "tipo_comparacion": tipo_comparacion,
                        "motivo": "SIN_DIAS_CERRADOS_MES_ACTUAL"
                    },
                    "alertas": []
                }
            
        elif periodo == "dia":
            # CANONICO: "Hoy" comercial significa FechaOperacion activa de la
            # unidad, no fecha calendario. El sincronizador protegido
            # sync_comercial_abiertas_v2 persiste exactamente esta fecha.
            sucursal_operativa = _dashboard_unit_resolution_sucursal(
                server,
                sucursal,
            )

            unidad_operativa = resolve_unidad_by_server_sucursal(
                server_id,
                sucursal_operativa,
            ) or {}
            unidad_operativa_id = str(
                unidad_operativa.get("codigo")
                or unidad_operativa.get("id")
                or ""
            ).strip()

            if unidad_operativa_id:
                ventana_operativa = get_operational_window(
                    unidad_operativa_id,
                    hoy,
                )
                fecha_operacion_dia = ventana_operativa.fecha_operacion
                logging.info(
                    "[DASHBOARD-DIA-OPERATIVO] server=%s unidad=%s "
                    "fecha_operacion=%s metodo=%s",
                    str(server_id)[:8],
                    unidad_operativa_id,
                    fecha_operacion_dia,
                    ventana_operativa.metodo_fecha_operacion,
                )
            else:
                # Fallback conservador: no bloquear el dashboard si el catálogo
                # de unidades está temporalmente incompleto.
                fecha_operacion_dia = hoy.date()
                logging.warning(
                    "[DASHBOARD-DIA-OPERATIVO] No se resolvio unidad para "
                    "server=%s sucursal=%s; usando fecha calendario=%s",
                    str(server_id)[:8],
                    sucursal_operativa,
                    fecha_operacion_dia,
                )

            fecha_ini = fecha_operacion_dia.strftime('%Y-%m-%d')
            fecha_fin = fecha_ini

            fecha_ant = fecha_operacion_dia - timedelta(days=1)
            fecha_ini_ant = fecha_ant.strftime('%Y-%m-%d')
            fecha_fin_ant = fecha_ini_ant

            try:
                fecha_ano_ant = fecha_operacion_dia.replace(
                    year=fecha_operacion_dia.year - 1
                )
            except ValueError:
                fecha_ano_ant = fecha_operacion_dia.replace(
                    year=fecha_operacion_dia.year - 1,
                    day=28,
                )
            fecha_ini_ano_ant = fecha_ano_ant.strftime('%Y-%m-%d')
            fecha_fin_ano_ant = fecha_ini_ano_ant
        elif periodo == "semana":
            inicio_semana = hoy - timedelta(days=hoy.weekday())
            fecha_ini = inicio_semana.strftime('%Y-%m-%d')
            fecha_fin = hoy.strftime('%Y-%m-%d')
            fecha_ini_ant = (inicio_semana - timedelta(days=7)).strftime('%Y-%m-%d')
            fecha_fin_ant = (inicio_semana - timedelta(days=1)).strftime('%Y-%m-%d')
            try:
                fecha_ini_ano_ant = inicio_semana.replace(year=hoy.year - 1).strftime('%Y-%m-%d')
                fecha_fin_ano_ant = hoy.replace(year=hoy.year - 1).strftime('%Y-%m-%d')
            except ValueError:
                fecha_ini_ano_ant = f"{hoy.year - 1}-{str(hoy.month).zfill(2)}-01"
                fecha_fin_ano_ant = f"{hoy.year - 1}-{str(hoy.month).zfill(2)}-07"
        else:  # mes
            ayer_periodo = hoy - timedelta(days=1)
            fecha_ini = hoy.replace(day=1).strftime('%Y-%m-%d')
            fecha_fin = ayer_periodo.strftime('%Y-%m-%d')
            dia_actual = ayer_periodo.day
            logging.info(f"Dashboard Comercial período 'mes': usando fecha_fin=AYER ({fecha_fin}) para homologar con Tablero Ejecutivo")
            
            primer_dia_mes = hoy.replace(day=1)
            ultimo_dia_mes_ant = primer_dia_mes - timedelta(days=1)
            
            if tipo_comparacion == "dias_equiv":
                fecha_ini_ant = ultimo_dia_mes_ant.replace(day=1).strftime('%Y-%m-%d')
                dia_max_mes_ant = ultimo_dia_mes_ant.day
                dia_comparar = min(dia_actual - 1, dia_max_mes_ant)
                if dia_comparar < 1:
                    dia_comparar = 1
                fecha_fin_ant = ultimo_dia_mes_ant.replace(day=dia_comparar).strftime('%Y-%m-%d')
                
                try:
                    fecha_ini_ano_ant = hoy.replace(year=hoy.year - 1, day=1).strftime('%Y-%m-%d')
                    ano_ant_ultimo_dia = (datetime(hoy.year - 1, hoy.month + 1, 1) - timedelta(days=1)).day if hoy.month < 12 else 31
                    dia_ano_ant = min(dia_actual - 1, ano_ant_ultimo_dia)
                    if dia_ano_ant < 1:
                        dia_ano_ant = 1
                    fecha_fin_ano_ant = hoy.replace(year=hoy.year - 1, day=dia_ano_ant).strftime('%Y-%m-%d')
                except ValueError:
                    fecha_ini_ano_ant = f"{hoy.year - 1}-{str(hoy.month).zfill(2)}-01"
                    fecha_fin_ano_ant = f"{hoy.year - 1}-{str(hoy.month).zfill(2)}-28"
            else:
                fecha_ini_ant = ultimo_dia_mes_ant.replace(day=1).strftime('%Y-%m-%d')
                fecha_fin_ant = ultimo_dia_mes_ant.strftime('%Y-%m-%d')
                
                try:
                    fecha_ini_ano_ant = hoy.replace(year=hoy.year - 1, day=1).strftime('%Y-%m-%d')
                    if hoy.month == 12:
                        ultimo_dia_ano_ant = datetime(hoy.year, 1, 1) - timedelta(days=1)
                    else:
                        ultimo_dia_ano_ant = datetime(hoy.year - 1, hoy.month + 1, 1) - timedelta(days=1)
                    fecha_fin_ano_ant = ultimo_dia_ano_ant.strftime('%Y-%m-%d')
                except ValueError:
                    fecha_ini_ano_ant = f"{hoy.year - 1}-{str(hoy.month).zfill(2)}-01"
                    fecha_fin_ano_ant = f"{hoy.year - 1}-{str(hoy.month).zfill(2)}-28"
        
        logging.info(f"Comercial Dashboard: {server['name']} - Período: {periodo} ({fecha_ini} a {fecha_fin}) - Tipo: {tipo_comparacion}")
        logging.info(f"Comparación mes ant: {fecha_ini_ant} a {fecha_fin_ant}")
        logging.info(f"Comparación año ant: {fecha_ini_ano_ant} a {fecha_fin_ano_ant}")

        # HOY - CANONICO, ATOMICO Y TRANSVERSAL:
        # Todos los motores soportados leen la misma fotografia SQL que consume
        # Tablero Ejecutivo. "Hoy" nunca debe caer a KPIs cerrados por motor.
        if periodo == "dia" and is_supported_system_type(server.get('system_type')):
            # VENTAS DEL DIA: usar exactamente la misma fotografia SQL
            # Comercial_Ventas_Dia_Abiertas_v2 para SoftRestaurant y MPRO.
            # get_ventas_dia_abiertas() aplica el overlay atomico del snapshot
            # y evita mezclar fuentes cerradas/historicas con la operacion viva.
            from datetime import date as _date
            from modules.comercial_v2.repository_readonly import (
                get_ventas_dia_abiertas,
            )

            sucursal_resolver = _dashboard_unit_resolution_sucursal(
                server,
                sucursal,
            )

            unidad_hoy = resolve_unidad_by_server_sucursal(
                server_id,
                sucursal_resolver,
            ) or {}
            unidad_codigo_hoy = str(
                unidad_hoy.get("codigo")
                or unidad_hoy.get("unidad_negocio_id")
                or unidad_hoy.get("unidad_negocio_pk")
                or ""
            ).strip()

            # Leer la fotografia del dia por identidad de unidad canónica.
            # IMPORTANTE: server_id es topologia tecnica, no identidad comercial.
            # En MPRO el snapshot puede ser escrito por un API_LOCAL distinto al
            # servidor canonico del modulo, por lo que filtrar primero por
            # server_id deja fuera 130QRO/ORIGEN o puede cruzar unidades.
            filas_hoy = get_ventas_dia_abiertas(
                _date.fromisoformat(fecha_ini),
                None,
            )

            codigo_norm = unidad_codigo_hoy.strip().lower()
            fila_hoy = next(
                (
                    row for row in filas_hoy
                    if str(
                        row.get("unidad_negocio_codigo")
                        or row.get("unidad_negocio_id")
                        or ""
                    ).strip().lower() == codigo_norm
                ),
                None,
            ) if codigo_norm else None

            if fila_hoy:
                ventas_hoy = float(fila_hoy.get("total_estimado_dia") or 0)
                pax_hoy = (
                    int(fila_hoy.get("pax_abiertos") or 0)
                    + int(fila_hoy.get("pax_cerrados_dia") or 0)
                )
                cheques_hoy = (
                    int(fila_hoy.get("tickets_abiertos") or 0)
                    + int(fila_hoy.get("tickets_cerrados_dia") or 0)
                )
                ticket_promedio_hoy = (
                    ventas_hoy / cheques_hoy if cheques_hoy > 0 else 0
                )
                pax_promedio_hoy = (
                    ventas_hoy / pax_hoy if pax_hoy > 0 else 0
                )
                return {
                    "source_status": "SUCCESS",
                    "source_message": "Datos de Hoy desde snapshot atomico compartido",
                    "source_type": (
                        fila_hoy.get("_ventas_dia_source")
                        or "EDARSAHUB_SNAPSHOT_DIA"
                    ),
                    "server_name": server.get("name", "Desconocido"),
                    "server_type": server.get("system_type", "Desconocido"),
                    "fecha_inicio": fecha_ini,
                    "fecha_fin": fecha_fin,
                    "snapshot_timestamp": (
                        str(fila_hoy.get("snapshot_timestamp") or "")
                    ),
                    "sync_run_id": fila_hoy.get("sync_run_id"),
                    "kpis": {
                        "ventas_periodo": ventas_hoy,
                        "ticket_promedio": ticket_promedio_hoy,
                        "cheques_total": cheques_hoy,
                        "pax_total": pax_hoy,
                        "pax_promedio": pax_promedio_hoy,
                        "consumo_persona": pax_promedio_hoy,
                        "mesas_atendidas": cheques_hoy,
                        "rotacion_mesas": 0,
                        "venta_por_hora": 0,
                    },
                    "comparativo": {
                        "vs_periodo_anterior": None,
                        "vs_ano_anterior": None,
                        "vs_presupuesto": None,
                        "tipo_comparacion": tipo_comparacion,
                        "ventas_anterior": None,
                        "ventas_ano_anterior": None,
                    },
                    "alertas": [],
                }

            return {
                "source_status": "NO_DATA",
                "source_message": "Sin snapshot de Ventas del Dia para la unidad/fecha",
                "source_type": "EDARSAHUB_SNAPSHOT_DIA",
                "server_name": server.get("name", "Desconocido"),
                "server_type": server.get("system_type", "Desconocido"),
                "fecha_inicio": fecha_ini,
                "fecha_fin": fecha_fin,
                "kpis": {
                    "ventas_periodo": 0,
                    "ticket_promedio": 0,
                    "cheques_total": 0,
                    "pax_total": 0,
                    "pax_promedio": 0,
                    "consumo_persona": 0,
                    "mesas_atendidas": 0,
                    "rotacion_mesas": 0,
                    "venta_por_hora": 0,
                },
                "comparativo": {
                    "vs_periodo_anterior": None,
                    "vs_ano_anterior": None,
                    "vs_presupuesto": None,
                    "tipo_comparacion": tipo_comparacion,
                    "ventas_anterior": None,
                    "ventas_ano_anterior": None,
                },
                "alertas": [],
            }

        # FASE 3A.2: Migrado a helper centralizado
        if is_softrestaurant_system(server.get('system_type')):
            # Usar formato YYYYMMDD universal (funciona en cualquier configuración regional)
            f_ini = sql_fecha(fecha_ini, con_hora=False)
            f_fin = sql_fecha(fecha_fin, con_hora=False)
            f_ini_ant = sql_fecha(fecha_ini_ant, con_hora=False) if fecha_ini_ant != "PENDIENTE" else "PENDIENTE"
            f_fin_ant = sql_fecha(fecha_fin_ant, con_hora=False) if fecha_fin_ant != "PENDIENTE" else "PENDIENTE"
            f_ini_ano_ant = sql_fecha(fecha_ini_ano_ant, con_hora=False)
            f_fin_ano_ant = sql_fecha(fecha_fin_ano_ant, con_hora=False)
            
            # ============================================================================
            # FASE 1B-R1: ELIMINADO BLOQUE DE CONEXIÓN REMOTA PARA "ÚLTIMO DÍA CON VENTAS"
            # ============================================================================
            # PROHIBIDO: Abrir conexión remota a SoftRestaurant para obtener "último día"
            # Los datos deben venir exclusivamente de EDARSAHUB SQL
            # Si fecha_ini_ant == "PENDIENTE", se usa fecha_ini/fecha_fin sin ajustar
            # ============================================================================
            if fecha_ini_ant == "PENDIENTE":
                fecha_ini_ant = fecha_ini
                fecha_fin_ant = fecha_fin
                f_ini_ant = f_ini
                f_fin_ant = f_fin
            
            logging.info(f"[NO-LIVE] SoftRestaurant Query - Período: {f_ini} a {f_fin} (EDARSAHUB-ONLY)")
            
            # ============================================================================
            # FASE 7-FIX: EDARSAHUB COMO FUENTE PRINCIPAL
            # ============================================================================
            # PROBLEMA: Dashboard mostraba "Sin Datos" cuando servidor remoto fallaba
            # PERO EDARSAHUB sí tiene datos en vw_Comercial_KPIs_Diarios_v2_Runtime.
            #
            # SOLUCIÓN: Usar EDARSAHUB primero (igual que Tablero Ejecutivo).
            # MÁXIMA: EDARSAHUB SQL es el cerebro del sistema.
            # Solo ir a servidor remoto si EDARSAHUB no tiene datos.
            # ============================================================================
            
            from .service import get_dashboard_kpis_from_edarsahub
            
            # Intentar obtener datos de EDARSAHUB primero
            edarsahub_kpis = get_dashboard_kpis_from_edarsahub(
                server_id=server_id,
                fecha_ini=fecha_ini,
                fecha_fin=fecha_fin,
                fecha_ini_ant=fecha_ini_ant if fecha_ini_ant != "PENDIENTE" else None,
                fecha_fin_ant=fecha_fin_ant if fecha_fin_ant != "PENDIENTE" else None,
                fecha_ini_ano_ant=fecha_ini_ano_ant,
                fecha_fin_ano_ant=fecha_fin_ano_ant,
                sucursal_id=sucursal if sucursal else 'DEFAULT'
            )
            
            if edarsahub_kpis:
                # EDARSAHUB tiene datos - usar estos como fuente principal
                logging.info(f"[DASHBOARD-FIX] {server['name']}: Usando datos de EDARSAHUB (ventas=${edarsahub_kpis['ventas_periodo']:,.2f})")
                
                return {
                    "source_status": "SUCCESS",
                    "source_message": f"Datos consolidados de EDARSAHUB ({edarsahub_kpis['registros_consultados']} días)",
                    "source_type": edarsahub_kpis['source'],
                    "server_name": server.get('name', 'Desconocido'),
                    "server_type": server.get('system_type', 'Desconocido'),
                    "fecha_inicio": fecha_ini,
                    "fecha_fin": fecha_fin,
                    "kpis": {
                        "ventas_periodo": edarsahub_kpis['ventas_periodo'],
                        "ticket_promedio": edarsahub_kpis['ticket_promedio'],
                        "cheques_total": edarsahub_kpis['cheques_total'],
                        "pax_total": edarsahub_kpis['pax_total'],
                        "pax_promedio": edarsahub_kpis['pax_promedio'],
                        "consumo_persona": edarsahub_kpis['consumo_persona'],
                        "mesas_atendidas": edarsahub_kpis['mesas_atendidas'],
                        "rotacion_mesas": edarsahub_kpis['rotacion_mesas'],
                        "venta_por_hora": edarsahub_kpis['venta_por_hora']
                    },
                    "comparativo": {
                        "vs_periodo_anterior": edarsahub_kpis['vs_periodo_anterior'],
                        "vs_ano_anterior": edarsahub_kpis['vs_ano_anterior'],
                        "vs_presupuesto": edarsahub_kpis['vs_presupuesto'],
                        "tipo_comparacion": tipo_comparacion,
                        "ventas_anterior": edarsahub_kpis['ventas_anterior'],
                        "ventas_ano_anterior": edarsahub_kpis['ventas_ano_anterior']
                    },
                    "alertas": []
                }
            
            # Si EDARSAHUB no tiene datos, verificar si hay snapshot histórico (STALE)
            # ============================================================================
            # FASE 1B-R1: CORRECCIÓN NO-LIVE DASHBOARD
            # ============================================================================
            # PROHIBIDO: Abrir conexión remota a SoftRestaurant/MPRO/Enterprise
            # OBLIGATORIO: Retornar SIN_DATOS_EDARSAHUB o STALE_EDARSAHUB_SQL
            # ============================================================================
            logging.warning(f"[DASHBOARD-NO-LIVE] {server['name']}: EDARSAHUB sin datos vigentes, verificando snapshot histórico")
            
            # Buscar último snapshot válido en EDARSAHUB (aunque sea antiguo)
            from .service import get_last_valid_snapshot_edarsahub
            
            stale_snapshot = get_last_valid_snapshot_edarsahub(server_id)
            
            if stale_snapshot:
                # Hay datos históricos - retornar como STALE
                logging.info(f"[DASHBOARD-NO-LIVE] {server['name']}: Retornando datos STALE de {stale_snapshot['fecha_snapshot']}")
                
                return {
                    "source_status": "STALE_EDARSAHUB_SQL",
                    "source_message": f"Datos históricos de EDARSAHUB. Última sincronización: {stale_snapshot['fecha_snapshot']}. Datos pueden estar desactualizados.",
                    "source_type": "STALE_EDARSAHUB_SQL",
                    "server_name": server.get('name', 'Desconocido'),
                    "server_type": server.get('system_type', 'Desconocido'),
                    "fecha_inicio": fecha_ini,
                    "fecha_fin": fecha_fin,
                    "kpis": stale_snapshot.get('kpis'),
                    "comparativo": stale_snapshot.get('comparativo'),
                    "alertas": [{
                        "tipo": "warning",
                        "mensaje": f"Datos históricos. Última sincronización: {stale_snapshot['fecha_snapshot']}"
                    }]
                }
            
            # No hay datos en EDARSAHUB - retornar SIN_DATOS_EDARSAHUB
            # PROHIBIDO: Intentar conexión remota como fallback
            logging.warning(f"[DASHBOARD-NO-LIVE] {server['name']}: Sin datos en EDARSAHUB, retornando SIN_DATOS_EDARSAHUB")
            
            return {
                "source_status": "SIN_DATOS_EDARSAHUB",
                "source_message": f"No hay datos consolidados para {server['name']} en el período {fecha_ini} a {fecha_fin}. Verifique que la sincronización automática esté funcionando.",
                "source_type": "SIN_DATOS_EDARSAHUB",
                "server_name": server.get('name', 'Desconocido'),
                "server_type": server.get('system_type', 'Desconocido'),
                "fecha_inicio": fecha_ini,
                "fecha_fin": fecha_fin,
                "kpis": None,
                "comparativo": None,
                "alertas": [{
                    "tipo": "info",
                    "mensaje": "No hay datos consolidados en EDARSAHUB para este período. Verifique el estado de sincronización."
                }]
            }
        
        # FASE 3A.2: Migrado a helper centralizado
        elif is_mpro_system(server.get('system_type')):
            # ============================================================================
            # FASE 7-FIX: EDARSAHUB COMO FUENTE PRINCIPAL PARA MPRO
            # ============================================================================
            # MISMO FIX que SoftRestaurant: Usar EDARSAHUB primero.
            # MÁXIMA: EDARSAHUB SQL es el cerebro del sistema.
            # ============================================================================
            
            from .service import get_dashboard_kpis_from_edarsahub
            
            # Intentar obtener datos de EDARSAHUB primero
            edarsahub_kpis_mpro = get_dashboard_kpis_from_edarsahub(
                server_id=server_id,
                fecha_ini=fecha_ini,
                fecha_fin=fecha_fin,
                fecha_ini_ant=fecha_ini_ant if fecha_ini_ant != "PENDIENTE" else None,
                fecha_fin_ant=fecha_fin_ant if fecha_fin_ant != "PENDIENTE" else None,
                fecha_ini_ano_ant=fecha_ini_ano_ant if fecha_ini_ano_ant != "PENDIENTE" else None,
                fecha_fin_ano_ant=fecha_fin_ano_ant if fecha_fin_ano_ant != "PENDIENTE" else None,
                sucursal_id=sucursal if sucursal else 'DEFAULT'
            )
            
            if edarsahub_kpis_mpro:
                # EDARSAHUB tiene datos MPRO - usar estos como fuente principal
                logging.info(f"[DASHBOARD-FIX-MPRO] {server['name']}: Usando datos de EDARSAHUB (ventas=${edarsahub_kpis_mpro['ventas_periodo']:,.2f})")
                
                return {
                    "source_status": "SUCCESS",
                    "source_message": f"Datos consolidados de EDARSAHUB ({edarsahub_kpis_mpro['registros_consultados']} días)",
                    "source_type": edarsahub_kpis_mpro['source'],
                    "server_name": server.get('name', 'Desconocido'),
                    "server_type": server.get('system_type', 'Desconocido'),
                    "fecha_inicio": fecha_ini,
                    "fecha_fin": fecha_fin,
                    "kpis": {
                        "ventas_periodo": edarsahub_kpis_mpro['ventas_periodo'],
                        "ticket_promedio": edarsahub_kpis_mpro['ticket_promedio'],
                        "cheques_total": edarsahub_kpis_mpro['cheques_total'],
                        "pax_total": edarsahub_kpis_mpro['pax_total'],
                        "pax_promedio": edarsahub_kpis_mpro['pax_promedio'],
                        "consumo_persona": edarsahub_kpis_mpro['consumo_persona'],
                        "mesas_atendidas": edarsahub_kpis_mpro['mesas_atendidas'],
                        "rotacion_mesas": edarsahub_kpis_mpro['rotacion_mesas'],
                        "venta_por_hora": edarsahub_kpis_mpro['venta_por_hora']
                    },
                    "comparativo": {
                        "vs_periodo_anterior": edarsahub_kpis_mpro['vs_periodo_anterior'],
                        "vs_ano_anterior": edarsahub_kpis_mpro['vs_ano_anterior'],
                        "vs_presupuesto": edarsahub_kpis_mpro['vs_presupuesto'],
                        "tipo_comparacion": tipo_comparacion,
                        "ventas_anterior": edarsahub_kpis_mpro['ventas_anterior'],
                        "ventas_ano_anterior": edarsahub_kpis_mpro['ventas_ano_anterior']
                    },
                    "alertas": []
                }
            
            # Si EDARSAHUB no tiene datos, verificar si hay snapshot histórico (STALE)
            # ============================================================================
            # FASE 1B-R1: CORRECCIÓN NO-LIVE DASHBOARD MPRO
            # ============================================================================
            # PROHIBIDO: Abrir conexión remota a MPRO/Enterprise
            # OBLIGATORIO: Retornar SIN_DATOS_EDARSAHUB o STALE_EDARSAHUB_SQL
            # ============================================================================
            logging.warning(f"[DASHBOARD-NO-LIVE-MPRO] {server['name']}: EDARSAHUB sin datos vigentes, verificando snapshot histórico")
            
            # Buscar último snapshot válido en EDARSAHUB (aunque sea antiguo)
            from .service import get_last_valid_snapshot_edarsahub
            
            stale_snapshot_mpro = get_last_valid_snapshot_edarsahub(server_id)
            
            if stale_snapshot_mpro:
                # Hay datos históricos - retornar como STALE
                logging.info(f"[DASHBOARD-NO-LIVE-MPRO] {server['name']}: Retornando datos STALE de {stale_snapshot_mpro['fecha_snapshot']}")
                
                return {
                    "source_status": "STALE_EDARSAHUB_SQL",
                    "source_message": f"Datos históricos de EDARSAHUB. Última sincronización: {stale_snapshot_mpro['fecha_snapshot']}. Datos pueden estar desactualizados.",
                    "source_type": "STALE_EDARSAHUB_SQL",
                    "server_name": server.get('name', 'Desconocido'),
                    "server_type": server.get('system_type', 'Desconocido'),
                    "fecha_inicio": fecha_ini,
                    "fecha_fin": fecha_fin,
                    "kpis": stale_snapshot_mpro.get('kpis'),
                    "comparativo": stale_snapshot_mpro.get('comparativo'),
                    "alertas": [{
                        "tipo": "warning",
                        "mensaje": f"Datos históricos. Última sincronización: {stale_snapshot_mpro['fecha_snapshot']}"
                    }]
                }
            
            # No hay datos en EDARSAHUB - retornar SIN_DATOS_EDARSAHUB
            # PROHIBIDO: Intentar conexión remota como fallback
            logging.warning(f"[DASHBOARD-NO-LIVE-MPRO] {server['name']}: Sin datos en EDARSAHUB, retornando SIN_DATOS_EDARSAHUB")
            
            return {
                "source_status": "SIN_DATOS_EDARSAHUB",
                "source_message": f"No hay datos consolidados para {server['name']} en el período {fecha_ini} a {fecha_fin}. Verifique que la sincronización automática esté funcionando.",
                "source_type": "SIN_DATOS_EDARSAHUB",
                "server_name": server.get('name', 'Desconocido'),
                "server_type": server.get('system_type', 'Desconocido'),
                "fecha_inicio": fecha_ini,
                "fecha_fin": fecha_fin,
                "kpis": None,
                "comparativo": None,
                "alertas": [{
                    "tipo": "info",
                    "mensaje": "No hay datos consolidados en EDARSAHUB para este período. Verifique el estado de sincronización."
                }]
            }
        
        # Si llegamos aquí, el sistema no está soportado
        return {
            "source_status": "ERROR",
            "source_message": f"Tipo de sistema no soportado: {server.get('system_type', 'desconocido')}",
            "server_name": server.get('name', 'N/A'),
            "kpis": None,
            "comparativo": None,
            "alertas": []
        }
        
    except Exception as e:
        logging.error(f"Error en comercial dashboard: {e}")
        return {
            "source_status": "ERROR",
            "source_message": f"Error interno: {str(e)[:200]}",
            "server_name": server.get('name', 'N/A') if server else 'N/A',
            "kpis": None,
            "comparativo": None,
            "alertas": []
        }


__all__ = ['router']
            
