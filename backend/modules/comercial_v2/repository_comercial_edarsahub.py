from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService

# KPI visible de ventas = ventas_total con IVA incluido
# La propina se conserva separada en propinas_total.
# ventas_total = ventas_sin_propina en el contrato canónico.
"""
REPOSITORY EDARSAHUB - Comercial V2
===================================

Funciones de acceso a datos para las tablas Comercial_*_v2 en EDARSAHUB.
Incluye operaciones CRUD y funciones de sincronización.

IMPORTANTE:
- Este repositorio SOLO escribe en tablas con sufijo _v2
- NO toca las tablas existentes (Comercial_KPIs_Historico, etc.)
- Usa upsert idempotente basado en hash_origen

FIX 2026-05-26: Normalización automática de nombres (elimina acentos)
para prevenir duplicados por variantes de caracteres especiales.
"""

import os
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Dict, Any, Optional, List
import logging

from core.db import execute_sql_query
from core.text_normalizer import normalize_unidad_nombre, ensure_canonical_name
from .schemas import (
    KPIsDiariosV2,
    VentasDiaAbiertasV2,
    SyncLogV2,
    SyncStatus,
    ConnectionStatus,
    UnidadNegocioConfig,
    SistemaOrigen
)

logger = logging.getLogger(__name__)


# =============================================================================
# CONFIGURACIÓN EDARSAHUB
# =============================================================================

def _get_edarsahub_config() -> dict:
    from core.config.edarsahub_config import get_edarsahub_sql_config
    cfg = get_edarsahub_sql_config()
    return {
        'host': cfg.host,
        'port': cfg.port,
        'database': cfg.database,
        'username': cfg.user,
        'password': cfg.password,
    }


EDARSAHUB_CONFIG = _get_edarsahub_config()


def _execute_query(query: str, params: dict = None) -> List[Dict]:
    """Ejecuta una query en EDARSAHUB y retorna resultados"""
    try:
        result = execute_sql_query(
            EDARSAHUB_CONFIG['host'],
            EDARSAHUB_CONFIG['port'],
            EDARSAHUB_CONFIG['database'],
            EDARSAHUB_CONFIG['username'],
            EDARSAHUB_CONFIG['password'],
            query
        )
        return result or []
    except Exception as e:
        logger.error(f"Error ejecutando query EDARSAHUB: {e}")
        raise


# =============================================================================
# OBTENER CONFIGURACIÓN DE UNIDADES
# =============================================================================

def get_unidades_negocio_config() -> List[UnidadNegocioConfig]:
    """
    Obtiene las unidades activas desde el catálogo canónico.

    Identidad:
        dbo.Unidades_Negocio

    Conexión técnica:
        dbo.Servidores_Conexiones, mediante server_registry

    No deduce unidades por nombres y no contiene sucursales manuales.
    """
    from core.server_registry import list_unidades_negocio

    rows = list_unidades_negocio(active_only=True)
    if not rows:
        raise RuntimeError(
            "El catálogo canónico Unidades_Negocio no devolvió unidades activas"
        )

    configs: List[UnidadNegocioConfig] = []
    llaves = set()

    for row in rows:
        codigo = str(row.get("codigo") or "").strip()
        unidad_pk = str(row.get("id") or "").strip()
        nombre = str(row.get("nombre") or "").strip()
        server_id = str(row.get("server_id") or "").strip()
        sucursal_id = (
            str(row.get("sucursal_origen_id") or "").strip()
            or "DEFAULT"
        )
        system_type = str(row.get("system_type") or "").strip().upper()

        faltantes = [
            campo
            for campo, valor in (
                ("codigo", codigo),
                ("id", unidad_pk),
                ("nombre", nombre),
                ("server_id", server_id),
                ("system_type", system_type),
            )
            if not valor
        ]
        if faltantes:
            raise RuntimeError(
                f"Unidad canónica incompleta: codigo={codigo or 'VACIO'}, "
                f"faltantes={','.join(faltantes)}"
            )

        if "SOFT" in system_type:
            sistema = SistemaOrigen.SOFTRESTAURANT
        elif "MPRO" in system_type or "MANAG" in system_type:
            sistema = SistemaOrigen.MPRO
        else:
            logger.warning(
                "[COMERCIAL_V2] Omitiendo unidad con sistema no POS SQL en catálogo: "
                "unidad=%s, system_type=%s",
                codigo,
                system_type,
            )
            continue

        if sistema == SistemaOrigen.MPRO and sucursal_id == "DEFAULT":
            raise RuntimeError(
                f"Unidad MPRO sin sucursal_origen_id: {codigo}"
            )

        llave = (unidad_pk, sucursal_id)
        if llave in llaves:
            raise RuntimeError(
                f"Unidad/sucursal duplicada en catálogo: {codigo}/{sucursal_id}"
            )
        llaves.add(llave)

        configs.append(
            UnidadNegocioConfig(
                unidad_negocio_pk=unidad_pk,
                unidad_negocio_nombre=nombre,
                server_id=server_id,
                sucursal_id=sucursal_id,
                sucursal_nombre=nombre,
                sistema_origen=sistema,
                activo=True,
            )
        )

    return configs



