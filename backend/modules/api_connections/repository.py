from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Repositorio de Conexiones API Locales
=====================================
ARQUITECTURA:
- Fuente primaria de verdad: EDARSAHUB SQL (tabla Servidores_Conexiones)
- MongoDB: Solo caché/log/estado auxiliar (NO autoritativo)
- Sincronización: EDARSAHUB SQL → MongoDB (nunca al revés)

REGLAS:
1. Toda escritura va primero a EDARSAHUB SQL
2. Si EDARSAHUB SQL falla, NO se guarda en MongoDB
3. Si MongoDB falla después de EDARSAHUB SQL, la operación es exitosa
4. Toda operación se registra en Servidores_Conexiones_Log
5. Se respetan usuarios, roles y alcance por empresa/sucursal
"""

import logging
import os
import json
import uuid
from typing import List, Dict, Optional, Any, Tuple
from datetime import datetime, timezone
from urllib.parse import urlsplit
from core.connections.edarsahub_writer_connection import (
    open_validated_writer_connection,
)
from core.sql_first.connection_factory import get_edarsahub_pymssql_connection


def _validate_api_id(api_id: Any) -> str:
    """Valida identificador de conexión API (UUID canónico o mongodb_id histórico)."""
    if not isinstance(api_id, str):
        raise ValueError("VALIDATION_ERROR: Identificador de conexión API inválido.")
    clean = api_id.strip()
    if not clean or len(clean) > 100 or any(ord(ch) < 32 for ch in clean):
        raise ValueError("VALIDATION_ERROR: Identificador de conexión API inválido.")
    return clean


def _sql_fetch_all(query: str, params: Tuple[Any, ...] = ()) -> List[Dict]:
    """Ejecuta lectura SQL parametrizada sobre la factoría canónica sin ocultar errores."""
    conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10, profile="default")
    cur = None
    try:
        cur = conn.cursor(as_dict=True)
        cur.execute(query, params)
        rows = cur.fetchall() or []
        return [dict(row) for row in rows]
    finally:
        if cur is not None:
            try:
                cur.close()
            except Exception:
                pass
        try:
            conn.close()
        except Exception:
            pass


def _sql_execute_write(query: str, params: Tuple[Any, ...] = ()) -> int:
    """Ejecuta escritura SQL parametrizada sobre la factoría writer validada."""
    conn, _identity = open_validated_writer_connection()
    cur = None
    try:
        cur = conn.cursor(as_dict=True)
        cur.execute("SET XACT_ABORT ON")
        cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        cur.execute(query, params)
        rowcount = int(cur.rowcount or 0)
        conn.commit()
        return rowcount
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        if cur is not None:
            try:
                cur.close()
            except Exception:
                pass
        try:
            conn.close()
        except Exception:
            pass


# Referencia a MongoDB (solo compatibilidad legacy, NO autoritativo)
_db = None


def init_api_connections_repository(database) -> None:
    """Inicializa el repositorio (fuente única y autoritativa: EDARSAHUB SQL)."""
    global _db
    _db = database
    logging.info("[API_CONNECTIONS] Repositorio inicializado - Fuente primaria: EDARSAHUB SQL")


_SENSITIVE_AUDIT_KEYS = (
    'password',
    'passwd',
    'pwd',
    'api_key',
    'api_key_encrypted',
    'password_encrypted',
    'secret',
    'token',
    'authorization',
)


def _sanitize_audit_value(value: Any) -> Any:
    if isinstance(value, dict):
        return _sanitize_audit_payload(value)
    if isinstance(value, list):
        return [_sanitize_audit_value(item) for item in value]
    return value


def _sanitize_audit_payload(payload: Optional[Dict]) -> Dict:
    """Elimina secretos en texto claro de forma recursiva antes de persistir en bitácora SQL."""
    if not isinstance(payload, dict):
        return {}
    sanitized = {}
    for k, v in payload.items():
        key_lower = str(k or '').lower()
        if any(marker in key_lower for marker in _SENSITIVE_AUDIT_KEYS):
            sanitized[k] = '***REDACTED***' if v else ''
        else:
            sanitized[k] = _sanitize_audit_value(v)
    return sanitized


def _encrypt_api_key_fail_closed(raw_api_key: Optional[str]) -> Optional[str]:
    """
    Cifra api_key usando core.secret_manager en modo estrictamente fail-closed.

    - Si viene vacío o enmascarado (***CONFIGURED***, ********, etc.) retorna None.
    - Si falla el cifrado o SERVER_SECRET_KEY no está configurada (texto plano),
      rechaza el almacenamiento sin exponer el secreto.
    """
    if raw_api_key is None:
        return None
    value = str(raw_api_key).strip()
    if not value or value == '***CONFIGURED***':
        return None

    from core.secret_manager import (
        encrypt_secret,
        is_encrypted_secret,
        should_preserve_existing_secret,
    )

    if should_preserve_existing_secret(value):
        return None
    if is_encrypted_secret(value):
        return value

    try:
        encrypted = encrypt_secret(value)
    except Exception as exc:
        logging.error(
            "[API_CONNECTIONS][SECRET] Falló cifrado de credencial (%s); almacenamiento rechazado",
            type(exc).__name__,
        )
        raise RuntimeError(
            "SECRET_ENCRYPTION_FAILED: No se pudo cifrar la credencial; almacenamiento rechazado."
        ) from None

    if not encrypted or not is_encrypted_secret(encrypted) or encrypted == value:
        logging.error(
            "[API_CONNECTIONS][SECRET] Cifrado no disponible o produjo texto plano; almacenamiento rechazado"
        )
        raise RuntimeError(
            "SECRET_ENCRYPTION_FAILED: No se pudo cifrar la credencial; almacenamiento rechazado."
        )

    return encrypted


def _log_operation(servidor_id: str, accion: str, datos_anteriores: Dict, datos_nuevos: Dict, usuario: str) -> bool:
    """
    Registra operación en la bitácora Servidores_Conexiones_Log sin secretos.
    Retorna True si el log fue exitoso.
    """
    try:
        clean_id = _validate_api_id(str(servidor_id))
        datos_ant_json = json.dumps(_sanitize_audit_payload(datos_anteriores), default=str)
        datos_new_json = json.dumps(_sanitize_audit_payload(datos_nuevos), default=str)

        query = """
        INSERT INTO dbo.Servidores_Conexiones_Log
        (servidor_id, accion, datos_anteriores, datos_nuevos, usuario, fecha, ip_origen)
        VALUES (%s, %s, %s, %s, %s, GETDATE(), 'API_SERVER')
        """
        _sql_execute_write(
            query,
            (clean_id, str(accion), datos_ant_json, datos_new_json, str(usuario or "system")),
        )
        logging.info("[API_CONNECTIONS][LOG] %s registrado para %s", accion, clean_id)
        return True
    except Exception as e:
        logging.error("[API_CONNECTIONS][LOG_ERROR] Error registrando bitácora (%s)", type(e).__name__)
        return False


def _sql_row_to_api_dict(row: Dict) -> Dict:
    """
    Convierte una fila de Servidores_Conexiones (tipo API_LOCAL) al formato de respuesta.
    """
    # Descifrar API key si está cifrada
    api_key_encrypted = row.get('api_key_encrypted', '')
    api_key_decrypted = ''
    if api_key_encrypted:
        try:
            from core.secret_manager import decrypt_secret, is_encrypted_secret
            if is_encrypted_secret(api_key_encrypted):
                api_key_decrypted = decrypt_secret(api_key_encrypted)
            else:
                api_key_decrypted = api_key_encrypted
        except Exception as e:
            logging.warning("[API_CONNECTIONS] Error descifrando API key (%s)", type(e).__name__)
            api_key_decrypted = ''  # No exponer el valor cifrado

    # Parsear campos JSON
    def parse_json(val):
        if val is None:
            return None
        if isinstance(val, (list, dict)):
            return val
        try:
            return json.loads(val) if val else None
        except Exception:
            return None

    # API-SEC1: NO exponer api_key descifrada en el listado
    # Solo indicar si existe o no
    api_key_masked = '***CONFIGURED***' if api_key_decrypted else ''

    return {
        'id': str(row.get('id', '')),
        'mongodb_id': row.get('mongodb_id'),
        'EmpresaID': row.get('EmpresaID'),
        'name': row.get('nombre', ''),
        'url': row.get('api_url', ''),
        'api_key': api_key_masked,  # API-SEC1: Enmascarado por seguridad
        'tipo': row.get('system_type', 'MPRO'),
        'tipo_conexion': row.get('tipo_conexion', 'API_LOCAL'),
        'servidor_padre': row.get('host', ''),
        'servidor_padre_id': row.get('empresa_id', ''),
        'sucursal_destino': row.get('database_name', ''),
        'solo_ventas_dia': bool(row.get('solo_ventas_dia', False)),
        'queries_configured': any(
            bool(str(row.get(field) or '').strip())
            for field in ('query_ventas', 'query_inventario', 'query_movimientos')
        ),
        'activo': bool(row.get('activo', True)),
        'visible_en_operaciones': bool(row.get('visible_en_operaciones', False)),
        'config': parse_json(row.get('sucursales')),
        'created_at': row.get('created_at'),
        'updated_at': row.get('updated_at'),
        'created_by': row.get('created_by'),
        'updated_by': row.get('updated_by'),
        'source': 'EDARSAHUB_SQL'
    }


# ============================================================================
# LECTURA - SIEMPRE DESDE EDARSAHUB SQL (PARAMETRIZADO, FAIL-CLOSED)
# ============================================================================

def list_api_connections_sql(include_inactive: bool = False) -> List[Dict]:
    """
    Lista conexiones API desde EDARSAHUB SQL (fuente primaria).
    Propaga errores reales de SQL para evitar falsos vacíos.
    """
    try:
        if include_inactive:
            query = """
            SELECT
                sc.*,
                CASE WHEN EXISTS (
                    SELECT 1
                    FROM dbo.Sistema_EmpresasServidores ses
                    WHERE ses.ServidorID = sc.id
                      AND ses.RolConexion = 'VENTAS_DIA_API_LOCAL'
                      AND ses.Activo = 1
                ) THEN CAST(1 AS bit) ELSE CAST(0 AS bit) END AS solo_ventas_dia
            FROM dbo.Servidores_Conexiones sc
            WHERE sc.tipo_conexion = 'API_LOCAL'
              AND (sc.activo = 1 OR NOT EXISTS (
                  SELECT 1 FROM dbo.Servidores_Conexiones_Log AS baja
                  WHERE baja.servidor_id = sc.id
                    AND baja.accion = 'DELETE'
                    AND baja.ip_origen = 'API_SERVER'
                    AND baja.fecha >= sc.updated_at
              ))
            ORDER BY sc.nombre
            """
        else:
            query = """
            SELECT
                sc.*,
                CASE WHEN EXISTS (
                    SELECT 1
                    FROM dbo.Sistema_EmpresasServidores ses
                    WHERE ses.ServidorID = sc.id
                      AND ses.RolConexion = 'VENTAS_DIA_API_LOCAL'
                      AND ses.Activo = 1
                ) THEN CAST(1 AS bit) ELSE CAST(0 AS bit) END AS solo_ventas_dia
            FROM dbo.Servidores_Conexiones sc
            WHERE sc.tipo_conexion = 'API_LOCAL'
              AND sc.activo = 1
            ORDER BY sc.nombre
            """
        results = _sql_fetch_all(query, ())
        apis = [_sql_row_to_api_dict(row) for row in results]
        logging.info("[API_CONNECTIONS] Listadas %d conexiones desde EDARSAHUB SQL", len(apis))
        return apis
    except Exception as e:
        logging.error("[API_CONNECTIONS] Error listando desde SQL (%s)", type(e).__name__)
        raise RuntimeError("Error accediendo a EDARSAHUB SQL") from None


async def list_api_connections(include_inactive: bool = False) -> List[Dict]:
    """
    Lista todas las conexiones API.
    FUENTE: EDARSAHUB SQL (primaria y única autoritativa).
    """
    return list_api_connections_sql(include_inactive)


def get_api_connection_sql(api_id: str) -> Optional[Dict]:
    """
    Obtiene una conexión API por ID canónico o histórico desde EDARSAHUB SQL.
    Propaga errores reales de SQL para evitar falsos 404.
    """
    clean_id = _validate_api_id(api_id)
    try:
        query = """
        SELECT
            sc.*,
            CASE WHEN EXISTS (
                SELECT 1
                FROM dbo.Sistema_EmpresasServidores ses
                WHERE ses.ServidorID = sc.id
                  AND ses.RolConexion = 'VENTAS_DIA_API_LOCAL'
                  AND ses.Activo = 1
            ) THEN CAST(1 AS bit) ELSE CAST(0 AS bit) END AS solo_ventas_dia
        FROM dbo.Servidores_Conexiones sc
        WHERE (CAST(sc.id AS VARCHAR(50)) = %s OR sc.mongodb_id = %s)
          AND sc.tipo_conexion = 'API_LOCAL'
        """
        results = _sql_fetch_all(query, (clean_id, clean_id))
        if results:
            return _sql_row_to_api_dict(results[0])
        return None
    except Exception as e:
        logging.error("[API_CONNECTIONS] Error obteniendo conexión desde SQL (%s)", type(e).__name__)
        raise RuntimeError("Error accediendo a EDARSAHUB SQL") from None


async def get_api_connection(api_id: str) -> Optional[Dict]:
    """
    Obtiene una conexión API por ID.
    FUENTE: EDARSAHUB SQL.
    """
    return get_api_connection_sql(api_id)


def check_duplicate_api(name: str, url: str, exclude_id: str = None) -> Optional[Dict]:
    """
    Verifica en modo fail-closed si ya existe una conexión API con el mismo nombre o URL.
    Retorna la conexión duplicada si existe, None si no existe, o RuntimeError si falla SQL.
    """
    clean_name = str(name or '').strip()
    clean_url = str(url or '').strip()
    predicates: List[str] = []
    params: List[Any] = []
    if clean_name:
        predicates.append("LOWER(LTRIM(RTRIM(nombre))) = LOWER(%s)")
        params.append(clean_name)
    if clean_url:
        predicates.append("LOWER(LTRIM(RTRIM(api_url))) = LOWER(%s)")
        params.append(clean_url)
    if not predicates:
        return None

    exclude_clause = ""
    if exclude_id:
        clean_exclude = _validate_api_id(exclude_id)
        exclude_clause = "AND CAST(id AS VARCHAR(50)) != %s"
        params.append(clean_exclude)

    query = f"""
    SELECT id, mongodb_id, nombre, api_url, activo, EmpresaID
    FROM dbo.Servidores_Conexiones
    WHERE tipo_conexion = 'API_LOCAL'
      AND ({' OR '.join(predicates)})
      {exclude_clause}
    """
    try:
        results = _sql_fetch_all(query, tuple(params))
        if results:
            row = dict(results[0])
            if row.get("id") is not None:
                row["id"] = str(row["id"])
            return row
        return None
    except Exception as e:
        logging.error("[API_CONNECTIONS] Error verificando duplicados en SQL (%s)", type(e).__name__)
        raise RuntimeError(
            "DUPLICATE_CHECK_FAILED: No se pudo verificar duplicados en EDARSAHUB SQL"
        ) from None


def _format_duplicate_api_error(duplicate: Dict, name: str, url: str) -> str:
    dup_name = str(duplicate.get("nombre") or "").strip()
    dup_url = str(duplicate.get("api_url") or "").strip()
    is_inactive = duplicate.get("activo") in (0, False)
    inactive_hint = " (la conexión existente está inactiva)" if is_inactive else ""
    if dup_name and name and dup_name.lower() == name.strip().lower():
        return f"DUPLICATE_API_NAME: Ya existe una conexión API con el nombre '{dup_name}'{inactive_hint}."
    if dup_url and url and dup_url.lower() == url.strip().lower():
        return f"DUPLICATE_API_URL: Ya existe una conexión API registrada con esa misma URL{inactive_hint}."
    return f"DUPLICATE_API_CONNECTION: Ya existe una conexión API con nombre '{dup_name}' o URL duplicada{inactive_hint}."


def _describe_api_local_error(error_code: str) -> str:
    code = str(error_code or "").strip().upper()
    mapping = {
        "API_LOCAL_SERVER_NOT_FOUND": "No se encontró la conexión API en EDARSAHUB SQL.",
        "API_LOCAL_CONNECTION_TYPE_REQUIRED": "La conexión indicada no es de tipo API_LOCAL.",
        "API_LOCAL_SERVER_INACTIVE": "La conexión API está inactiva. Actívala para ejecutar pruebas técnicas.",
        "API_LOCAL_URL_REQUIRED": "La conexión API no tiene una URL configurada.",
        "API_LOCAL_KEY_REQUIRED": "Falta configurar la API Key para ejecutar la prueba técnica contra este endpoint.",
        "API_LOCAL_TIMEOUT": "Tiempo de espera agotado al conectar con el endpoint API local.",
        "API_LOCAL_OFFLINE": "No se pudo establecer conexión de red con el endpoint API local (servicio apagado, host inaccesible o puerto bloqueado).",
        "API_LOCAL_INVALID_JSON": "El endpoint respondió HTTP 200 pero el cuerpo no es JSON válido.",
        "API_LOCAL_INVALID_PAYLOAD": "La respuesta JSON del endpoint no cumple el formato esperado.",
        "API_LOCAL_INVALID_DATA": "El campo de datos devuelto por el endpoint no es una lista válida.",
        "API_LOCAL_ROWS_MUST_BE_OBJECTS": "Las filas devueltas por el endpoint deben ser objetos JSON.",
        "API_LOCAL_HTTP_401_AUTH": "El endpoint rechazó la autenticación (HTTP 401). Verifica la API Key configurada.",
        "API_LOCAL_HTTP_403_AUTH": "Acceso denegado por el endpoint remoto (HTTP 403). Verifica permisos o API Key.",
        "API_LOCAL_HTTP_404_ENDPOINT": "Endpoint no encontrado (HTTP 404). Verifica la ruta configurada (por ejemplo /query).",
        "API_LOCAL_HTTP_500_UPSTREAM_SQL_AUTH": "La API local respondió, pero falló la autenticación contra su SQL Server interno (HTTP 500).",
        "API_LOCAL_HTTP_500_UPSTREAM_SQL_CONNECTIVITY": "La API local respondió, pero no logró conectarse a su SQL Server interno (HTTP 500).",
        "API_LOCAL_DESTINATION_FORBIDDEN": "Destino API no permitido por política de seguridad.",
        "API_LOCAL_HTTP_500_UPSTREAM_SQL_QUERY": "La API local respondió con error de consulta SQL interna (HTTP 500).",
    }
    if code in mapping:
        return mapping[code]
    if code.startswith("API_LOCAL_HTTP_"):
        return f"El endpoint API local devolvió un error HTTP ({code})."
    return f"No se pudo completar la prueba técnica ({code or 'API_LOCAL_ERROR'})."


# ============================================================================
# ESCRITURA - EDARSAHUB SQL COMO FUENTE UNICA
# ============================================================================

async def create_api_connection(data: Dict, created_by: str = "system") -> Dict:
    """
    Crea una nueva conexión API.

    FLUJO:
    1. Verificar duplicados en EDARSAHUB SQL
    2. Cifrar API key
    3. INSERT en EDARSAHUB SQL
    4. Registrar en bitácora
    5. Finalizar operación en EDARSAHUB SQL

    Si EDARSAHUB SQL falla, NO se guarda nada.
    """
    # 1. Validar campos básicos y verificar duplicados
    clean_name = str(data.get('name') or '').strip()
    clean_url = str(data.get('url') or '').strip()
    raw_tipo = data.get('tipo') if 'tipo' in data else 'MPRO'
    clean_tipo = str(raw_tipo or '').strip()
    if not clean_name:
        raise ValueError("VALIDATION_ERROR: El nombre de la conexión API es obligatorio.")
    if not clean_url or not (clean_url.lower().startswith("http://") or clean_url.lower().startswith("https://")):
        raise ValueError("VALIDATION_ERROR: La URL debe iniciar con http:// o https://.")
    if not clean_tipo:
        raise ValueError("VALIDATION_ERROR: Selecciona un tipo de sistema válido.")
    data = {**data, 'name': clean_name, 'url': clean_url, 'tipo': clean_tipo}

    duplicate = check_duplicate_api(clean_name, clean_url)
    if duplicate:
        raise ValueError(_format_duplicate_api_error(duplicate, clean_name, clean_url))

    # 2. Generar ID y cifrar API key (fail-closed: jamás guardar en texto claro)
    api_id = str(uuid.uuid4())
    encrypted_key = _encrypt_api_key_fail_closed(data.get('api_key'))
    api_key_encrypted = encrypted_key or ''

    # 3. Preparar datos.
    # API_LOCAL no reutiliza host/port/database_name/EmpresaID para semánticas
    # de negocio. La asignación operativa vive en Sistema_EmpresasServidores.
    config_json = json.dumps(data.get('config') or {})

    # 4. INSERT parametrizado en EDARSAHUB SQL
    insert_query = """
    INSERT INTO dbo.Servidores_Conexiones (
        id, nombre, system_type, tipo_conexion, host, port, database_name,
        api_url, api_key_encrypted, activo, visible_en_operaciones,
        visible_en_listado, es_editable_ui, es_eliminable_ui,
        EmpresaID, sucursales, queries_configured,
        created_at, updated_at, created_by
    ) VALUES (
        %s,
        %s,
        %s,
        'API_LOCAL',
        NULL,
        NULL,
        NULL,
        %s,
        %s,
        %s,
        %s,
        1, 1, 1,
        NULL,
        %s,
        0,
        GETDATE(), GETDATE(),
        %s
    )
    """
    insert_params = (
        api_id,
        clean_name,
        clean_tipo,
        clean_url,
        api_key_encrypted,
        1 if data.get("activo", True) else 0,
        1 if data.get("visible_en_operaciones", False) else 0,
        config_json,
        str(created_by or "system"),
    )

    try:
        _sql_execute_write(insert_query, insert_params)
        logging.info("[API_CONNECTIONS] Conexión %s creada en EDARSAHUB SQL", api_id)
    except Exception as e:
        logging.error("[API_CONNECTIONS] Error INSERT en SQL (%s)", type(e).__name__)
        raise RuntimeError("Error guardando en EDARSAHUB SQL") from None

    # 5. Registrar en bitácora
    _log_operation(api_id, 'CREATE', None, data, created_by)

    # 6. Sin persistencia secundaria: SQL es fuente única

    # 7. Retornar datos guardados
    return get_api_connection_sql(api_id)


async def update_api_connection(api_id: str, data: Dict, updated_by: str = "system") -> Optional[Dict]:
    """
    Actualiza una conexión API existente.

    FLUJO:
    1. Validar identificador y verificar que existe como API_LOCAL en EDARSAHUB SQL
    2. Verificar duplicados (si cambia nombre/URL)
    3. Cifrar API key si se proporciona (fail-closed)
    4. UPDATE parametrizado con restricción obligatoria tipo_conexion = 'API_LOCAL'
    5. Registrar en bitácora sin secretos
    """
    clean_id = _validate_api_id(api_id)
    # 1. Verificar que existe
    existing = get_api_connection_sql(clean_id)
    if not existing:
        raise ValueError(f"NOT_FOUND: Conexión API {clean_id} no encontrada")
    canonical_id = _validate_api_id(str(existing.get("id") or clean_id))

    # 2. Verificar duplicados si cambia nombre o URL
    new_name = str(data.get('name', existing['name']) or '').strip()
    new_url = str(data.get('url', existing['url']) or '').strip()
    if 'url' in data and (not new_url or not (new_url.lower().startswith("http://") or new_url.lower().startswith("https://"))):
        raise ValueError("VALIDATION_ERROR: La URL debe iniciar con http:// o https://.")
    if 'name' in data and not new_name:
        raise ValueError("VALIDATION_ERROR: El nombre de la conexión API es obligatorio.")
    if new_name != existing['name'] or new_url != existing['url']:
        duplicate = check_duplicate_api(new_name, new_url, exclude_id=canonical_id)
        if duplicate:
            raise ValueError(_format_duplicate_api_error(duplicate, new_name, new_url))

    # 3. Cifrar API key si se proporciona (fail-closed; preserva existente si viene enmascarada)
    api_key_encrypted = None
    if 'api_key' in data:
        api_key_encrypted = _encrypt_api_key_fail_closed(data.get('api_key'))

    # 4. Construir UPDATE parametrizado
    set_parts: List[str] = []
    params: List[Any] = []
    if 'name' in data:
        set_parts.append("nombre = %s")
        params.append(new_name)
    if 'url' in data:
        set_parts.append("api_url = %s")
        params.append(new_url)
    if api_key_encrypted:
        set_parts.append("api_key_encrypted = %s")
        params.append(api_key_encrypted)
    if 'tipo' in data:
        clean_tipo = str(data.get('tipo') or '').strip()
        if not clean_tipo:
            raise ValueError("VALIDATION_ERROR: Selecciona un tipo de sistema válido.")
        set_parts.append("system_type = %s")
        params.append(clean_tipo)
    for legacy_field in (
        'servidor_padre',
        'servidor_padre_id',
        'sucursal_destino',
    ):
        if legacy_field in data:
            logging.warning(
                "[API_CONNECTIONS] %s ignorado: la relación operativa "
                "se administra mediante Sistema_EmpresasServidores",
                legacy_field,
            )
    if 'solo_ventas_dia' in data:
        logging.warning(
            "[API_CONNECTIONS] solo_ventas_dia ignorado como campo legacy; "
            "la fuente canonica es Sistema_EmpresasServidores.RolConexion"
        )
    if 'activo' in data:
        set_parts.append("activo = %s")
        params.append(1 if data['activo'] else 0)
    if 'visible_en_operaciones' in data:
        set_parts.append("visible_en_operaciones = %s")
        params.append(1 if data['visible_en_operaciones'] else 0)
    if 'config' in data:
        config_json = json.dumps(data['config'] or {})
        set_parts.append("sucursales = %s")
        params.append(config_json)

    set_parts.append("updated_at = GETDATE()")
    set_parts.append("updated_by = %s")
    params.append(str(updated_by or "system"))
    params.append(canonical_id)

    # 5. UPDATE parametrizado con restricción obligatoria tipo_conexion = 'API_LOCAL'
    update_query = f"""
    UPDATE dbo.Servidores_Conexiones
    SET {', '.join(set_parts)}
    WHERE id = %s
      AND tipo_conexion = 'API_LOCAL'
    """

    try:
        affected = _sql_execute_write(update_query, tuple(params))
        logging.info("[API_CONNECTIONS] Conexión %s actualizada en EDARSAHUB SQL", canonical_id)
    except Exception as e:
        logging.error("[API_CONNECTIONS] Error UPDATE en SQL (%s)", type(e).__name__)
        raise RuntimeError("Error actualizando en EDARSAHUB SQL") from None

    if affected == 0:
        raise ValueError(f"NOT_FOUND: Conexión API {canonical_id} no encontrada")

    # 6. Registrar en bitácora
    _log_operation(canonical_id, 'UPDATE', existing, data, updated_by)

    # 7. Sin persistencia secundaria: SQL es fuente única

    return get_api_connection_sql(canonical_id)


async def delete_api_connection(api_id: str, deleted_by: str = "system") -> bool:
    """
    Elimina (soft delete) una conexión API.

    FLUJO:
    1. Validar identificador y verificar que existe como API_LOCAL en EDARSAHUB SQL
    2. Soft delete parametrizado con restricción obligatoria tipo_conexion = 'API_LOCAL'
    3. Registrar en bitácora sin secretos
    """
    clean_id = _validate_api_id(api_id)
    # 1. Verificar que existe
    existing = get_api_connection_sql(clean_id)
    if not existing:
        raise ValueError(f"Conexión API {clean_id} no encontrada")
    canonical_id = _validate_api_id(str(existing.get("id") or clean_id))

    # 2. Soft delete parametrizado en EDARSAHUB SQL restringido a API_LOCAL
    delete_query = """
    UPDATE dbo.Servidores_Conexiones
    SET activo = 0, updated_at = GETDATE(), updated_by = %s
    WHERE id = %s
      AND tipo_conexion = 'API_LOCAL'
    """

    try:
        affected = _sql_execute_write(
            delete_query,
            (str(deleted_by or "system"), canonical_id),
        )
        logging.info("[API_CONNECTIONS] Conexión %s eliminada (soft) en EDARSAHUB SQL", canonical_id)
    except Exception as e:
        logging.error("[API_CONNECTIONS] Error DELETE en SQL (%s)", type(e).__name__)
        raise RuntimeError("Error eliminando en EDARSAHUB SQL") from None

    if affected == 0:
        raise ValueError(f"Conexión API {canonical_id} no encontrada")

    # 3. Registrar en bitácora
    if not _log_operation(canonical_id, 'DELETE', existing, {'activo': False}, deleted_by):
        raise RuntimeError("Conexión desactivada. No se pudo registrar la baja.")

    return True


# ============================================================================
# COMPATIBILIDAD PUBLICA LEGACY SQL-ONLY
# ============================================================================



async def sync_all_to_mongo_cache() -> Dict:
    """
    Compatibilidad pública legacy para /api-connections/sync-cache.

    EDARSAHUB SQL es la única fuente canónica.
    No existe caché ni sincronización secundaria MongoDB.
    Esta función valida las conexiones activas presentes en SQL
    sin realizar IO adicional.
    """
    try:
        apis = list_api_connections_sql(
            include_inactive=False
        )
        total = len(apis)

        return {
            "synced": total,
            "errors": 0,
            "total": total,
        }

    except Exception as e:
        logging.error(
            "[API_CONNECTIONS] Error consultando "
            f"conexiones SQL: {e}"
        )
        raise RuntimeError(
            f"Error consultando conexiones API: {e}"
        )


# ============================================================================
# PRUEBA DE CONEXIÓN
# ============================================================================

def _parse_safe_adhoc_https_url(url: Any) -> Tuple[str, str, str]:
    """Valida una URL ad-hoc contra política anti-SSRF (solo HTTPS público puerto 443)."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("Invalid HTTPS URL")
    parsed = urlsplit(url.strip())
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.port not in (None, 443)
    ):
        raise ValueError("Invalid HTTPS URL")
    return "https://" + parsed.netloc, parsed.path or "/", parsed.hostname.lower()


