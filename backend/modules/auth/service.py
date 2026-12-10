
# P5-05 Auth token compatibility helper
def _p5_extract_usuario_id_from_payload(payload):
    if not isinstance(payload, dict):
        return None
    return (
        payload.get("sub")
        or payload.get("user_id")
        or payload.get("usuario_id")
        or payload.get("IDUsuario")
        or payload.get("id")
    )

from core.sql_first.connection_factory import get_edarsahub_pymssql_connection, get_external_sql_connection, get_edarsahub_connection
from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
EDARSA HUB - Auth Module Service
================================
Lógica de negocio para autenticación, usuarios y roles.

FASE 3 DEL REFACTOR MODULAR (Diciembre 2025):
- Lógica de login, registro, CRUD de usuarios y roles
- Usa repository para acceso a datos
- Usa core/security para hashing y JWT

FASE 9: Protección real de endpoints con permisos RBAC
FASE 16: Aplicación de alcance organizacional real en GET /api/users
CIERRE PILOTO RBAC: Alcance real en PUT/DELETE /api/users
"""

from typing import Dict, List, Any
from datetime import datetime, timezone
import uuid
import logging
from fastapi import HTTPException

from core.security import hash_password, verify_password, create_token
from core.rbac_helper import verificar_permiso_rbac  # FASE 9
from core.alcance_helper import resolver_alcance_usuarios, verificar_usuario_en_alcance  # FASE 16 + CIERRE
from modules.auth import repository as repo
from modules.auth.password_reset import validate_password_strength
from modules.auth.schemas import User, UserCreate, DEFAULT_ROLES

logger = logging.getLogger(__name__)


# ============================================================================
# AUTENTICACIÓN
# ============================================================================

async def register_user(user_data: UserCreate) -> Dict[str, Any]:
    """
    Registra un nuevo usuario.
    
    Returns:
        Dict con token y datos del usuario
        
    Raises:
        HTTPException 400: Si el email ya existe
    """
    # Verificar si existe
    existing = await repo.find_user_by_email(user_data.email)
    if existing:
        raise HTTPException(status_code=400, detail="El usuario ya existe")

    valid_password, password_error = validate_password_strength(user_data.password)
    if not valid_password:
        raise HTTPException(status_code=400, detail=password_error)
    
    # Hash de contraseña
    hashed_pw = hash_password(user_data.password)
    
    # Crear modelo de usuario
    user_dict = user_data.model_dump()
    del user_dict['password']
    user = User(**user_dict)

    # SEC-001: el AUTO-REGISTRO nunca puede asignarse un rol elevado
    # (SUPERADMIN/ADMIN/Supervisor). Se fuerza siempre el rol base 'Usuario'.
    # La elevación de privilegios solo puede hacerla un admin vía CRUD de usuarios.
    SAFE_ROLE = "Usuario"
    if (user.role or "").strip() != SAFE_ROLE:
        logger.warning(
            f"SEC-001: auto-registro solicitó rol '{user.role}' para {user.email}; forzado a '{SAFE_ROLE}'"
        )
    user.role = SAFE_ROLE
    
    # Preparar payload SQL-only para Usuario_Catalogo.
    doc = user.model_dump()
    doc['password_hash'] = hashed_pw
    doc['created_at'] = doc['created_at'].isoformat()
    
    # Insertar
    created_id = await repo.create_user(doc)
    created_uid = (
        int(created_id)
        if isinstance(created_id, (int, str)) and not isinstance(created_id, bool) and str(created_id).strip().isdigit()
        else None
    )
    resolved_public_uuid = str(user.public_uuid or user.id)
    
    # Generar token con identidad SQL canónica (usuario_id y public_uuid)
    try:
        token = create_token(
            user.id,
            user.email,
            user.role,
            usuario_id=created_uid,
            public_uuid=resolved_public_uuid,
        )
    except TypeError:
        token = create_token(user.id, user.email, user.role)
    
    user_payload = user.model_dump()
    user_payload["usuario_id"] = created_uid
    user_payload["public_uuid"] = resolved_public_uuid
    return {"token": token, "user": user_payload}


async def login_user(email: str, password: str) -> Dict[str, Any]:
    """
    Autentica un usuario.
    
    Returns:
        Dict con token y datos del usuario (sin password)
        
    Raises:
        HTTPException 401: Credenciales inválidas o usuario inactivo
    """
    import logging
    logger = logging.getLogger(__name__)

    from modules.auth import lockout_repository as lockout

    # Protección contra fuerza bruta: si la cuenta está bloqueada, rechazar
    locked_until = lockout.check_lockout(email)
    if locked_until:
        logger.warning(f"Login bloqueado (lockout activo) para {email} hasta {locked_until}")
        raise HTTPException(
            status_code=429,
            detail="Cuenta temporalmente bloqueada por múltiples intentos fallidos. Intenta de nuevo más tarde.",
        )

    user = await repo.find_user_by_email(email, include_password=True)
    logger.info(f"Login attempt for {email}: user found = {user is not None}")
    
    if not user:
        logger.warning(f"Login failed: user {email} not found")
        lockout.register_failed_attempt(email)
        raise HTTPException(status_code=401, detail="Credenciales inválidas")
    
    if not verify_password(password, user['password']):
        logger.warning(f"Login failed: invalid password for {email}")
        lockout.register_failed_attempt(email)
        raise HTTPException(status_code=401, detail="Credenciales inválidas")
    
    if not user.get('active', True):
        raise HTTPException(status_code=401, detail="Usuario inactivo")

    # Login exitoso: limpiar contador de intentos fallidos
    lockout.clear_attempts(email)

    raw_uid = user.get("usuario_id") if user.get("usuario_id") is not None else user.get("UsuarioID")
    try:
        canonical_uid = int(raw_uid) if raw_uid is not None and not isinstance(raw_uid, bool) else None
    except Exception:
        canonical_uid = None
    canonical_puuid = user.get("public_uuid") or user.get("PublicUUID")
    if not canonical_puuid and isinstance(user.get("id"), str) and "-" in user.get("id", ""):
        canonical_puuid = user.get("id")

    # Generar token con identidad SQL canónica (usuario_id y public_uuid)
    try:
        token = create_token(
            user['id'],
            user['email'],
            user['role'],
            usuario_id=canonical_uid,
            public_uuid=str(canonical_puuid) if canonical_puuid else None,
        )
    except TypeError:
        token = create_token(user['id'], user['email'], user['role'])
    
    # Respuesta sin password
    user_response = {k: v for k, v in user.items() if k != 'password'}
    user_response["usuario_id"] = canonical_uid
    user_response["public_uuid"] = str(canonical_puuid) if canonical_puuid else None
    
    return {"token": token, "user": user_response}


async def get_user_by_id(user_id) -> Dict[str, Any]:
    """
    FASE A P1-REFRESH-TOKENS: Obtiene un usuario por su ID.
    
    Args:
        user_id: ID del usuario (puede ser string o int)
        
    Returns:
        Dict con datos del usuario (sin password) o None si no existe
    """
    try:
        # El ID puede venir como int (de SQL) o como string (MongoDB ObjectId)
        user = await repo.find_user_by_id(str(user_id))
        
        if not user:
            return None
        
        # Retornar sin password
        return {k: v for k, v in user.items() if k != 'password'}
        
    except Exception as e:
        logger.error(f"Error obteniendo usuario por ID {user_id}: {e}")
        return None


# ============================================================================
# USUARIOS CRUD
# ============================================================================

# Jerarquía de roles (mayor número = más privilegios)
# IMPORTANTE: el JWT usa CodigoRol (canónico SQL, ej. 'SUPERADMIN'), pero el
# sistema legacy usaba NombreRol (ej. 'SuperAdministrador'). Mapeamos AMBOS a la
# misma escala legacy (1/2/3/100) para preservar los umbrales (>=3 admin, >=100
# superadmin) usados en todo el módulo.
ROLE_HIERARCHY = {
    # NombreRol legacy
    'Usuario': 1,
    'Supervisor': 2,
    'Administrador': 3,
    'SuperAdministrador': 100,  # Rol máximo del sistema
    # CodigoRol canónico SQL (el que viaja en el token)
    'USUARIO': 1,
    'SUPERVISOR': 2,
    'ADMIN': 3,
    'SUPERADMIN': 100,
    # Compatibilidad adicional
    'admin': 3,
    'Admin': 3,
}


def _get_role_level(role: str) -> int:
    """Obtiene el nivel de privilegio de un rol (acepta NombreRol o CodigoRol)."""
    if not role:
        return 0
    return ROLE_HIERARCHY.get(role, ROLE_HIERARCHY.get(role.upper(), 0))


def _can_manage_user(current_user: Dict, target_user: Dict) -> bool:
    """
    Verifica si el usuario actual puede gestionar al usuario objetivo.
    
    Reglas:
    - SuperAdministrador puede gestionar a cualquiera
    - Administrador puede gestionar a usuarios de menor nivel (no SuperAdministrador)
    - Nadie puede modificar a un SuperAdministrador excepto otro SuperAdministrador
    """
    current_level = _get_role_level(current_user.get('role', ''))
    target_level = _get_role_level(target_user.get('role', ''))
    
    # SuperAdministrador puede gestionar a cualquiera
    if current_level >= 100:
        return True
    
    # Administrador puede gestionar usuarios de menor nivel
    if current_level >= 3 and target_level < 100:
        return True
    
    return False


async def get_users(current_user: Dict) -> List[Dict]:
    """
    Obtiene usuarios con filtrado por alcance organizacional.
    
    FASE 9: Protección con permiso RBAC SISTEMA_USUARIOS_VER + fallback legacy.
    FASE 16: Aplicación de alcance organizacional real.
    
    Orden de acceso:
    1. Si tiene permiso RBAC (sec_permisos/sec_roles/sec_rol/SuperAdmin) → ACCESO
    2. Si NO tiene RBAC pero role_level >= 3 (Administrador+) → ACCESO (fallback legacy)
    3. Si no cumple ninguna → DENEGADO
    
    Orden de filtrado por alcance (FASE 16):
    1. SuperAdministrador → ve todos
    2. sec_roles_alcance con GLOBAL → ve todos
    3. sec_roles_alcance con tipo específico → filtra por empresas del alcance
    4. Sin sec_roles_alcance → fallback a empresas_permitidas
    5. Sin nada → conjunto vacío
    
    Raises:
        HTTPException 403: Si no tiene permisos de gestión de usuarios
    """
    # FASE 9: Verificar permiso RBAC primero (SIN CAMBIOS)
    tiene_permiso_rbac = await verificar_permiso_rbac(current_user, 'SISTEMA_USUARIOS_VER')
    
    if not tiene_permiso_rbac:
        # Fallback legacy: verificar nivel de rol
        current_level = _get_role_level(current_user.get('role', ''))
        if current_level < 3:  # Mínimo Administrador
            raise HTTPException(status_code=403, detail="No autorizado")
    
    # FASE 16: Aplicar filtrado por alcance organizacional
    db = repo.get_db()
    alcance = await resolver_alcance_usuarios(current_user, db)
    
    # Registrar en log para auditoría
    logger.info(f"GET /api/users - Usuario: {current_user.get('email')}, "
                f"Fuente alcance: {alcance['fuente_alcance']}, "
                f"Global: {alcance['tiene_acceso_global']}, "
                f"Empresas: {len(alcance['empresas_ids'])}")
    
    if alcance['tiene_acceso_global']:
        return await repo.get_all_users()
    
    return await repo.get_users_by_empresas(alcance['empresas_ids'])


async def update_user(user_id: str, user_data: Dict, current_user: Dict) -> Dict:
    """
    Actualiza un usuario.
    
    FASE 10: Protección con permiso RBAC SISTEMA_USUARIOS_EDITAR + fallback legacy.
    CIERRE PILOTO RBAC: Validación de alcance organizacional.
    
    Raises:
        HTTPException 403: Si no tiene permisos, está fuera de alcance, o intenta modificar un SuperAdministrador
        HTTPException 404: Si el usuario no existe
    """
    # FASE 10: Verificar permiso RBAC primero
    tiene_permiso_rbac = await verificar_permiso_rbac(current_user, 'SISTEMA_USUARIOS_EDITAR')
    
    if not tiene_permiso_rbac:
        # Fallback legacy: verificar nivel de rol
        current_level = _get_role_level(current_user.get('role', ''))
        if current_level < 3:  # Mínimo Administrador
            raise HTTPException(status_code=403, detail="No autorizado")
    
    # Obtener usuario objetivo
    target_user = await repo.find_user_by_id(user_id)
    if not target_user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")
    
    # Verificar jerarquía (regla de negocio existente - NO MODIFICAR)
    if not _can_manage_user(current_user, target_user):
        raise HTTPException(
            status_code=403, 
            detail="No tiene permisos para modificar usuarios SuperAdministrador"
        )
    
    # CIERRE PILOTO RBAC: Verificar alcance organizacional
    db = repo.get_db()
    verificacion_alcance = await verificar_usuario_en_alcance(current_user, target_user, db)
    
    if not verificacion_alcance['permitido']:
        logger.warning(f"PUT /api/users/{user_id} DENEGADO por alcance: actor={current_user.get('email')}, "
                      f"target={target_user.get('email')}, razon={verificacion_alcance['razon']}")
        raise HTTPException(
            status_code=403, 
            detail="No tiene alcance para modificar este usuario"
        )
    
    logger.info(f"PUT /api/users/{user_id} PERMITIDO: actor={current_user.get('email')}, "
               f"target={target_user.get('email')}, razon={verificacion_alcance['razon']}")
    
    # Prevenir que un Administrador asigne el rol SuperAdministrador
    current_level = _get_role_level(current_user.get('role', ''))
    if 'role' in user_data and user_data['role'] == 'SuperAdministrador':
        if current_level < 100:
            raise HTTPException(
                status_code=403,
                detail="Solo un SuperAdministrador puede asignar el rol SuperAdministrador"
            )
    
    update_data = {}
    for field in ['name', 'email', 'role', 'sucursales']:
        if field in user_data:
            update_data[field] = user_data[field]
    
    # Hash de contraseña si se proporciona
    if 'password' in user_data and user_data['password']:
        valid_password, password_error = validate_password_strength(user_data['password'])
        if not valid_password:
            raise HTTPException(status_code=400, detail=password_error)
        update_data['password_hash'] = hash_password(user_data['password'])
    
    updated = await repo.update_user(user_id, update_data)
    if updated is not True:
        raise HTTPException(
            status_code=500,
            detail="No fue posible persistir la actualización del usuario"
        )

    return {"message": "Usuario actualizado"}


async def delete_user(user_id: str, current_user: Dict) -> Dict:
    """
    Desactiva un usuario (soft delete).
    
    FASE 10: Protección con permiso RBAC SISTEMA_USUARIOS_ELIMINAR + fallback legacy.
    CIERRE PILOTO RBAC: Validación de alcance organizacional.
    
    Raises:
        HTTPException 403: Si no tiene permisos, está fuera de alcance, o intenta eliminar un SuperAdministrador
        HTTPException 404: Si el usuario no existe
    """
    # FASE 10: Verificar permiso RBAC primero
    tiene_permiso_rbac = await verificar_permiso_rbac(current_user, 'SISTEMA_USUARIOS_ELIMINAR')
    
    if not tiene_permiso_rbac:
        # Fallback legacy: verificar nivel de rol
        current_level = _get_role_level(current_user.get('role', ''))
        if current_level < 3:  # Mínimo Administrador
            raise HTTPException(status_code=403, detail="No autorizado")
    
    # Obtener usuario objetivo
    target_user = await repo.find_user_by_id(user_id)
    if not target_user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")
    
    # Verificar jerarquía (regla de negocio existente - NO MODIFICAR)
    if not _can_manage_user(current_user, target_user):
        raise HTTPException(
            status_code=403, 
            detail="No tiene permisos para eliminar usuarios SuperAdministrador"
        )
    
    # CIERRE PILOTO RBAC: Verificar alcance organizacional
    db = repo.get_db()
    verificacion_alcance = await verificar_usuario_en_alcance(current_user, target_user, db)
    
    if not verificacion_alcance['permitido']:
        logger.warning(f"DELETE /api/users/{user_id} DENEGADO por alcance: actor={current_user.get('email')}, "
                      f"target={target_user.get('email')}, razon={verificacion_alcance['razon']}")
        raise HTTPException(
            status_code=403, 
            detail="No tiene alcance para eliminar este usuario"
        )
    
    logger.info(f"DELETE /api/users/{user_id} PERMITIDO: actor={current_user.get('email')}, "
               f"target={target_user.get('email')}, razon={verificacion_alcance['razon']}")
    
    await repo.deactivate_user(user_id)
    return {"message": "Usuario desactivado"}


async def update_user_permissions(user_id: str, permissions: Dict, current_user: Dict) -> Dict:
    """
    RBAC-SCOPE-E HARDENED: Actualiza SOLO el alcance operativo de un usuario en EDARSAHUB SQL.

    Este endpoint NO administra permisos funcionales RBAC.
    Este endpoint NO administra roles.
    Este endpoint NO administra menú.

    Permitido:
    - allowed_servers
    - allowed_sucursales
    - allowed_warehouses

    Fuente canónica afectada:
    - Usuario_ServidoresAsignacion
    - Usuario_SucursalesAsignacion
    - Usuario_AlmacenesAsignacion
    """
    import pymssql
    import logging

    if not isinstance(permissions, dict):
        raise HTTPException(status_code=400, detail="Payload inválido: se esperaba un objeto JSON")

    allowed_keys = {
        "allowed_servers",
        "allowed_sucursales",
        "allowed_warehouses",
    }

    forbidden_keys = {
        "role",
        "roles",
        "rol",
        "permisos",
        "permissions",
        "modules",
        "modulos",
        "actions",
        "acciones",
        "menu",
        "menu_permissions",
        "effective_permissions",
        "sec_roles",
        "sec_rol",
        "sec_permisos",
        "sec_perfil",
        "sec_roles_alcance",
        "Usuario_Roles",
        "Usuario_RolesAsignacion",
        "Usuario_PermisosRolModulo",
        "Usuario_Modulos",
        "Usuario_Acciones",
        "Sistema_CatalogosPermisos",
    }

    received_keys = set(permissions.keys())
    blocked = sorted(received_keys & forbidden_keys)
    if blocked:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "Este endpoint solo actualiza alcance operativo; no modifica RBAC funcional, roles ni menú",
                "blocked_keys": blocked,
            },
        )

    unknown = sorted(received_keys - allowed_keys)
    if unknown:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "Llaves no soportadas para este endpoint",
                "allowed_keys": sorted(allowed_keys),
                "unknown_keys": unknown,
            },
        )

    if "allowed_servers" in permissions and not isinstance(permissions.get("allowed_servers") or [], list):
        raise HTTPException(status_code=400, detail="allowed_servers debe ser una lista")

    if "allowed_sucursales" in permissions and not isinstance(permissions.get("allowed_sucursales") or {}, dict):
        raise HTTPException(status_code=400, detail="allowed_sucursales debe ser un objeto por servidor")

    if "allowed_warehouses" in permissions and not isinstance(permissions.get("allowed_warehouses") or {}, dict):
        raise HTTPException(status_code=400, detail="allowed_warehouses debe ser un objeto por servidor")

    def _dedupe_codes(items: Any, field_name: str) -> List[str]:
        if items is None:
            return []
        if not isinstance(items, list):
            raise HTTPException(
                status_code=400,
                detail=f"{field_name} debe contener listas de códigos válidos",
            )
        deduped: List[str] = []
        seen: set[str] = set()
        for raw in items:
            if isinstance(raw, (dict, list, bool)):
                raise HTTPException(
                    status_code=400,
                    detail=f"Valor inválido en {field_name}",
                )
            val = str(raw or "").strip()
            if not val:
                continue
            low = val.lower()
            if low not in seen:
                seen.add(low)
                deduped.append(val)
        return deduped

    def _normalize_server_map(raw_map: Any, field_name: str) -> Dict[str, List[str]]:
        if raw_map is None:
            return {}
        if not isinstance(raw_map, dict):
            raise HTTPException(
                status_code=400,
                detail=f"{field_name} debe ser un objeto por servidor",
            )
        merged: Dict[str, List[str]] = {}
        seen_by_srv: Dict[str, set[str]] = {}
        canonical_key: Dict[str, str] = {}
        for raw_srv, raw_codes in raw_map.items():
            srv = str(raw_srv or "").strip()
            if not srv:
                continue
            codes = _dedupe_codes(raw_codes, field_name)
            low_srv = srv.lower()
            key = canonical_key.setdefault(low_srv, srv)
            bucket = merged.setdefault(key, [])
            seen = seen_by_srv.setdefault(low_srv, set())
            for code in codes:
                low_code = code.lower()
                if low_code not in seen:
                    seen.add(low_code)
                    bucket.append(code)
        return merged

    normalized_servers = (
        _dedupe_codes(permissions.get("allowed_servers"), "allowed_servers")
        if "allowed_servers" in permissions
        else None
    )
    normalized_sucursales = (
        _normalize_server_map(permissions.get("allowed_sucursales"), "allowed_sucursales")
        if "allowed_sucursales" in permissions
        else None
    )
    normalized_warehouses = (
        _normalize_server_map(permissions.get("allowed_warehouses"), "allowed_warehouses")
        if "allowed_warehouses" in permissions
        else None
    )

    # Consistencia: si se envía allowed_servers, no permitir sucursales/almacenes
    # para servidores no incluidos en allowed_servers.
    if normalized_servers is not None:
        allowed_srv_low = {s.lower() for s in normalized_servers}
        orphan_servers: List[str] = []
        for mapping in (normalized_sucursales or {}, normalized_warehouses or {}):
            for srv_key, codes in mapping.items():
                if codes and srv_key.lower() not in allowed_srv_low and srv_key not in orphan_servers:
                    orphan_servers.append(srv_key)
        if orphan_servers:
            raise HTTPException(
                status_code=400,
                detail={
                    "message": "No se pueden asignar sucursales o almacenes para servidores fuera de allowed_servers",
                    "orphan_servers": orphan_servers,
                },
            )

    # RBAC primero; fallback legacy temporal por compatibilidad.
    tiene_permiso_rbac = await verificar_permiso_rbac(current_user, "SISTEMA_USUARIOS_EDITAR")
    if not tiene_permiso_rbac:
        current_level = _get_role_level(current_user.get("role", ""))
        if current_level < 3:
            raise HTTPException(status_code=403, detail="No autorizado")

    user = await repo.find_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")

    # Verificar jerarquía.
    if not _can_manage_user(current_user, user):
        raise HTTPException(
            status_code=403,
            detail="No tiene permisos para modificar alcance de usuarios SuperAdministrador",
        )

    # Verificar alcance organizacional del actor sobre el usuario objetivo.
    db = repo.get_db()
    verificacion_alcance = await verificar_usuario_en_alcance(current_user, user, db)
    if not verificacion_alcance["permitido"]:
        logger.warning(
            f"PUT /api/users/{user_id}/permissions DENEGADO por alcance: "
            f"actor={current_user.get('email')}, target={user.get('email')}, "
            f"razon={verificacion_alcance['razon']}"
        )
        raise HTTPException(
            status_code=403,
            detail="No tiene alcance para modificar este usuario",
        )

    actor_role_code = str(current_user.get("role_code") or "").strip().upper()
    actor_is_superadmin = (
        _get_role_level(current_user.get("role", "")) >= 100
        or actor_role_code in {"SUPERADMIN", "SUPERADMINISTRADOR"}
    )

    conn = None

    try:
        conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10)
        cursor = conn.cursor()

        # Resolver UsuarioID SQL objetivo: aceptar tanto UsuarioID numérico como PublicUUID.
        ident = str(user_id)
        cursor.execute("""
            SELECT UsuarioID
            FROM Usuario_Catalogo
            WHERE (UsuarioID = TRY_CONVERT(INT, %s)
                   OR LOWER(CAST(PublicUUID AS VARCHAR(36))) = LOWER(%s))
              AND Activo = 1
        """, (ident, ident))

        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Usuario no encontrado en SQL")

        usuario_id_sql = int(row[0])

        # Resolver UsuarioID SQL del actor para trazabilidad CreadoPor / ModificadoPor.
        actor_usuario_id = None
        for key in ("_sql_usuario_id", "usuario_id", "UsuarioID"):
            raw_actor_id = current_user.get(key)
            if raw_actor_id is not None and not isinstance(raw_actor_id, bool):
                try:
                    parsed_id = int(str(raw_actor_id).strip())
                    if parsed_id > 0:
                        actor_usuario_id = parsed_id
                        break
                except (TypeError, ValueError):
                    pass

        if actor_usuario_id is None and current_user.get("email"):
            cursor.execute("""
                SELECT TOP 1 UsuarioID
                FROM Usuario_Catalogo
                WHERE LOWER(Email) = LOWER(%s)
                  AND Activo = 1
            """, (str(current_user.get("email")).strip(),))
            actor_row = cursor.fetchone()
            if actor_row and actor_row[0] is not None:
                try:
                    actor_usuario_id = int(actor_row[0])
                except (TypeError, ValueError):
                    actor_usuario_id = None

        # Anti-escalamiento: un administrador no SuperAdmin requiere identidad SQL verificable
        # y no puede auto-modificar su propio alcance operativo.
        if not actor_is_superadmin:
            if actor_usuario_id is None:
                raise HTTPException(
                    status_code=403,
                    detail="Identidad SQL del actor requerida para validar alcance RBAC",
                )
            if actor_usuario_id == usuario_id_sql:
                raise HTTPException(
                    status_code=403,
                    detail="Anti-escalamiento RBAC: no puede modificar su propio alcance operativo",
                )

        # Validación fail-closed de TODOS los servidores referenciados antes de escribir.
        requested_servers: List[str] = []
        requested_servers_seen: set[str] = set()
        for srv_candidate in (normalized_servers or []):
            low = srv_candidate.lower()
            if low not in requested_servers_seen:
                requested_servers_seen.add(low)
                requested_servers.append(srv_candidate)
        for mapping in (normalized_sucursales or {}, normalized_warehouses or {}):
            for srv_candidate, codes in mapping.items():
                if not codes:
                    continue
                low = srv_candidate.lower()
                if low not in requested_servers_seen:
                    requested_servers_seen.add(low)
                    requested_servers.append(srv_candidate)

        canonical_server_ids: Dict[str, str] = {}
        invalid_servers: List[str] = []
        for srv_uuid in requested_servers:
            cursor.execute("""
                SELECT id
                FROM Servidores_Conexiones
                WHERE LOWER(CAST(id AS VARCHAR(36))) = %s AND activo = 1
            """, (srv_uuid.lower(),))
            srv_row = cursor.fetchone()
            if srv_row and srv_row[0] is not None:
                canonical_server_ids[srv_uuid.lower()] = str(srv_row[0]).strip()
            else:
                invalid_servers.append(srv_uuid)

        if invalid_servers:
            raise HTTPException(
                status_code=400,
                detail={
                    "message": "Uno o más servidores no existen o están inactivos",
                    "invalid_servers": invalid_servers,
                },
            )

        # Anti-escalamiento RBAC de alcance para administradores no SuperAdmin:
        # no pueden otorgar servidores, sucursales ni almacenes fuera de su alcance autorizado.
        if not actor_is_superadmin and requested_servers:
            cursor.execute("""
                SELECT DISTINCT EmpresaID
                FROM (
                    SELECT EmpresaID
                    FROM dbo.Usuario_EmpresasAsignacion
                    WHERE UsuarioID = %s AND ISNULL(Activo, 1) = 1 AND EmpresaID IS NOT NULL
                    UNION
                    SELECT EmpresaID
                    FROM dbo.Usuario_RolesContexto
                    WHERE UsuarioID = %s AND ISNULL(Activo, 1) = 1 AND EmpresaID IS NOT NULL
                ) emp
            """, (actor_usuario_id, actor_usuario_id))
            actor_empresas = {
                int(r[0]) for r in (cursor.fetchall() or []) if r and r[0] is not None
            }

            cursor.execute("""
                SELECT DISTINCT LOWER(CAST(ServidorID AS VARCHAR(36)))
                FROM dbo.Usuario_ServidoresAsignacion
                WHERE UsuarioID = %s AND ISNULL(Activo, 1) = 1
            """, (actor_usuario_id,))
            actor_servers = {
                str(r[0]).strip().lower() for r in (cursor.fetchall() or []) if r and r[0]
            }

            if not actor_empresas and not actor_servers:
                raise HTTPException(
                    status_code=403,
                    detail="Anti-escalamiento RBAC: el actor no posee alcance asignable verificable",
                )

            unauthorized_servers: List[str] = []
            for srv_uuid in requested_servers:
                low_srv = srv_uuid.lower()
                cursor.execute("""
                    SELECT DISTINCT EmpresaID
                    FROM (
                        SELECT EmpresaID
                        FROM dbo.Servidores_Conexiones
                        WHERE LOWER(CAST(id AS VARCHAR(36))) = %s AND EmpresaID IS NOT NULL
                        UNION
                        SELECT EmpresaID
                        FROM dbo.Sistema_EmpresasServidores
                        WHERE LOWER(CAST(ServidorID AS VARCHAR(36))) = %s AND ISNULL(Activo, 1) = 1 AND EmpresaID IS NOT NULL
                        UNION
                        SELECT s.EmpresaID
                        FROM dbo.Sistema_SucursalServidorMapeo m
                        INNER JOIN dbo.Sistema_Sucursales s
                            ON s.SucursalID = m.SucursalID AND ISNULL(s.Activo, 1) = 1
                        WHERE LOWER(CAST(m.ServidorID AS VARCHAR(36))) = %s AND ISNULL(m.Activo, 1) = 1 AND s.EmpresaID IS NOT NULL
                    ) se
                """, (low_srv, low_srv, low_srv))
                srv_empresas = {
                    int(r[0]) for r in (cursor.fetchall() or []) if r and r[0] is not None
                }
                if low_srv not in actor_servers and not (srv_empresas and (srv_empresas & actor_empresas)):
                    unauthorized_servers.append(srv_uuid)

            if unauthorized_servers:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "message": "Anti-escalamiento RBAC: servidor fuera del alcance autorizado del actor",
                        "unauthorized_servers": unauthorized_servers,
                    },
                )

            # Verificar que sucursales solicitadas no pertenezcan a empresas ajenas al actor.
            for srv_uuid, codes in (normalized_sucursales or {}).items():
                if not codes:
                    continue
                low_srv = srv_uuid.lower()
                cursor.execute("""
                    SELECT DISTINCT
                        LOWER(LTRIM(RTRIM(COALESCE(NULLIF(m.SucursalOrigenID, ''), s.CodigoSucursal)))) AS Codigo,
                        s.EmpresaID
                    FROM dbo.Sistema_SucursalServidorMapeo m
                    INNER JOIN dbo.Sistema_Sucursales s
                        ON s.SucursalID = m.SucursalID AND ISNULL(s.Activo, 1) = 1
                    WHERE LOWER(CAST(m.ServidorID AS VARCHAR(36))) = %s
                      AND ISNULL(m.Activo, 1) = 1
                    UNION
                    SELECT DISTINCT
                        LOWER(LTRIM(RTRIM(CodigoSucursalSistema))) AS Codigo,
                        EmpresaID
                    FROM dbo.Sistema_EmpresasServidores
                    WHERE LOWER(CAST(ServidorID AS VARCHAR(36))) = %s
                      AND ISNULL(Activo, 1) = 1
                      AND NULLIF(LTRIM(RTRIM(CodigoSucursalSistema)), '') IS NOT NULL
                """, (low_srv, low_srv))
                branch_companies: Dict[str, set[int]] = {}
                for r in (cursor.fetchall() or []):
                    if r and r[0] and r[1] is not None:
                        branch_companies.setdefault(str(r[0]).strip().lower(), set()).add(int(r[1]))

                unauthorized_suc = [
                    code
                    for code in codes
                    if code.lower() in branch_companies
                    and not (branch_companies[code.lower()] & actor_empresas)
                ]
                if unauthorized_suc:
                    raise HTTPException(
                        status_code=403,
                        detail={
                            "message": "Anti-escalamiento RBAC: sucursal fuera del alcance corporativo del actor",
                            "server_id": canonical_server_ids.get(low_srv, srv_uuid),
                            "unauthorized_sucursales": unauthorized_suc,
                        },
                    )

            # Verificar que almacenes físicos solicitados no pertenezcan a empresas ajenas al actor.
            for srv_uuid, codes in (normalized_warehouses or {}).items():
                if not codes:
                    continue
                low_srv = srv_uuid.lower()
                cursor.execute("""
                    SELECT DISTINCT
                        LOWER(LTRIM(RTRIM(a.CodigoAlmacen))) AS Codigo,
                        a.EmpresaID
                    FROM dbo.Inventario_Almacenes a
                    INNER JOIN dbo.Sistema_SucursalServidorMapeo m
                        ON m.SucursalID = a.SucursalID AND ISNULL(m.Activo, 1) = 1
                    WHERE LOWER(CAST(m.ServidorID AS VARCHAR(36))) = %s
                      AND ISNULL(a.Activo, 1) = 1
                      AND a.EmpresaID IS NOT NULL
                """, (low_srv,))
                wh_companies: Dict[str, set[int]] = {}
                for r in (cursor.fetchall() or []):
                    if r and r[0] and r[1] is not None:
                        wh_companies.setdefault(str(r[0]).strip().lower(), set()).add(int(r[1]))

                unauthorized_wh = [
                    code
                    for code in codes
                    if code.lower() in wh_companies
                    and not (wh_companies[code.lower()] & actor_empresas)
                ]
                if unauthorized_wh:
                    raise HTTPException(
                        status_code=403,
                        detail={
                            "message": "Anti-escalamiento RBAC: almacén fuera del alcance corporativo del actor",
                            "server_id": canonical_server_ids.get(low_srv, srv_uuid),
                            "unauthorized_warehouses": unauthorized_wh,
                        },
                    )

        modificado_por = actor_usuario_id
        creado_por = actor_usuario_id
        updated_fields: List[str] = []

        # 1. ACTUALIZAR SERVIDORES (deduplicados, validados y con trazabilidad)
        if normalized_servers is not None:
            updated_fields.append("allowed_servers")
            cursor.execute("""
                UPDATE Usuario_ServidoresAsignacion
                SET Activo = 0, FechaModificacion = GETDATE(), ModificadoPor = %s,
                    Observaciones = CONCAT(ISNULL(Observaciones, ''), ' | Desactivado RBAC-SCOPE-E-HARDENED')
                WHERE UsuarioID = %s AND Activo = 1
            """, (modificado_por, usuario_id_sql))

            for server_uuid in normalized_servers:
                canonical_sid = canonical_server_ids[server_uuid.lower()]
                cursor.execute("""
                    INSERT INTO Usuario_ServidoresAsignacion
                    (UsuarioID, ServidorID, LegacyMongoValue, Activo, FechaCreacion, CreadoPor, Observaciones)
                    VALUES (%s, %s, %s, 1, GETDATE(), %s, 'RBAC-SCOPE-E-HARDENED: Escritura SQL productiva')
                """, (usuario_id_sql, canonical_sid, canonical_sid, creado_por))

        # 2. ACTUALIZAR SUCURSALES (deduplicadas, validadas y con trazabilidad)
        if normalized_sucursales is not None:
            updated_fields.append("allowed_sucursales")
            cursor.execute("""
                UPDATE Usuario_SucursalesAsignacion
                SET Activo = 0, FechaModificacion = GETDATE(), ModificadoPor = %s,
                    Observaciones = CONCAT(ISNULL(Observaciones, ''), ' | Desactivado RBAC-SCOPE-E-HARDENED')
                WHERE UsuarioID = %s AND Activo = 1
            """, (modificado_por, usuario_id_sql))

            for server_uuid, sucursales in normalized_sucursales.items():
                if not sucursales:
                    continue
                canonical_sid = canonical_server_ids[server_uuid.lower()]
                for suc_codigo in sucursales:
                    cursor.execute("""
                        INSERT INTO Usuario_SucursalesAsignacion
                        (UsuarioID, ServidorID, SucursalCodigo, LegacyMongoValue, Activo, FechaCreacion, CreadoPor, Observaciones)
                        VALUES (%s, %s, %s, %s, 1, GETDATE(), %s, 'RBAC-SCOPE-E-HARDENED: Escritura SQL productiva')
                    """, (usuario_id_sql, canonical_sid, suc_codigo, suc_codigo, creado_por))

        # 3. ACTUALIZAR ALMACENES (deduplicados, validados y con trazabilidad)
        if normalized_warehouses is not None:
            updated_fields.append("allowed_warehouses")
            cursor.execute("""
                UPDATE Usuario_AlmacenesAsignacion
                SET Activo = 0, FechaModificacion = GETDATE(), ModificadoPor = %s,
                    Observaciones = CONCAT(ISNULL(Observaciones, ''), ' | Desactivado RBAC-SCOPE-E-HARDENED')
                WHERE UsuarioID = %s AND Activo = 1
            """, (modificado_por, usuario_id_sql))

            for server_uuid, almacenes in normalized_warehouses.items():
                if not almacenes:
                    continue
                canonical_sid = canonical_server_ids[server_uuid.lower()]
                for alm_codigo in almacenes:
                    cursor.execute("""
                        INSERT INTO Usuario_AlmacenesAsignacion
                        (UsuarioID, ServidorID, AlmacenCodigo, LegacyMongoValue, Activo, FechaCreacion, CreadoPor, Observaciones)
                        VALUES (%s, %s, %s, %s, 1, GETDATE(), %s, 'RBAC-SCOPE-E-HARDENED: Escritura SQL productiva')
                    """, (usuario_id_sql, canonical_sid, alm_codigo, alm_codigo, creado_por))

        conn.commit()

        logging.info(
            f"[RBAC-SCOPE-E-HARDENED] Alcance actualizado en SQL para usuario {user_id} "
            f"por {current_user.get('email')} (actor_usuario_id={actor_usuario_id})"
        )
        return {
            "message": "Alcance operativo actualizado",
            "updated_fields": updated_fields,
            "actor_usuario_id": actor_usuario_id,
        }

    except HTTPException:
        if conn:
            conn.rollback()
        raise

    except pymssql.Error as e:
        if conn:
            conn.rollback()
        logging.error(f"[RBAC-SCOPE-E-HARDENED] Error SQL al actualizar alcance: {e}")
        raise HTTPException(status_code=500, detail=f"Error al guardar alcance en SQL")

    except Exception as e:
        if conn:
            conn.rollback()
        logging.exception(f"[RBAC-SCOPE-E-HARDENED] Error inesperado al actualizar alcance: {e}")
        raise HTTPException(status_code=500, detail="Error inesperado al guardar alcance")

    finally:
        if conn:
            conn.close()


async def create_user_admin(user_data: Dict, current_user: Dict) -> Dict:
    """
    FASE 11: Crea un usuario desde administración (endpoint administrativo).
    
    Este endpoint es DIFERENTE de POST /auth/register:
    - Requiere autenticación
    - Requiere permiso SISTEMA_USUARIOS_CREAR o fallback legacy
    - NO genera token JWT (el usuario nuevo debe hacer login)
    - Respeta jerarquía de roles (no puede crear SuperAdmin sin ser SuperAdmin)
    
    Orden de acceso:
    1. Si tiene permiso RBAC (sec_permisos/sec_roles/sec_rol/SuperAdmin) → ACCESO
    2. Si NO tiene RBAC pero role_level >= 3 (Administrador+) → ACCESO (fallback legacy)
    3. Si no cumple ninguna → DENEGADO
    
    Args:
        user_data: Dict con email, name, password, role y permisos opcionales
        current_user: Usuario que realiza la creación
        
    Returns:
        Dict con datos del usuario creado (sin password ni token)
        
    Raises:
        HTTPException 403: Si no tiene permisos o intenta crear SuperAdmin sin serlo
        HTTPException 400: Si el email ya existe o datos inválidos
    """
    # FASE 11: Verificar permiso RBAC primero
    tiene_permiso_rbac = await verificar_permiso_rbac(current_user, 'SISTEMA_USUARIOS_CREAR')
    
    if not tiene_permiso_rbac:
        # Fallback legacy: verificar nivel de rol
        current_level = _get_role_level(current_user.get('role', ''))
        if current_level < 3:  # Mínimo Administrador
            raise HTTPException(status_code=403, detail="No autorizado para crear usuarios")
    
    # Validar campos requeridos
    email = user_data.get('email')
    name = user_data.get('name')
    password = user_data.get('password')
    role = user_data.get('role', 'Usuario')
    
    if not email or not name or not password:
        raise HTTPException(status_code=400, detail="Email, nombre y contraseña son requeridos")

    valid_password, password_error = validate_password_strength(password)
    if not valid_password:
        raise HTTPException(status_code=400, detail=password_error)
    
    # Regla de jerarquía: solo SuperAdmin puede crear SuperAdmin
    current_level = _get_role_level(current_user.get('role', ''))
    if role == 'SuperAdministrador' and current_level < 100:
        raise HTTPException(
            status_code=403,
            detail="Solo un SuperAdministrador puede crear usuarios SuperAdministrador"
        )
    
    # Verificar si el email ya existe
    existing = await repo.find_user_by_email(email)
    if existing:
        raise HTTPException(status_code=400, detail="El email ya está registrado")
    
    # Hash de contraseña
    hashed_pw = hash_password(password)
    
    # Crear usuario
    new_user = {
        "id": str(uuid.uuid4()),
        "email": email,
        "name": name,
        "role": role,
        "telefono": user_data.get('telefono'),
        "sucursales": user_data.get('sucursales', []),
        "allowed_servers": user_data.get('allowed_servers', []),
        "allowed_sucursales": user_data.get('allowed_sucursales', {}),
        "allowed_warehouses": user_data.get('allowed_warehouses', {}),
        "active": True,
        "password_hash": hashed_pw,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": current_user.get('id')  # Trazabilidad
    }
    
    await repo.create_user(new_user)
    
    # Retornar sin hash de password.
    user_response = {k: v for k, v in new_user.items() if k not in ('password_hash',)}
    
    return {"message": "Usuario creado exitosamente", "user": user_response}


# ============================================================================
# ROLES CRUD
# ============================================================================

async def get_roles(current_user: Dict) -> List[Dict]:
    """
    Obtiene todos los roles, creando los predeterminados si no existen.
    
    FASE 9: Protección con permiso RBAC SISTEMA_ROLES_VER + fallback legacy.
    
    Orden de acceso:
    1. Si tiene permiso RBAC (sec_permisos/sec_roles/sec_rol/SuperAdmin) → ACCESO
    2. Si NO tiene RBAC pero role_level >= 3 (Administrador+) → ACCESO (fallback legacy)
    3. Si no cumple ninguna → DENEGADO
    
    Raises:
        HTTPException 403: Si no tiene permisos de gestión de roles
    """
    # FASE 9: Verificar permiso RBAC primero
    tiene_permiso_rbac = await verificar_permiso_rbac(current_user, 'SISTEMA_ROLES_VER')
    
    if not tiene_permiso_rbac:
        # Fallback legacy: verificar nivel de rol
        current_level = _get_role_level(current_user.get('role', ''))
        if current_level < 3:  # Mínimo Administrador
            raise HTTPException(status_code=403, detail="No autorizado")
    
    roles = await repo.get_all_roles()
    
    # Si no hay roles, crear los predeterminados
    if not roles:
        roles = await repo.create_default_roles(DEFAULT_ROLES)
    
    return roles


async def create_role(role_data: Dict, current_user: Dict) -> Dict:
    """
    Crea un nuevo rol.
    
    FASE 11: Protección con permiso RBAC SISTEMA_ROLES_CREAR + fallback legacy.
    
    Orden de acceso:
    1. Si tiene permiso RBAC (sec_permisos/sec_roles/sec_rol/SuperAdmin) → ACCESO
    2. Si NO tiene RBAC pero role_level >= 3 (Administrador+) → ACCESO (fallback legacy)
    3. Si no cumple ninguna → DENEGADO
    
    Raises:
        HTTPException 403: Si no tiene permisos
        HTTPException 400: Si ya existe un rol con ese nombre
    """
    # FASE 11: Verificar permiso RBAC primero
    tiene_permiso_rbac = await verificar_permiso_rbac(current_user, 'SISTEMA_ROLES_CREAR')
    
    if not tiene_permiso_rbac:
        # Fallback legacy: verificar nivel de rol
        current_level = _get_role_level(current_user.get('role', ''))
        if current_level < 3:  # Mínimo Administrador
            raise HTTPException(status_code=403, detail="No autorizado")
    
    # Verificar duplicado
    existing = await repo.find_role_by_name(role_data.get("nombre"))
    if existing:
        raise HTTPException(status_code=400, detail="Ya existe un rol con ese nombre")
    
    new_role = {
        "id": str(uuid.uuid4()),
        "nombre": role_data.get("nombre", ""),
        "descripcion": role_data.get("descripcion", ""),
        "permisos": role_data.get("permisos", []),
        "es_sistema": False,
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    
    return await repo.create_role(new_role)


async def update_role(role_id: str, role_data: Dict, current_user: Dict) -> Dict:
    """
    Actualiza un rol existente.
    
    FASE 10: Protección con permiso RBAC SISTEMA_ROLES_EDITAR + fallback legacy.
    
    Raises:
        HTTPException 403: Si no tiene permisos
        HTTPException 404: Si el rol no existe
        HTTPException 400: Si se intenta duplicar nombre
    """
    # FASE 10: Verificar permiso RBAC primero
    tiene_permiso_rbac = await verificar_permiso_rbac(current_user, 'SISTEMA_ROLES_EDITAR')
    
    if not tiene_permiso_rbac:
        # Fallback legacy: verificar nivel de rol
        current_level = _get_role_level(current_user.get('role', ''))
        if current_level < 3:  # Mínimo Administrador
            raise HTTPException(status_code=403, detail="No autorizado")
    
    existing = await repo.find_role_by_id(role_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Rol no encontrado")
    
    update_data = {}
    if "descripcion" in role_data:
        update_data["descripcion"] = role_data["descripcion"]
    if "permisos" in role_data:
        update_data["permisos"] = role_data["permisos"]
    
    # Solo permitir cambiar nombre si no es rol de sistema
    if not existing.get("es_sistema") and "nombre" in role_data:
        if role_data["nombre"] != existing["nombre"]:
            dup = await repo.find_role_by_name(role_data["nombre"])
            if dup:
                raise HTTPException(status_code=400, detail="Ya existe un rol con ese nombre")
        update_data["nombre"] = role_data["nombre"]
    
    return await repo.update_role(role_id, update_data)


async def delete_role(role_id: str, current_user: Dict) -> Dict:
    """
    Elimina un rol (solo roles no de sistema).
    
    FASE 10: Protección con permiso RBAC SISTEMA_ROLES_ELIMINAR + fallback legacy.
    
    Raises:
        HTTPException 403: Si no tiene permisos
        HTTPException 404: Si el rol no existe
        HTTPException 400: Si es rol de sistema o tiene usuarios asignados
    """
    # FASE 10: Verificar permiso RBAC primero
    tiene_permiso_rbac = await verificar_permiso_rbac(current_user, 'SISTEMA_ROLES_ELIMINAR')
    
    if not tiene_permiso_rbac:
        # Fallback legacy: verificar nivel de rol
        current_level = _get_role_level(current_user.get('role', ''))
        if current_level < 3:  # Mínimo Administrador
            raise HTTPException(status_code=403, detail="No autorizado")
    
    existing = await repo.find_role_by_id(role_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Rol no encontrado")
    
    # Reglas de negocio existentes - NO MODIFICAR
    if existing.get("es_sistema"):
        raise HTTPException(status_code=400, detail="No se pueden eliminar roles de sistema")
    
    # Verificar usuarios con este rol
    users_count = await repo.count_users_with_role(existing["nombre"])
    if users_count > 0:
        raise HTTPException(
            status_code=400, 
            detail=f"No se puede eliminar: {users_count} usuario(s) tienen este rol asignado"
        )
    
    await repo.delete_role(role_id)
    return {"message": "Rol eliminado"}


__all__ = [
    # Auth
    'register_user',
    'login_user',
    # Users
    'get_users',
    'create_user_admin',  # FASE 11
    'update_user',
    'delete_user',
    'update_user_permissions',
    # Roles
    'get_roles',
    'create_role',
    'update_role',
    'delete_role',
]