def get_sucursales_mpro(server_id: str) -> List[Dict[str, str]]:
    """
    Compatibilidad temporal para consumidores antiguos.

    Las sucursales se obtienen desde Unidades_Negocio; no están escritas
    manualmente en el código.
    """
    from core.server_registry import list_unidades_negocio

    server_id = str(server_id or "").strip()
    if not server_id:
        raise ValueError("server_id es obligatorio")

    sucursales = []

    for row in list_unidades_negocio(active_only=True):
        row_server = str(row.get("server_id") or "").strip()
        system_type = str(row.get("system_type") or "").upper()
        sucursal_id = str(row.get("sucursal_origen_id") or "").strip()

        if row_server != server_id:
            continue
        if "MPRO" not in system_type and "MANAG" not in system_type:
            continue
        if not sucursal_id:
            raise RuntimeError(
                f"Unidad MPRO sin sucursal_origen_id: {row.get('codigo')}"
            )

        sucursales.append({
            "sucursal_id": sucursal_id,
            "nombre": str(row.get("nombre") or ""),
            "unidad_id": str(row.get("codigo") or ""),
            "unidad_negocio_pk": str(row.get("id") or ""),
        })

    if not sucursales:
        raise RuntimeError(
            f"No existen unidades MPRO activas para server_id={server_id}"
        )

    return sucursales



# =============================================================================
# OPERACIONES EN vw_Comercial_KPIs_Diarios_v2_Runtime
# =============================================================================