async def test_api_connection_health(api_id: str = None, url: str = None, api_key: str = None) -> Dict:
    """
    Prueba la conexión a una API local usando el transporte canónico READ_ONLY.

    - Con api_id registrado: reutiliza resolve_api_local_sync_config + execute_api_local_readonly
      y persiste health en dbo.Servidores_ConexionEstado.
    - Con URL ad-hoc (sin api_id): aplica política anti-SSRF y ejecuta exclusivamente mediante
      modules.integrations_runtime.rest_transport.get_rest_bytes (HTTPS público, IP pineada,
      sin redirecciones y tamaño acotado), sin persistir health.
    """
    import re
    import time

    from modules.integrations_runtime.api_local_sync import (
        ApiLocalSyncError,
        DEFAULT_API_LOCAL_TIMEOUT_SECONDS,
        execute_api_local_readonly,
        resolve_api_local_sync_config,
    )

    if api_id:
        try:
            config = await resolve_api_local_sync_config(api_id)
        except ApiLocalSyncError as exc:
            error_code = str(exc)
            return {
                "success": False,
                "error": error_code,
                "error_code": error_code,
                "message": _describe_api_local_error(error_code),
                "homologation_required": False,
            }

        started = time.monotonic()
        try:
            execute_api_local_readonly(
                config,
                "SELECT 1 as test",
                timeout_seconds=DEFAULT_API_LOCAL_TIMEOUT_SECONDS,
            )
            result = {
                "success": True,
                "status_code": 200,
                "message": "Conexión exitosa",
                "response_time_ms": round((time.monotonic() - started) * 1000, 2),
                "homologation_required": False,
            }
        except ApiLocalSyncError as exc:
            error_code = str(exc)
            match = re.match(r"API_LOCAL_HTTP_(\d+)", error_code)
            result = {
                "success": False,
                "status_code": int(match.group(1)) if match else None,
                "error": error_code,
                "error_code": error_code,
                "message": _describe_api_local_error(error_code),
                "response_time_ms": round((time.monotonic() - started) * 1000, 2),
                "homologation_required": False,
            }

        # Gate 5C: solo una prueba asociada a ConexionID canonico persiste health.
        try:
            from modules.integrations_runtime.health import persist_connection_health
            persist_connection_health(
                api_id,
                success=bool(result.get("success")),
                latency_ms=int(round(result["response_time_ms"])),
                error_code=None if result.get("success") else result.get("error"),
                error_message=None if result.get("success") else result.get("error"),
            )
            result["health_persisted"] = True
        except Exception as health_exc:
            logging.error(
                "[API_CONNECTIONS][HEALTH] No se pudo persistir health: %s",
                type(health_exc).__name__,
            )
            result["health_persisted"] = False

        return result

    # Prueba ad-hoc por URL: efímera (sin health persistido) y estrictamente anti-SSRF.
    if not url:
        return {
            "success": False,
            "error": "API_LOCAL_URL_REQUIRED",
            "error_code": "API_LOCAL_URL_REQUIRED",
            "message": _describe_api_local_error("API_LOCAL_URL_REQUIRED"),
            "homologation_required": False,
        }

    from modules.integrations_runtime.rest_transport import (
        RestHTTPError,
        RestTransportError,
        get_rest_bytes,
    )

    try:
        origin, path, hostname = _parse_safe_adhoc_https_url(url)
    except (TypeError, ValueError):
        return {
            "success": False,
            "status_code": 403,
            "error": "API_LOCAL_DESTINATION_FORBIDDEN",
            "error_code": "API_LOCAL_DESTINATION_FORBIDDEN",
            "message": _describe_api_local_error("API_LOCAL_DESTINATION_FORBIDDEN"),
            "blocked_by_security_policy": True,
            "homologation_required": False,
        }

    started = time.monotonic()
    clean_key = str(api_key).strip() if api_key is not None and str(api_key).strip() else None
    try:
        get_rest_bytes(
            origin,
            path,
            allowed_hosts={hostname},
            timeout=DEFAULT_API_LOCAL_TIMEOUT_SECONDS,
            max_response_bytes=65536,
            api_key=clean_key,
            query={"sql": "SELECT 1 as test"},
        )
        return {
            "success": True,
            "status_code": 200,
            "message": "Conexión exitosa",
            "response_time_ms": round((time.monotonic() - started) * 1000, 2),
            "homologation_required": False,
        }
    except ValueError:
        return {
            "success": False,
            "status_code": 403,
            "error": "API_LOCAL_DESTINATION_FORBIDDEN",
            "error_code": "API_LOCAL_DESTINATION_FORBIDDEN",
            "message": _describe_api_local_error("API_LOCAL_DESTINATION_FORBIDDEN"),
            "blocked_by_security_policy": True,
            "homologation_required": False,
        }
    except RestHTTPError as exc:
        status = int(exc.status_code)
        if status in (401, 403):
            error_code = f"API_LOCAL_HTTP_{status}_AUTH"
        elif status == 404:
            error_code = "API_LOCAL_HTTP_404_ENDPOINT"
        else:
            error_code = f"API_LOCAL_HTTP_{status}"
        return {
            "success": False,
            "status_code": status,
            "error": error_code,
            "error_code": error_code,
            "message": _describe_api_local_error(error_code),
            "response_time_ms": round((time.monotonic() - started) * 1000, 2),
            "homologation_required": False,
        }
    except RestTransportError:
        return {
            "success": False,
            "status_code": 403,
            "error": "API_LOCAL_DESTINATION_FORBIDDEN",
            "error_code": "API_LOCAL_DESTINATION_FORBIDDEN",
            "message": _describe_api_local_error("API_LOCAL_DESTINATION_FORBIDDEN"),
            "blocked_by_security_policy": True,
            "response_time_ms": round((time.monotonic() - started) * 1000, 2),
            "homologation_required": False,
        }