def upsert_kpi_diario(kpi: KPIsDiariosV2) -> Dict[str, Any]:

    """
    Inserta o actualiza un KPI diario en vw_Comercial_KPIs_Diarios_v2_Runtime.
    
    Lógica:
    1. Busca registro existente por (unidad_negocio_pk, sucursal_id, fecha_operacion)
    2. Si existe con mismo hash_origen → SKIP
    3. Si existe con diferente hash → UPDATE con version++
    4. Si no existe → INSERT
    
    FIX 2026-05-26: Normaliza automáticamente unidad_negocio_nombre para
    prevenir duplicados por acentos (ej: "MÉRIDA" -> "MERIDA").
    
    Retorna: {'action': 'INSERT'|'UPDATE'|'SKIP', 'id': uuid}
    """
    # NORMALIZACIÓN: Asegurar nombre canónico sin acentos
    nombre_normalizado = ensure_canonical_name(kpi.unidad_negocio_pk, kpi.unidad_negocio_nombre)
    sucursal_normalizada = normalize_unidad_nombre(kpi.sucursal_nombre) if kpi.sucursal_nombre else None

    # FIX 2026-06-08: Resolver código de unidad (unidad_negocio_id es NOT NULL en la tabla base)
    # V1.0-COMERCIAL-KPI-UNIDAD-CODIGO
    _unidad_info = UnidadesService.get_by_pk(kpi.unidad_negocio_pk)
    unidad_codigo = str(
        (_unidad_info or {}).get("codigo") or ""
    ).strip()
    if not unidad_codigo:
        raise ValueError(
            "Unidad comercial no encontrada para "
            f"unidad_negocio_pk={kpi.unidad_negocio_pk}"
        )

    # Contrato canónico: ventas visibles con IVA y sin propina.
    ventas_sin_propina = (
        kpi.ventas_sin_propina
        if kpi.ventas_sin_propina is not None
        else kpi.ventas_total
    )

    if abs(kpi.ventas_total - ventas_sin_propina) > Decimal("0.01"):
        raise ValueError(
            "Contrato de ventas inválido: ventas_total debe ser "
            "igual a ventas_sin_propina"
        )

    # Verificar si existe
    check_query = f"""
    SELECT id, hash_origen, version, fuente_original
    FROM dbo.Comercial_KPIs_Diarios_v2
    WHERE unidad_negocio_pk = '{kpi.unidad_negocio_pk}'
      AND sucursal_id = '{kpi.sucursal_id}'
      AND fecha_operacion = '{kpi.fecha_operacion.isoformat()}'
    """
    
    existing = _execute_query(check_query)
    
    if existing:
        record = existing[0]
        if record.get('hash_origen') == kpi.hash_origen and str(record.get('fuente_original') or '') == str(kpi.fuente_original):
            # Mismos datos, no actualizar
            return {'action': 'SKIP', 'id': record.get('id')}
        else:
            # Datos diferentes, actualizar
            new_version = (record.get('version') or 1) + 1
            update_query = f"""
            UPDATE dbo.Comercial_KPIs_Diarios_v2 SET
                ventas_total = {kpi.ventas_total},
                ventas_sin_propina = {ventas_sin_propina},
                propinas_total = {kpi.propinas_total},
                tickets_total = {kpi.tickets_total},
                pax_total = {kpi.pax_total},
                ticket_promedio = {kpi.ticket_promedio},
                pax_promedio = {kpi.pax_promedio},
                ventas_cerradas = {kpi.ventas_cerradas},
                ventas_abiertas = {kpi.ventas_abiertas},
                total_estimado_dia = {kpi.total_estimado_dia},
                es_corte_cerrado = {1 if kpi.es_corte_cerrado else 0},
                fuente_original = '{kpi.fuente_original}',
                hash_origen = '{kpi.hash_origen}',
                sync_run_id = '{kpi.sync_run_id}',
                fecha_ultima_actualizacion = SYSUTCDATETIME(),
                version = {new_version}
            WHERE id = '{record.get("id")}'
            """
            _execute_query(update_query)
            return {'action': 'UPDATE', 'id': record.get('id')}
    else:
        # No existe, insertar
        new_id = str(uuid.uuid4())
        insert_query = f"""
        INSERT INTO dbo.Comercial_KPIs_Diarios_v2 (
            id, unidad_negocio_pk, unidad_negocio_id, unidad_negocio_nombre, server_id, sucursal_id,
            sucursal_nombre, sistema_origen, fecha_operacion, anio, mes, dia,
            ventas_total, ventas_sin_propina,
            propinas_total, tickets_total, pax_total,
            ticket_promedio, pax_promedio, ventas_cerradas, ventas_abiertas, total_estimado_dia,
            es_venta_abierta, es_corte_cerrado, es_demo, activo,
            fuente_original, id_origen, hash_origen, sync_run_id,
            fecha_sincronizacion, fecha_alta, fecha_ultima_actualizacion, version
        ) VALUES (
            '{new_id}', 
            '{kpi.unidad_negocio_pk}', 
            '{unidad_codigo}',
            '{nombre_normalizado}',
            '{kpi.server_id}', 
            '{kpi.sucursal_id}',
            {f"'{sucursal_normalizada}'" if sucursal_normalizada else 'NULL'},
            '{kpi.sistema_origen}',
            '{kpi.fecha_operacion.isoformat()}',
            {kpi.anio}, {kpi.mes}, {kpi.dia},
            {kpi.ventas_total}, {ventas_sin_propina},
            {kpi.propinas_total},
            {kpi.tickets_total}, {kpi.pax_total},
            {kpi.ticket_promedio}, {kpi.pax_promedio},
            {kpi.ventas_cerradas}, {kpi.ventas_abiertas}, {kpi.total_estimado_dia},
            {1 if kpi.es_venta_abierta else 0},
            {1 if kpi.es_corte_cerrado else 0},
            {1 if kpi.es_demo else 0},
            {1 if kpi.activo else 0},
            '{kpi.fuente_original}',
            {f"'{kpi.id_origen}'" if kpi.id_origen else 'NULL'},
            '{kpi.hash_origen}',
            '{kpi.sync_run_id}',
            SYSUTCDATETIME(), SYSUTCDATETIME(), SYSUTCDATETIME(), 1
        )
        """
        _execute_query(insert_query)
        return {'action': 'INSERT', 'id': new_id}


def get_kpis_diarios_v2(
    unidad_negocio_pk: str,
    fecha_inicio: date,
    fecha_fin: date
) -> List[Dict]:
    """Lee KPIs diarios v2 para un rango de fechas"""
    query = f"""
    SELECT *
    FROM vw_Comercial_KPIs_Diarios_v2_Runtime
    WHERE unidad_negocio_pk = '{unidad_negocio_pk}'
      AND fecha_operacion BETWEEN '{fecha_inicio.isoformat()}' AND '{fecha_fin.isoformat()}'
      AND activo = 1
    ORDER BY fecha_operacion
    """
    return _execute_query(query)


# =============================================================================
# OPERACIONES EN Comercial_Ventas_Dia_Abiertas_v2
# =============================================================================

def _ventas_dia_supports_detalle_json() -> bool:
    rows = _execute_query(
        """
        SELECT CASE
            WHEN COL_LENGTH(
                'dbo.Comercial_Ventas_Dia_Abiertas_v2',
                'detalle_abiertas_json'
            ) IS NULL THEN 0 ELSE 1
        END AS disponible
        """
    )
    return bool(rows and int(rows[0].get("disponible") or 0) == 1)


def _nvarchar_literal(value: Optional[str]) -> str:
    if value is None:
        return "NULL"
    return "N'" + str(value).replace("'", "''") + "'"