# ============================================================================
# TEST QUERY - EJECUCIÓN DE CONSULTAS SQL CONTROLADAS
# ============================================================================

def get_api_connection_with_decrypted_key(api_id: str) -> Optional[Dict]:
    """
    Obtiene una conexión API con la API key descifrada.
    SOLO PARA USO INTERNO de health/test-query.
    NUNCA exponer en responses de API ni logs.
    Propaga errores reales de SQL para evitar falsos 404.
    """
    clean_id = _validate_api_id(api_id)
    try:
        query = """
        SELECT * FROM dbo.Servidores_Conexiones
        WHERE (CAST(id AS VARCHAR(50)) = %s OR mongodb_id = %s)
          AND tipo_conexion = 'API_LOCAL'
        """
        results = _sql_fetch_all(query, (clean_id, clean_id))
    except Exception as e:
        logging.error("[API_CONNECTIONS] Error SQL obteniendo conexión con key (%s)", type(e).__name__)
        raise RuntimeError("Error accediendo a EDARSAHUB SQL") from None

    if not results:
        return None

    row = results[0]

    # Descifrar API key
    api_key_encrypted = row.get('api_key_encrypted', '')
    api_key_decrypted = ''
    if api_key_encrypted:
        try:
            from core.secret_manager import decrypt_secret, is_encrypted_secret
            if is_encrypted_secret(api_key_encrypted):
                api_key_decrypted = decrypt_secret(api_key_encrypted)
            else:
                api_key_decrypted = api_key_encrypted
        except Exception as e:
            logging.warning("[API_CONNECTIONS] Error descifrando API key (%s)", type(e).__name__)
            return None

    return {
        'id': str(row.get('id', '')),
        'name': row.get('nombre', ''),
        'url': row.get('api_url', ''),
        'api_key_decrypted': api_key_decrypted,  # SOLO USO INTERNO
        'tipo': row.get('system_type', 'MPRO'),
        'activo': bool(row.get('activo', True)),
    }