def upsert_ventas_dia_abiertas(ventas: VentasDiaAbiertasV2) -> Dict[str, Any]:
    """
    Upsert de snapshot de ventas abiertas.
    Solo mantiene 1 registro por unidad (sobrescribe).

    REGLAS:
    1. El valor recibido, incluido cero, representa el resultado confirmado
       para la fecha_operativa indicada.
    2. Una fecha_operacion diferente siempre sustituye el snapshot anterior.
    3. BARRERA P0C: validar FechaOperacion contra get_operational_window().
    4. Un error de origen debe impedir llegar a este repositorio; nunca debe
       convertirse aquí en cero ni reutilizar ventas anteriores.
    """

    # V1.0-COMERCIAL-ABIERTAS-UNIDAD-CODIGO
    # La tabla de ventas abiertas conserva unidad_negocio_id
    # como código operativo durante V1.0.
    _unidad_info = UnidadesService.get_by_pk(
        ventas.unidad_negocio_pk
    )
    unidad_codigo = str(
        (_unidad_info or {}).get("codigo") or ""
    ).strip()

    if not unidad_codigo:
        raise ValueError(
            "No se pudo resolver el código comercial para "
            f"unidad_negocio_pk={ventas.unidad_negocio_pk}"
        )
    import logging
    import traceback
    logger = logging.getLogger(__name__)

    # V1.0-COMERCIAL-ABIERTAS-PROPINAS

    propinas_calculadas = (
        ventas.propinas_abiertas
        + ventas.propinas_cerradas_dia
    )

    if abs(
        ventas.propinas_total
        - propinas_calculadas
    ) > Decimal("0.01"):
        raise ValueError(
            "Contrato de propinas inválido: "
            f"propinas_total={ventas.propinas_total}, "
            f"calculado={propinas_calculadas}"
        )

    if abs(
        ventas.total_estimado_dia
        - ventas.ventas_abiertas
        - ventas.ventas_cerradas_dia
    ) > Decimal("0.01"):
        raise ValueError(
            "Contrato de ventas del día inválido: "
            "total_estimado_dia debe ser igual a "
            "ventas_abiertas + ventas_cerradas_dia"
        )



    # =========================================================================
    # BARRERA P0C: Validación de trazabilidad y FechaOperacion
    # =========================================================================
    caller_info = traceback.extract_stack()[-3] if len(traceback.extract_stack()) >= 3 else None
    caller_file = caller_info.filename if caller_info else "UNKNOWN"
    caller_func = caller_info.name if caller_info else "UNKNOWN"

    # VALIDACIÓN 1: Debe tener run_id válido
    if not ventas.sync_run_id or not ventas.sync_run_id.startswith("ABIERTA-"):
        logger.error(
            f"[BARRERA-P0C] BLOQUEADO: run_id inválido. "
            f"unidad={ventas.unidad_negocio_pk}, run_id={ventas.sync_run_id}, "
            f"caller={caller_file}::{caller_func}, pid={os.getpid()}"
        )
        return {
            'action': 'BLOCKED_INVALID_RUNID',
            'reason': f'run_id inválido: {ventas.sync_run_id}',
            'caller': f'{caller_file}::{caller_func}'
        }

    # VALIDACIÓN 2: FechaOperacion debe coincidir con get_operational_window()
    try:
        from core.utils.operational_window import get_operational_window
        resultado_ventana = get_operational_window(unidad_codigo)
        fecha_correcta = resultado_ventana.fecha_operacion
        fecha_recibida = ventas.fecha_operacion

        # Convertir a date si es necesario
        if hasattr(fecha_recibida, 'date'):
            fecha_recibida = fecha_recibida.date()
        if hasattr(fecha_correcta, 'date'):
            fecha_correcta = fecha_correcta.date()

        if str(fecha_recibida) != str(fecha_correcta):
            logger.error(
                f"[BARRERA-P0C] BLOQUEADO: FechaOperacion incorrecta. "
                f"unidad={ventas.unidad_negocio_pk}, "
                f"recibida={fecha_recibida}, correcta={fecha_correcta}, "
                f"run_id={ventas.sync_run_id}, "
                f"caller={caller_file}::{caller_func}, pid={os.getpid()}"
            )
            return {
                'action': 'BLOCKED_WRONG_FECHA',
                'reason': f'FechaOperacion incorrecta: recibida={fecha_recibida}, correcta={fecha_correcta}',
                'caller': f'{caller_file}::{caller_func}',
                'fecha_recibida': str(fecha_recibida),
                'fecha_correcta': str(fecha_correcta)
            }
    except Exception as e:
        logger.warning(f"[BARRERA-P0C] No se pudo validar FechaOperacion: {e}")

    # Log diagnóstico obligatorio con call stack
    logger.info(
        f"[UPSERT-DIAG] unidad={ventas.unidad_negocio_pk}, "
        f"fecha_op={ventas.fecha_operacion}, "
        f"total=${ventas.total_estimado_dia:,.2f}, "
        f"fuente={ventas.fuente_original}, "
        f"run_id={ventas.sync_run_id}, "
        f"pid={os.getpid()}, "
        f"caller={caller_file}::{caller_func}"
    )

    # =================================================================
    # GUARD RAIL P0.H (REPOSITORY): BLOQUEAR FECHA FUTURA
    # Esta es la ÚLTIMA línea de defensa antes de escribir en SQL
    # =================================================================
    import pytz
    mexico_tz = pytz.timezone('America/Mexico_City')
    fecha_hoy_mx = datetime.now(mexico_tz).date()

    if ventas.fecha_operacion > fecha_hoy_mx:
        logger.error(
            f"[UPSERT-GUARD-RAIL] ⛔ BLOQUEADO: fecha_operacion={ventas.fecha_operacion} > "
            f"fecha_hoy={fecha_hoy_mx}. Unidad={ventas.unidad_negocio_pk}, run_id={ventas.sync_run_id}"
        )
        return {
            'action': 'BLOCKED_FUTURE_DATE',
            'reason': f'fecha_operacion futura: {ventas.fecha_operacion} > {fecha_hoy_mx}',
            'unidad': ventas.unidad_negocio_pk
        }

    detalle_json_supported = _ventas_dia_supports_detalle_json()
    detalle_json_sql = _nvarchar_literal(ventas.detalle_abiertas_json)
    detalle_update_fragment = ""
    if detalle_json_supported and ventas.detalle_abiertas_json is not None:
        detalle_update_fragment = (
            ",\n            detalle_abiertas_json = "
            + detalle_json_sql
        )
    detalle_insert_column = (
        ", detalle_abiertas_json"
        if detalle_json_supported
        else ""
    )
    detalle_insert_value = (
        ", " + detalle_json_sql
        if detalle_json_supported
        else ""
    )

    # Verificar si existe y obtener valores actuales
    check_query = f"""
    SELECT id, total_estimado_dia, fecha_operacion, sync_run_id
    FROM dbo.Comercial_Ventas_Dia_Abiertas_v2
    WHERE unidad_negocio_id = '{unidad_codigo}'
      AND sucursal_id = '{ventas.sucursal_id}'
    """

    existing = _execute_query(check_query)

    if existing:
        record_id = existing[0].get('id')
        existing_total = float(existing[0].get('total_estimado_dia') or 0)
        existing_fecha = str(existing[0].get('fecha_operacion'))
        new_fecha = str(ventas.fecha_operacion)

        # =================================================================
        # REGLA 1: Si la fecha_operacion es DIFERENTE, SIEMPRE actualizar
        # Esto permite corregir datos con fecha incorrecta
        # =================================================================
        if existing_fecha != new_fecha:
            logger.warning(
                f"[UPSERT-FECHA] {ventas.unidad_negocio_pk}: Actualizando fecha "
                f"{existing_fecha} -> {new_fecha}, "
                f"total existente=${existing_total:,.2f}, nuevo=${ventas.total_estimado_dia:,.2f}"
            )
            # Continuar con UPDATE (no retornar)

        # El cero confirmado para la misma fecha operativa también se
        # persiste. La validación de SOURCE_ERROR ocurre antes del repositorio.
        if (
            existing_fecha == new_fecha
            and ventas.total_estimado_dia == 0
            and existing_total > 0
        ):
            logger.info(
                "[UPSERT-CERO-CONFIRMADO] %s: "
                "actualizando misma fecha %s de $%s a $0.00",
                ventas.unidad_negocio_pk,
                new_fecha,
                f"{existing_total:,.2f}",
            )

        update_query = f"""
        UPDATE dbo.Comercial_Ventas_Dia_Abiertas_v2 SET
            server_id = '{ventas.server_id}',
            snapshot_timestamp = '{ventas.snapshot_timestamp.isoformat()}',
            fecha_operacion = '{ventas.fecha_operacion.isoformat()}',
            ventas_abiertas = {ventas.ventas_abiertas},
            tickets_abiertos = {ventas.tickets_abiertos},
            pax_abiertos = {ventas.pax_abiertos},
            propinas_abiertas = {ventas.propinas_abiertas},
            ventas_cerradas_dia = {ventas.ventas_cerradas_dia},
            tickets_cerrados_dia = {ventas.tickets_cerrados_dia},
            pax_cerrados_dia = {ventas.pax_cerrados_dia},
            propinas_cerradas_dia = {ventas.propinas_cerradas_dia},
            total_estimado_dia = {ventas.total_estimado_dia},
            propinas_total = {ventas.propinas_total},
            fuente_original = '{ventas.fuente_original}',
            sync_run_id = '{ventas.sync_run_id}'{detalle_update_fragment},
            fecha_ultima_actualizacion = SYSUTCDATETIME()
        WHERE id = '{record_id}'
        """
        _execute_query(update_query)
        logger.info(f"[UPSERT] UPDATE {ventas.unidad_negocio_pk}: ${ventas.total_estimado_dia:,.2f}, fecha={ventas.fecha_operacion}")
        return {'action': 'UPDATE', 'id': record_id}
    else:
        new_id = str(uuid.uuid4())
        insert_query = f"""
        INSERT INTO dbo.Comercial_Ventas_Dia_Abiertas_v2 (
            id, unidad_negocio_id, unidad_negocio_nombre, server_id, sucursal_id,
            sucursal_nombre, sistema_origen, snapshot_timestamp, fecha_operacion,
            ventas_abiertas, tickets_abiertos, pax_abiertos,
            propinas_abiertas,
            ventas_cerradas_dia, tickets_cerrados_dia, pax_cerrados_dia,
            propinas_cerradas_dia,
            total_estimado_dia, propinas_total,
            fuente_original, sync_run_id{detalle_insert_column}, fecha_ultima_actualizacion
        ) VALUES (
            '{new_id}',
            '{unidad_codigo}',
            '{ventas.unidad_negocio_nombre}',
            '{ventas.server_id}',
            '{ventas.sucursal_id}',
            {f"'{ventas.sucursal_nombre}'" if ventas.sucursal_nombre else 'NULL'},
            '{ventas.sistema_origen}',
            '{ventas.snapshot_timestamp.isoformat()}',
            '{ventas.fecha_operacion.isoformat()}',
            {ventas.ventas_abiertas}, {ventas.tickets_abiertos}, {ventas.pax_abiertos},
            {ventas.propinas_abiertas},
            {ventas.ventas_cerradas_dia}, {ventas.tickets_cerrados_dia}, {ventas.pax_cerrados_dia},
            {ventas.propinas_cerradas_dia},
            {ventas.total_estimado_dia}, {ventas.propinas_total},
            '{ventas.fuente_original}',
            '{ventas.sync_run_id}'{detalle_insert_value},
            SYSUTCDATETIME()
        )
        """
        _execute_query(insert_query)
        logger.info(f"[UPSERT] INSERT {ventas.unidad_negocio_pk}: ${ventas.total_estimado_dia:,.2f}")
        return {'action': 'INSERT', 'id': new_id}


# =============================================================================
# OPERACIONES EN Comercial_SyncLog_v2
# =============================================================================

def insert_sync_log(log: SyncLogV2) -> str:
    """Inserta un registro en el log de sincronización"""
    new_id = str(uuid.uuid4())
    
    insert_query = f"""
    INSERT INTO Comercial_SyncLog_v2 (
        id, run_id, run_timestamp, run_type,
        unidad_negocio_id, server_id, sucursal_id,
        fecha_inicio, fecha_fin,
        status, records_processed, records_inserted, records_updated, 
        records_skipped, records_errored,
        error_code, error_message, duration_seconds, source_connection_status,
        created_at
    ) VALUES (
        '{new_id}',
        '{log.run_id}',
        SYSUTCDATETIME(),
        '{log.run_type}',
        {f"'{log.unidad_negocio_pk}'" if log.unidad_negocio_pk else 'NULL'},
        {f"'{log.server_id}'" if log.server_id else 'NULL'},
        {f"'{log.sucursal_id}'" if log.sucursal_id else 'NULL'},
        {f"'{log.fecha_inicio.isoformat()}'" if log.fecha_inicio else 'NULL'},
        {f"'{log.fecha_fin.isoformat()}'" if log.fecha_fin else 'NULL'},
        '{log.status}',
        {log.records_processed},
        {log.records_inserted},
        {log.records_updated},
        {log.records_skipped},
        {log.records_errored},
        {f"'{log.error_code}'" if log.error_code else 'NULL'},
        {f"'{str(log.error_message)[:500]}'" if log.error_message else 'NULL'},
        {log.duration_seconds if log.duration_seconds else 'NULL'},
        {f"'{log.source_connection_status}'" if log.source_connection_status else 'NULL'},
        SYSUTCDATETIME()
    )
    """
    _execute_query(insert_query)
    return new_id