def _default_api_replication_policy() -> Dict[str, Any]:
    from core.cerebro import HORA_REPLICA_DEFAULT, TIMEZONE_MEXICO

    return {
        "enabled": True,
        "cutoff_time": f"{int(HORA_REPLICA_DEFAULT):02d}:00",
        "timezone": TIMEZONE_MEXICO,
    }


def normalize_api_replication_policy(policy: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    from zoneinfo import ZoneInfo

    defaults = _default_api_replication_policy()
    raw = dict(policy or {})

    enabled = bool(raw.get("enabled", defaults["enabled"]))
    cutoff_time = str(raw.get("cutoff_time") or defaults["cutoff_time"]).strip()
    timezone_name = str(raw.get("timezone") or defaults["timezone"]).strip()

    try:
        datetime.strptime(cutoff_time, "%H:%M")
    except ValueError as exc:
        raise ValueError("REPLICATION_CUTOFF_TIME_INVALID") from exc

    try:
        ZoneInfo(timezone_name)
    except Exception as exc:
        raise ValueError("REPLICATION_TIMEZONE_INVALID") from exc

    return {
        "enabled": enabled,
        "cutoff_time": cutoff_time,
        "timezone": timezone_name,
    }


def get_api_replication_policy(api_id: str) -> Dict[str, Any]:
    api = get_api_connection_sql(api_id)
    if not api:
        raise ValueError("API_LOCAL_NOT_FOUND")

    config = api.get("config") if isinstance(api.get("config"), dict) else {}
    return normalize_api_replication_policy(config.get("replication_policy"))


async def update_api_replication_policy(
    api_id: str,
    policy: Dict[str, Any],
    updated_by: str = "system",
) -> Dict[str, Any]:
    existing = get_api_connection_sql(api_id)
    if not existing:
        raise ValueError("API_LOCAL_NOT_FOUND")

    normalized = normalize_api_replication_policy(policy)
    config = dict(existing.get("config") or {})
    config["replication_policy"] = normalized

    await update_api_connection(
        api_id,
        {"config": config},
        updated_by=updated_by,
    )
    return normalized


async def get_api_connection_by_id_full(api_id: str) -> Optional[Dict]:
    """
    Obtiene una conexión API_LOCAL completa por ID canónico o histórico.
    
    CORRECCIÓN P1 (2026-05-15): Para uso del Explorador de BD multisistema.
    Propaga errores reales de SQL para evitar falsos vacíos/404.
    """
    clean_id = _validate_api_id(api_id)
    try:
        query = """
        SELECT * FROM dbo.Servidores_Conexiones
        WHERE (CAST(id AS VARCHAR(50)) = %s OR mongodb_id = %s)
          AND tipo_conexion = 'API_LOCAL'
          AND activo = 1
        """
        results = _sql_fetch_all(query, (clean_id, clean_id))
    except Exception as e:
        logging.error("[API_CONNECTIONS] Error SQL obteniendo API conn (%s)", type(e).__name__)
        raise RuntimeError("Error accediendo a EDARSAHUB SQL") from None

    if not results:
        return None

    row = results[0]
    return {
        'id': str(row.get('id', '')),
        'nombre': row.get('nombre', ''),
        'name': row.get('nombre', ''),
        'url': row.get('api_url', ''),
        'api_url': row.get('api_url', ''),
        'api_key_encrypted': row.get('api_key_encrypted', ''),
        'tipo': row.get('system_type', ''),
        'system_type': row.get('system_type', ''),
        'tipo_conexion': row.get('tipo_conexion', 'API_LOCAL'),
        'sucursal_destino': row.get('sucursal_destino', ''),
        'activo': bool(row.get('activo', True)),
    }


async def get_decrypted_api_key(api_conn: Dict) -> str:
    """
    Descifra la API key de una conexión.
    
    CORRECCIÓN P1 (2026-05-15): Para uso seguro en Explorador BD.
    """
    api_key_encrypted = api_conn.get('api_key_encrypted', '')
    if not api_key_encrypted:
        return ''
    
    try:
        from core.secret_manager import decrypt_secret, is_encrypted_secret
        if is_encrypted_secret(api_key_encrypted):
            return decrypt_secret(api_key_encrypted)
        return api_key_encrypted
    except Exception as e:
        logging.warning("[API_CONNECTIONS] Error descifrando API key (%s)", type(e).__name__)
        return ''


async def execute_test_query(
    api_id: str,
    sql_query: str,
    timeout: int = 30,
    executed_by: str = "system",
    limit: Optional[int] = 20
) -> Dict:
    """
    Ejecuta una consulta SQL de prueba contra una conexión API registrada.
    
    SEGURIDAD:
    1. Valida SQL con SQLValidator
    2. Solo permite SELECT
    3. Usa credenciales cifradas de la conexión
    4. No expone API key en respuesta
    5. Registra en auditoría
    
    Args:
        api_id: ID de la conexión API
        sql_query: Consulta SQL a ejecutar
        timeout: Timeout en segundos
        executed_by: Usuario que ejecuta
        
    Returns:
        Dict con resultado o error
    """
    import time
    import requests
    from modules.consultas_sql.validator import get_validator
    
    start_time = time.time()
    
    # 1. Validar SQL
    validator = get_validator()
    validation = validator.validate_sql_text(sql_query, strict_mode=True)
    
    if not validation.is_valid:
        errors = [e['message'] for e in validation.errors]
        logging.warning(f"[API_CONNECTIONS][TEST-QUERY] SQL rechazado: {errors}")
        return {
            "success": False,
            "error": "SQL no válido",
            "validation_errors": errors,
            "sql_blocked": True
        }
    
    # 2. Obtener conexión con API key descifrada
    connection = get_api_connection_with_decrypted_key(api_id)
    if not connection:
        return {
            "success": False,
            "error": "Conexión API no encontrada o API key no descifrable"
        }
    
    if not connection.get('activo'):
        return {
            "success": False,
            "error": "Conexión API inactiva"
        }
    
    url = connection.get('url')
    api_key = connection.get('api_key_decrypted', '')
    
    if not url:
        return {
            "success": False,
            "error": "URL de API no configurada"
        }
    
    # 3. Ejecutar consulta
    try:
        headers = {"x-api-key": api_key} if api_key else {}
        
        response = requests.get(
            url,
            headers=headers,
            params={"sql": sql_query},
            timeout=timeout
        )
        
        elapsed_ms = round((time.time() - start_time) * 1000, 2)
        
        if response.status_code == 200:
            try:
                data = response.json()
                
                # Extraer datos de respuesta
                rows = []
                columns = []
                
                # CORRECCIÓN P1: Usar parámetro limit configurable (None = sin límite)
                max_rows = limit if limit is not None else None
                
                if isinstance(data, list):
                    rows = data[:max_rows] if max_rows else data
                    if rows:
                        columns = list(rows[0].keys()) if isinstance(rows[0], dict) else []
                elif isinstance(data, dict):
                    if 'data' in data:
                        raw_data = data['data'] if isinstance(data['data'], list) else []
                        rows = raw_data[:max_rows] if max_rows else raw_data
                        if rows and isinstance(rows[0], dict):
                            columns = list(rows[0].keys())
                    elif 'results' in data:
                        raw_results = data['results'] if isinstance(data['results'], list) else []
                        rows = raw_results[:max_rows] if max_rows else raw_results
                        if rows and isinstance(rows[0], dict):
                            columns = list(rows[0].keys())
                
                result = {
                    "success": True,
                    "status_code": 200,
                    "response_time_ms": elapsed_ms,
                    "rows_count": len(rows),
                    "columns": columns,
                    "preview_data": rows,
                    "data": rows,  # CORRECCIÓN P1: Agregar 'data' para compatibilidad con Explorador
                    "message": f"Consulta ejecutada exitosamente ({len(rows)} filas)"
                }
                
            except Exception as parse_error:
                result = {
                    "success": True,
                    "status_code": 200,
                    "response_time_ms": elapsed_ms,
                    "message": "Respuesta recibida pero no es JSON válido",
                    "raw_response_preview": response.text[:500] if response.text else ""
                }
        else:
            # Extraer mensaje de error sin exponer detalles sensibles
            error_msg = f"HTTP {response.status_code}"
            try:
                err_json = response.json()
                if isinstance(err_json, dict) and 'error' in err_json:
                    error_msg = str(err_json['error'])[:200]
                elif isinstance(err_json, dict) and 'detail' in err_json:
                    error_msg = str(err_json['detail'])[:200]
            except Exception:
                pass
            
            result = {
                "success": False,
                "status_code": response.status_code,
                "response_time_ms": elapsed_ms,
                "error": error_msg
            }
            
    except requests.exceptions.Timeout:
        result = {
            "success": False,
            "error": f"Timeout ({timeout}s)",
            "response_time_ms": timeout * 1000
        }
    except requests.exceptions.ConnectionError as conn_err:
        result = {
            "success": False,
            "error": "Sin conexión a la API"
        }
    except Exception as e:
        logging.error("[API_CONNECTIONS][TEST-QUERY] Error ejecutando consulta (%s)", type(e).__name__)
        result = {
            "success": False,
            "error": "Error ejecutando consulta"
        }
    
    # 4. Registrar en auditoría (sin exponer SQL completo)
    try:
        _log_operation(
            api_id,
            'TEST_QUERY',
            {},
            {
                'sql_length': len(sql_query),
                'sql_preview': sql_query[:50] + '...' if len(sql_query) > 50 else sql_query,
                'result_success': result.get('success', False),
                'response_time_ms': result.get('response_time_ms'),
                'rows_count': result.get('rows_count', 0)
            },
            executed_by
        )
    except Exception:
        pass
    
    return result


# ============================================================================
# COMPATIBILIDAD CON ADAPTERS.PY (LECTURA PARA VENTAS DEL DÍA)
# ============================================================================

def get_api_connections_for_adapters() -> List[Dict]:
    """
    Retorna conexiones API activas para uso en adapters.py.
    Lee directamente de EDARSAHUB SQL.
    """
    return list_api_connections_sql(include_inactive=False)