def get_last_sync_log(unidad_negocio_pk: str) -> Optional[Dict]:
    """Obtiene el último log de sincronización para una unidad"""
    query = f"""
    SELECT TOP 1 *
    FROM Comercial_SyncLog_v2
    WHERE unidad_negocio_pk = '{unidad_negocio_pk}'
    ORDER BY run_timestamp DESC
    """
    result = _execute_query(query)
    return result[0] if result else None


# =============================================================================
# ESTADÍSTICAS Y VERIFICACIÓN
# =============================================================================

def get_stats_kpis_diarios_v2() -> Dict[str, Any]:
    """Obtiene estadísticas de la tabla KPIs Diarios v2"""
    query = """
    SELECT 
        COUNT(*) as total_registros,
        COUNT(DISTINCT unidad_negocio_pk) as total_unidades,
        MIN(fecha_operacion) as fecha_min,
        MAX(fecha_operacion) as fecha_max,
        SUM(ventas_total) as ventas_totales
    FROM vw_Comercial_KPIs_Diarios_v2_Runtime
    WHERE activo = 1
    """
    result = _execute_query(query)
    return result[0] if result else {}


def get_stats_by_unidad_v2() -> List[Dict]:
    """Obtiene estadísticas agrupadas por unidad"""
    query = """
    SELECT 
        unidad_negocio_pk,
        unidad_negocio_nombre,
        sistema_origen,
        COUNT(*) as registros,
        MIN(fecha_operacion) as desde,
        MAX(fecha_operacion) as hasta,
        SUM(ventas_total) as ventas_totales
    FROM vw_Comercial_KPIs_Diarios_v2_Runtime
    WHERE activo = 1
    GROUP BY unidad_negocio_pk, unidad_negocio_nombre, sistema_origen
    ORDER BY unidad_negocio_pk
    """
    return _execute_query(query)
