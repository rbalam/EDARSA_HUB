from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Rutas de Conexiones API Locales
===============================
Endpoints REST para gestionar conexiones a APIs locales.

ARQUITECTURA:
- Todas las operaciones CRUD van a EDARSAHUB SQL (fuente primaria)
- MongoDB solo se usa como caché/log (no autoritativo)
- Errores de EDARSAHUB SQL se propagan al cliente
- Errores de MongoDB se registran pero no bloquean la operación
"""

import logging
from typing import Optional
from fastapi import APIRouter, HTTPException, Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from typing import List

from .repository import (
    list_api_connections,
    get_api_connection,
    create_api_connection,
    update_api_connection,
    delete_api_connection,
    sync_all_to_mongo_cache,
    test_api_connection_health,
    check_duplicate_api,
    get_api_replication_policy,
    update_api_replication_policy,
)
from .assignment_repository import (
    list_api_operational_assignments,
    upsert_api_operational_assignment,
    deactivate_api_operational_assignment,
)
from core.rbac.middleware import require_explicit_permission

router = APIRouter(prefix="/api-connections", tags=["API Connections"])
security = HTTPBearer()


# ============================================================================
# SCHEMAS
# ============================================================================

class ApiConnectionCreate(BaseModel):
    name: str = Field(..., description="Nombre de la conexión (único)")
    url: str = Field(..., description="URL del endpoint API (único)")
    api_key: Optional[str] = Field(None, description="API Key para autenticación")
    tipo: str = Field("MPRO", description="Tipo de sistema (MPRO, SoftRestaurant)")
    solo_ventas_dia: bool = Field(True, description="Compatibilidad de lectura; la relación operativa se administra por assignments")
    activo: bool = Field(True, description="Si la conexión está activa")
    visible_en_operaciones: bool = Field(False, description="Visible en módulo Operaciones")


class ApiConnectionUpdate(BaseModel):
    name: Optional[str] = None
    url: Optional[str] = None
    api_key: Optional[str] = None
    tipo: Optional[str] = None
    solo_ventas_dia: Optional[bool] = None
    activo: Optional[bool] = None
    visible_en_operaciones: Optional[bool] = None


class ApiOperationalAssignmentRequest(BaseModel):
    empresa_id: int
    unidad_negocio_id: Optional[str] = Field(None, min_length=1, max_length=36)
    sucursal_id: Optional[int] = Field(None, ge=1)
    sucursal_origen_id: Optional[str] = Field(None, max_length=50)
    rol_conexion: str = Field("VENTAS_DIA_API_LOCAL")
    numero_sucursal_sistema: Optional[int] = None
    codigo_sucursal_sistema: Optional[str] = None
    nombre_sucursal_sistema: Optional[str] = None
    prioridad: int = Field(1, ge=1)
    es_principal: bool = True


class ApiReplicationPolicyRequest(BaseModel):
    enabled: bool
    cutoff_time: str = Field(..., pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    timezone: str = Field(..., min_length=1)


class TestConnectionRequest(BaseModel):
    url: str
    api_key: Optional[str] = None


class TestQueryRequest(BaseModel):
    """Request para probar consulta SQL asociada a una conexión."""
    unidad_negocio_id: Optional[str] = Field(None, min_length=1, max_length=36)
    sql_query: str = Field(..., description="Consulta SQL (solo SELECT)")
    tipo_uso: str = Field("Otro", description="Tipo de uso: Ventas del día, Inventario, Cortes, Compras, Otro")
    nombre_consulta: Optional[str] = Field(None, description="Nombre descriptivo de la consulta")
    timeout: int = Field(30, ge=5, le=120, description="Timeout en segundos")


class TestQueryDraftRequest(BaseModel):
    """Request para probar consulta sin conexión guardada (alta nueva)."""
    url: str = Field(..., description="URL del endpoint API")
    api_key: Optional[str] = Field(None, description="API Key")
    sql_query: str = Field(..., description="Consulta SQL (solo SELECT)")
    timeout: int = Field(30, ge=5, le=120, description="Timeout en segundos")


# ============================================================================
# DEPENDENCIAS
# ============================================================================

_verify_token = None

def set_verify_token(func):
    global _verify_token
    _verify_token = func

def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if _verify_token is None:
        raise HTTPException(status_code=500, detail="Auth not configured")
    return _verify_token(credentials.credentials)


def _resolve_verified_usuario_id(user: Optional[dict]) -> Optional[int]:
    """Resuelve UsuarioID SQL canónico únicamente desde el email verificado."""
    from core.auth.sql_user_identity import resolve_sql_usuario_id
    email = (user or {}).get("email")
    if not isinstance(email, str) or not email.strip():
        return None
    try:
        return resolve_sql_usuario_id({"email": email.strip()})
    except Exception:
        return None


def _enforce_empresa_scope(user: Optional[dict], empresa_id: int) -> None:
    """Valida alcance de empresa fail-closed (SUPERADMIN conserva autoridad máxima)."""
    from core.rbac_sql.runtime import can_access_empresa_sql
    from core.rbac_sql.service import RBACSQLService
    usuario_id = _resolve_verified_usuario_id(user)
    if not usuario_id:
        raise HTTPException(status_code=403, detail="Sin permiso para acceder a esta empresa")
    try:
        if RBACSQLService._has_superadmin_role(usuario_id):
            return
        if can_access_empresa_sql(usuario_id, empresa_id):
            return
    except Exception:
        pass
    raise HTTPException(status_code=403, detail="Sin permiso para acceder a esta empresa")


async def _enforce_api_connection_scope(
    user: Optional[dict],
    api_id: str,
    *,
    allow_unassigned_empresa: bool = False,
) -> dict:
    """Valida identidad SQL y alcance empresa/servidor antes de leer o mutar una API_LOCAL."""
    from core.rbac_sql.runtime import can_access_empresa_sql, can_access_servidor_sql
    from core.rbac_sql.service import RBACSQLService
    from .universal_test_routes import (
        API_CONNECTION_ACCESS_DENIED_DETAIL,
        API_CONNECTION_MISSING_EMPRESAID_DETAIL,
        get_api_connection_raw_for_auth,
    )

    try:
        connection_raw = get_api_connection_raw_for_auth(api_id)
    except RuntimeError:
        raise HTTPException(status_code=503, detail="Error accediendo a EDARSAHUB SQL")
    if connection_raw is None:
        raise HTTPException(status_code=404, detail="Conexión API no encontrada")

    usuario_id = _resolve_verified_usuario_id(user)
    if not usuario_id:
        raise HTTPException(status_code=403, detail=API_CONNECTION_ACCESS_DENIED_DETAIL)

    canonical_id = str(connection_raw.get("id") or api_id).strip()
    try:
        if RBACSQLService._has_superadmin_role(usuario_id):
            return connection_raw
    except Exception:
        raise HTTPException(status_code=403, detail=API_CONNECTION_ACCESS_DENIED_DETAIL)

    candidate_empresa_ids = []
    if connection_raw.get("EmpresaID") is not None:
        candidate_empresa_ids.append(connection_raw["EmpresaID"])
    else:
        try:
            for item in list_api_operational_assignments(canonical_id) or []:
                eid = item.get("empresa_id")
                if eid is not None and eid not in candidate_empresa_ids:
                    candidate_empresa_ids.append(eid)
        except Exception:
            candidate_empresa_ids = []

    if candidate_empresa_ids:
        try:
            if any(can_access_empresa_sql(usuario_id, eid) for eid in candidate_empresa_ids):
                return connection_raw
        except Exception:
            pass
        raise HTTPException(status_code=403, detail=API_CONNECTION_ACCESS_DENIED_DETAIL)

    if allow_unassigned_empresa:
        try:
            if can_access_servidor_sql(usuario_id, canonical_id):
                return connection_raw
        except Exception:
            pass
        raise HTTPException(status_code=403, detail=API_CONNECTION_ACCESS_DENIED_DETAIL)

    raise HTTPException(status_code=409, detail=API_CONNECTION_MISSING_EMPRESAID_DETAIL)


async def _filter_api_connections_for_user(apis: list, user: Optional[dict]) -> list:
    """Filtra listado de conexiones API según alcance SQL canónico (fail-closed)."""
    from core.rbac_sql.service import RBACSQLService
    usuario_id = _resolve_verified_usuario_id(user)
    if not usuario_id:
        return []
    try:
        if RBACSQLService._has_superadmin_role(usuario_id):
            return apis
        allowed_empresas = {
            str(r.get("EmpresaID")).strip()
            for r in (RBACSQLService.get_empresas(usuario_id) or [])
            if r.get("EmpresaID") is not None
        }
        allowed_servers = {
            str(r.get("ServidorID")).strip().lower()
            for r in (RBACSQLService.get_servidores(usuario_id) or [])
            if r.get("ServidorID")
        }
        branch_servers = {
            str(r.get("ServidorID")).strip().lower()
            for r in (RBACSQLService.get_sucursales(usuario_id) or [])
            if r.get("ServidorID")
        }
        scoped_servers = allowed_servers | branch_servers
    except Exception:
        return []

    filtered = []
    for api in apis or []:
        aid = str(api.get("id") or "").strip().lower()
        mid = str(api.get("mongodb_id") or "").strip().lower()
        if (aid and aid in scoped_servers) or (mid and mid in scoped_servers):
            filtered.append(api)
            continue
        raw_eid = api.get("EmpresaID") if api.get("EmpresaID") is not None else api.get("empresa_id")
        if raw_eid is not None and str(raw_eid).strip() in allowed_empresas:
            filtered.append(api)
            continue
        if aid and allowed_empresas:
            try:
                assignments = list_api_operational_assignments(str(api.get("id")))
                if any(
                    str(item.get("empresa_id")).strip() in allowed_empresas
                    for item in (assignments or [])
                    if item.get("empresa_id") is not None
                ):
                    filtered.append(api)
            except Exception:
                continue
    return filtered


# ============================================================================
# ENDPOINTS - LECTURA (DESDE EDARSAHUB SQL)
# ============================================================================

@router.get("")
async def list_apis(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_VER")),
):
    """
    Lista las conexiones API activas dentro del alcance del usuario.
    FUENTE: EDARSAHUB SQL (autoritativa).
    """
    user = get_current_user(credentials)
    try:
        apis = await list_api_connections()
        apis = await _filter_api_connections_for_user(apis, user)
        return {
            "success": True,
            "data": apis,
            "count": len(apis),
            "source": "EDARSAHUB_SQL"
        }
    except RuntimeError as e:
        logging.error(f"[API_CONNECTIONS] Error listando: {e}")
        raise HTTPException(status_code=503, detail=f"Error accediendo a base de datos")
    except Exception as e:
        logging.error(f"[API_CONNECTIONS] Error inesperado: {e}")
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.get("/check-duplicate")
async def check_dup(
    name: str = None,
    url: str = None,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_VER")),
):
    """Verifica si existe una conexión con el mismo nombre o URL sin filtrar datos de otras empresas."""
    user = get_current_user(credentials)
    if not name and not url:
        raise HTTPException(status_code=400, detail="Proporciona name o url")

    try:
        duplicate = check_duplicate_api(name or '', url or '')
    except RuntimeError:
        raise HTTPException(
            status_code=503,
            detail="No se pudo verificar duplicados en EDARSAHUB SQL",
        )
    if duplicate is None:
        return {
            "exists": False,
            "duplicate": None,
        }

    visible = await _filter_api_connections_for_user([duplicate], user)
    if visible:
        return {
            "exists": True,
            "duplicate": duplicate,
        }
    return {
        "exists": True,
        "duplicate": None,
        "restricted": True,
    }


@router.get("/{api_id}")
async def get_api(
    api_id: str,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_VER")),
):
    """
    Obtiene una conexión API por ID tras validar alcance RBAC.
    FUENTE: EDARSAHUB SQL (autoritativa).
    """
    user = get_current_user(credentials)
    try:
        connection_raw = await _enforce_api_connection_scope(
            user, api_id, allow_unassigned_empresa=True
        )
        canonical_id = str(connection_raw.get("id") or api_id).strip()
        api = await get_api_connection(canonical_id)
        if not api:
            raise HTTPException(status_code=404, detail="Conexión API no encontrada en EDARSAHUB SQL")
        return {"success": True, "data": api, "source": "EDARSAHUB_SQL"}
    except HTTPException:
        raise
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=f"Error accediendo a base de datos")
    except Exception as e:
        raise HTTPException(status_code=500, detail="Error interno del servidor")


# ============================================================================
# ASIGNACIONES OPERATIVAS OPCIONALES
# ============================================================================

def _authorized_api_eligible_branches(user, api_id, *, empresa_id: Optional[int] = None):
    from core.rbac_sql.service import RBACSQLService
    from core.rbac_sql.runtime import can_access_empresa_sql
    from .assignment_repository import list_eligible_api_operational_targets
    uid = _resolve_verified_usuario_id(user)
    if not uid:
        raise HTTPException(status_code=403, detail="No se pudo validar la identidad de la sesión")
    rows = list_eligible_api_operational_targets(api_id, empresa_id=empresa_id)
    if RBACSQLService._has_superadmin_role(uid):
        return rows
    allowed_sucursales = {
        int(x["SucursalID"])
        for x in (RBACSQLService.get_sucursales(uid) or [])
        if x.get("SucursalID") is not None
    }
    allowed_empresas = {
        int(x["EmpresaID"])
        for x in (RBACSQLService.get_empresas(uid) or [])
        if x.get("EmpresaID") is not None
    }
    filtered = []
    for row in rows:
        sid = int(row["sucursal_id"])
        eid = int(row["empresa_id"])
        if sid in allowed_sucursales or (not allowed_sucursales and eid in allowed_empresas and can_access_empresa_sql(uid, eid)):
            filtered.append(row)
    return filtered


def _authorized_api_units_with_meta(user, api_id, *, empresa_id: Optional[int] = None):
    from core.rbac_sql.service import RBACSQLService
    from .assignment_repository import list_api_units
    uid = _resolve_verified_usuario_id(user)
    if not uid:
        raise HTTPException(status_code=403, detail="No se pudo validar la identidad de la sesión")
    rows = list_api_units(api_id)
    has_linked = len(rows) > 0
    if RBACSQLService._has_superadmin_role(uid):
        authorized = rows
    else:
        allowed = {str(x["UnidadNegocioID"]).lower() for x in RBACSQLService.get_unidades(uid) or []
                   if x.get("UnidadNegocioID")}
        authorized = [x for x in rows if str(x["id"]).lower() in allowed]
    if authorized:
        empty_reason = "OK"
    elif not has_linked:
        empty_reason = "NO_LINKED_ACTIVE_UNITS_IN_CATALOG"
    else:
        empty_reason = "NO_AUTHORIZED_UNITS_FOR_SESSION"
    return authorized, {
        "has_linked_active_units": has_linked,
        "authorized_count": len(authorized),
        "empty_reason": empty_reason,
    }


def _authorized_api_units(user, api_id):
    authorized, _meta = _authorized_api_units_with_meta(user, api_id)
    return authorized


@router.get("/{api_id}/business-units")
async def api_business_units(
    api_id: str,
    empresa_id: Optional[int] = None,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_VER")),
):
    user = get_current_user(credentials)
    if empresa_id is not None:
        _enforce_empresa_scope(user, int(empresa_id))
    raw = await _enforce_api_connection_scope(user, api_id, allow_unassigned_empresa=True)
    canonical_id = str(raw.get("id") or api_id)
    authorized, meta = _authorized_api_units_with_meta(user, canonical_id, empresa_id=empresa_id)
    eligible_branches = _authorized_api_eligible_branches(user, canonical_id, empresa_id=empresa_id)
    meta = {
        **meta,
        "has_eligible_branches": len(eligible_branches) > 0,
        "eligible_branches_count": len(eligible_branches),
    }
    if not authorized and eligible_branches and meta.get("empty_reason") == "NO_LINKED_ACTIVE_UNITS_IN_CATALOG":
        meta["empty_reason"] = "ELIGIBLE_BRANCHES_AVAILABLE"
    return {
        "success": True,
        "data": authorized,
        "eligible_branches": eligible_branches,
        "meta": meta,
    }


@router.get("/{api_id}/assignments")
async def list_api_assignments(
    api_id: str,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_VER")),
):
    user = get_current_user(credentials)
    connection_raw = await _enforce_api_connection_scope(
        user, api_id, allow_unassigned_empresa=True
    )
    canonical_id = str(connection_raw.get("id") or api_id).strip()
    return {
        "success": True,
        "data": list_api_operational_assignments(canonical_id),
        "source": "SISTEMA_EMPRESASSERVIDORES",
    }


@router.post("/{api_id}/assignments")
async def create_or_reactivate_api_assignment(
    api_id: str,
    data: ApiOperationalAssignmentRequest,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_EDITAR")),
):
    user = get_current_user(credentials)
    _enforce_empresa_scope(user, data.empresa_id)
    connection_raw = await _enforce_api_connection_scope(
        user, api_id, allow_unassigned_empresa=True
    )
    canonical_id = str(connection_raw.get("id") or api_id).strip()
    fields = data.model_dump(exclude={"unidad_negocio_id", "sucursal_id", "sucursal_origen_id"})
    selected = getattr(data, "unidad_negocio_id", None)
    selected_branch = getattr(data, "sucursal_id", None)
    if selected is not None and selected_branch is not None:
        raise HTTPException(status_code=409, detail="Selecciona una unidad operativa o una sucursal, no ambas.")
    if selected is not None:
        if not any(str(row["id"]).lower() == selected.lower()
                   for row in _authorized_api_units(user, canonical_id)):
            raise HTTPException(status_code=403, detail="La unidad no está disponible para esta conexión y sesión")
        fields["unidad_negocio_id"] = selected
    if selected_branch is not None:
        eligible = _authorized_api_eligible_branches(user, canonical_id, empresa_id=int(data.empresa_id))
        if not any(int(row["sucursal_id"]) == int(selected_branch) for row in eligible):
            raise HTTPException(status_code=403, detail="La sucursal no está activa o autorizada para esta empresa y sesión")
        fields["sucursal_id"] = int(selected_branch)
        if getattr(data, "sucursal_origen_id", None) is not None:
            fields["sucursal_origen_id"] = data.sucursal_origen_id
        fields["actor_email"] = user.get("email")
    try:
        assignment = upsert_api_operational_assignment(canonical_id, **fields)
    except ValueError as exc:
        err = str(exc)
        if err == "UNIT_INACTIVE_CONFLICT":
            raise HTTPException(
                status_code=409,
                detail="La unidad de negocio asociada a esta sucursal está inactiva; reactívala en el catálogo antes de vincularla.",
            ) from exc
        if err == "UNIT_MAPPING_CONFLICT":
            raise HTTPException(status_code=409, detail="Verifica la unidad y el mapeo de sucursal de esta empresa") from exc
        raise
    return {"success": True, "data": assignment}


@router.delete("/{api_id}/assignments/{empresa_id}/{rol_conexion}")
async def remove_api_assignment(
    api_id: str,
    empresa_id: int,
    rol_conexion: str,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_EDITAR")),
):
    user = get_current_user(credentials)
    _enforce_empresa_scope(user, empresa_id)
    connection_raw = await _enforce_api_connection_scope(
        user, api_id, allow_unassigned_empresa=True
    )
    canonical_id = str(connection_raw.get("id") or api_id).strip()
    try:
        changed = deactivate_api_operational_assignment(
            canonical_id,
            empresa_id=empresa_id,
            rol_conexion=rol_conexion,
        )
    except ValueError as exc:
        if str(exc) == "API_LOCAL_NOT_FOUND":
            raise HTTPException(status_code=404, detail="Conexión API no encontrada")
        raise HTTPException(status_code=400, detail="Asignación operativa inválida")
    return {"success": True, "changed": changed}


# ============================================================================
# POLITICA DE REPLICA API_LOCAL
# ============================================================================

@router.get("/{api_id}/replication-policy")
async def get_replication_policy(
    api_id: str,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_VER")),
):
    user = get_current_user(credentials)
    connection_raw = await _enforce_api_connection_scope(
        user, api_id, allow_unassigned_empresa=True
    )
    canonical_id = str(connection_raw.get("id") or api_id).strip()
    try:
        return {
            "success": True,
            "data": get_api_replication_policy(canonical_id),
            "source": "API_CONNECTION_CONFIG",
        }
    except ValueError:
        raise HTTPException(status_code=404, detail="Conexión API no encontrada")


@router.put("/{api_id}/replication-policy")
async def put_replication_policy(
    api_id: str,
    data: ApiReplicationPolicyRequest,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_EDITAR")),
):
    user = get_current_user(credentials)
    connection_raw = await _enforce_api_connection_scope(
        user, api_id, allow_unassigned_empresa=True
    )
    canonical_id = str(connection_raw.get("id") or api_id).strip()
    try:
        policy = await update_api_replication_policy(
            canonical_id,
            data.model_dump(),
            updated_by=user.get("email", "system"),
        )
        return {"success": True, "data": policy}
    except ValueError as exc:
        code = str(exc)
        if code == "API_LOCAL_NOT_FOUND":
            raise HTTPException(status_code=404, detail="Conexión API no encontrada")
        raise HTTPException(status_code=400, detail="Política de réplica inválida")


# ============================================================================
# ENDPOINTS - ESCRITURA (PRIMERO EDARSAHUB SQL, LUEGO CACHÉ)
# ============================================================================

def _raise_api_value_error(exc: ValueError) -> None:
    """Traduce ValueError de dominio a HTTP 404/409/400 con mensaje específico seguro."""
    raw = str(exc or "").strip()
    if raw.startswith("NOT_FOUND:") or "no encontrada" in raw.lower():
        clean = raw.split(":", 1)[1].strip() if ":" in raw else raw
        raise HTTPException(status_code=404, detail=clean or "Conexión API no encontrada")
    if raw.startswith("DUPLICATE_") or "ya existe una conexión" in raw.lower():
        clean = raw.split(":", 1)[1].strip() if raw.startswith("DUPLICATE_") and ":" in raw else raw
        raise HTTPException(status_code=409, detail=clean or "Ya existe una conexión API con esos datos")
    if raw.startswith("VALIDATION_ERROR:"):
        clean = raw.split(":", 1)[1].strip()
        raise HTTPException(status_code=400, detail=clean or "Datos de conexión API inválidos")
    raise HTTPException(status_code=400, detail=raw[:220] if raw else "Datos de conexión API inválidos")


@router.post("")
async def create_api(
    data: ApiConnectionCreate,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_CREAR")),
):
    """
    Crea una nueva conexión API sin exigir homologación previa.
    DESTINO: EDARSAHUB SQL (autoritativo).
    """
    user = get_current_user(credentials)
    try:
        api = await create_api_connection(
            data.model_dump(),
            created_by=user.get('email', 'system')
        )
        return {
            "success": True,
            "data": api,
            "message": "Conexión API creada en EDARSAHUB SQL",
            "source": "EDARSAHUB_SQL",
            "homologation_status": "NOT_ASSESSED",
        }
    except ValueError as e:
        _raise_api_value_error(e)
    except RuntimeError as e:
        # Cifrado fail-closed o error de base de datos sin exponer secretos
        msg = str(e or "")
        if msg.startswith("SECRET_ENCRYPTION_FAILED:"):
            raise HTTPException(
                status_code=503,
                detail="No se pudo cifrar la credencial de forma segura; almacenamiento rechazado.",
            )
        if msg.startswith("DUPLICATE_CHECK_FAILED:"):
            raise HTTPException(
                status_code=503,
                detail="No se pudo verificar duplicados en EDARSAHUB SQL.",
            )
        raise HTTPException(status_code=503, detail="Error guardando en EDARSAHUB SQL")
    except Exception as e:
        logging.error(f"[API_CONNECTIONS] Error creando: {e}")
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.put("/{api_id}")
async def update_api(
    api_id: str,
    data: ApiConnectionUpdate,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_EDITAR")),
):
    """
    Actualiza una conexión API existente tras validar permiso SERVIDORES_EDITAR y alcance.
    DESTINO: EDARSAHUB SQL (autoritativo).
    """
    user = get_current_user(credentials)
    connection_raw = await _enforce_api_connection_scope(
        user, api_id, allow_unassigned_empresa=True
    )
    canonical_id = str(connection_raw.get("id") or api_id).strip()

    try:
        # Filtrar solo campos proporcionados
        update_data = {k: v for k, v in data.model_dump().items() if v is not None}
        if not update_data:
            raise HTTPException(status_code=400, detail="No se proporcionaron campos para actualizar")

        api = await update_api_connection(
            canonical_id,
            update_data,
            updated_by=user.get('email', 'system')
        )
        return {
            "success": True,
            "data": api,
            "message": "Conexión API actualizada en EDARSAHUB SQL",
            "source": "EDARSAHUB_SQL"
        }
    except HTTPException:
        raise
    except ValueError as e:
        _raise_api_value_error(e)
    except RuntimeError as e:
        msg = str(e or "")
        if msg.startswith("SECRET_ENCRYPTION_FAILED:"):
            raise HTTPException(
                status_code=503,
                detail="No se pudo cifrar la credencial de forma segura; almacenamiento rechazado.",
            )
        if msg.startswith("DUPLICATE_CHECK_FAILED:"):
            raise HTTPException(
                status_code=503,
                detail="No se pudo verificar duplicados en EDARSAHUB SQL.",
            )
        raise HTTPException(status_code=503, detail="Error actualizando en EDARSAHUB SQL")
    except Exception as e:
        logging.error(f"[API_CONNECTIONS] Error actualizando: {e}")
        raise HTTPException(status_code=500, detail="Error interno del servidor")


@router.delete("/{api_id}")
async def delete_api(
    api_id: str,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_ELIMINAR")),
):
    """
    Elimina (soft delete) una conexión API tras validar SERVIDORES_ELIMINAR y alcance.
    DESTINO: EDARSAHUB SQL (autoritativo).
    """
    user = get_current_user(credentials)
    connection_raw = await _enforce_api_connection_scope(
        user, api_id, allow_unassigned_empresa=True
    )
    canonical_id = str(connection_raw.get("id") or api_id).strip()

    try:
        await delete_api_connection(canonical_id, deleted_by=user.get('email', 'system'))
        return {
            "success": True,
            "message": "Conexión API eliminada de EDARSAHUB SQL",
            "source": "EDARSAHUB_SQL"
        }
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=404, detail="Conexión API no encontrada")
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=f"Error eliminando en EDARSAHUB SQL")
    except Exception as e:
        logging.error(f"[API_CONNECTIONS] Error eliminando: {e}")
        raise HTTPException(status_code=500, detail="Error interno del servidor")


# ============================================================================
# ENDPOINTS - UTILIDADES
# ============================================================================

@router.post("/test")
async def test_connection(
    data: TestConnectionRequest,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_EJECUTAR")),
):
    """Prueba una URL ad-hoc solo con permiso explícito SERVIDORES_EJECUTAR y política anti-SSRF."""
    get_current_user(credentials)
    result = await test_api_connection_health(url=data.url, api_key=data.api_key)
    if result.get("blocked_by_security_policy") or result.get("error_code") == "API_LOCAL_DESTINATION_FORBIDDEN":
        raise HTTPException(status_code=403, detail="Destino API no permitido")
    return result


@router.post("/{api_id}/test")
async def test_connection_by_id(
    api_id: str,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_EJECUTAR")),
):
    """
    Prueba de conectividad de una API existente por ID.
    Valida permiso SERVIDORES_EJECUTAR y alcance EmpresaID antes de leer secretos.
    """
    user = get_current_user(credentials)
    from core.rbac_sql.service import RBACSQLService
    from .universal_test_routes import (
        get_api_connection_raw_for_auth,
        get_api_connection_access_result,
    )
    try:
        connection_raw = get_api_connection_raw_for_auth(api_id)
    except RuntimeError:
        raise HTTPException(status_code=503, detail="Error accediendo a EDARSAHUB SQL")
    if connection_raw is None:
        raise HTTPException(status_code=404, detail="Conexión API no encontrada")

    # SUPERADMIN puede ejecutar diagnóstico técnico previo a asignación operativa/homologación;
    # cualquier otro rol exige validación estricta de alcance EmpresaID fail-closed.
    usuario_id = _resolve_verified_usuario_id(user)
    is_superadmin = False
    if usuario_id:
        try:
            is_superadmin = bool(RBACSQLService._has_superadmin_role(usuario_id))
        except Exception:
            is_superadmin = False

    if not is_superadmin:
        access = await get_api_connection_access_result(user, connection_raw)
        if not access.get("allowed"):
            raise HTTPException(
                status_code=access.get("status_code", 403),
                detail=access.get("detail", "Acceso denegado"),
            )
    canonical_id = str(connection_raw.get("id") or api_id).strip()
    result = await test_api_connection_health(api_id=canonical_id)
    return result


@router.post("/sync-cache")
async def sync_to_mongo(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_VER")),
):
    """
    Mantiene compatibilidad del endpoint de conexiones API.

    EDARSAHUB SQL es la única fuente canónica.
    No existe sincronización secundaria MongoDB.
    """
    get_current_user(credentials)
    try:
        result = await sync_all_to_mongo_cache()
        return {
            "success": True,
            "message": "Conexiones API verificadas en EDARSAHUB SQL",
            **result
        }
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail="Error interno del servidor")
    except Exception as e:
        logging.error(f"[API_CONNECTIONS] Error sincronizando: {e}")
        raise HTTPException(status_code=500, detail="Error interno del servidor")


# ============================================================================
# ENDPOINTS - TEST QUERY (CONSULTAS SQL CONTROLADAS)
# ============================================================================

@router.post("/{api_id}/test-query")
async def test_query_by_connection(
    api_id: str,
    data: TestQueryRequest,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_EJECUTAR")),
):
    """
    Prueba una consulta SQL contra una conexión API existente.

    SEGURIDAD:
    - Valida SQL (solo SELECT permitido)
    - Usa credenciales cifradas de la conexión
    - No requiere API key en request
    - Registra auditoría

    RESTRICCIONES:
    - Solo usuarios autenticados
    - Solo consultas SELECT
    - Bloquea: DELETE, UPDATE, INSERT, DROP, ALTER, TRUNCATE, EXEC, xp_, sp_
    """
    user = get_current_user(credentials)

    # Validar SQL identity, RBAC y EmpresaID ANTES de descifrar credenciales o consultar.
    from .universal_test_routes import (
        get_api_connection_raw_for_auth,
        get_api_connection_access_result,
    )
    try:
        connection_raw = get_api_connection_raw_for_auth(api_id)
    except RuntimeError:
        raise HTTPException(status_code=503, detail="Error accediendo a EDARSAHUB SQL")
    if connection_raw is None:
        raise HTTPException(status_code=404, detail="Conexión API no encontrada")
    access = await get_api_connection_access_result(user, connection_raw)
    if not access.get("allowed"):
        raise HTTPException(
            status_code=access.get("status_code", 403),
            detail=access.get("detail", "Acceso denegado"),
        )
    if not connection_raw.get("activo"):
        raise HTTPException(status_code=409, detail="Conexión API inactiva")

    canonical_id = str(connection_raw.get("id") or api_id).strip()

    selected_unit = getattr(data, "unidad_negocio_id", None)
    if selected_unit is not None:
        if not any(str(row["id"]).lower() == selected_unit.lower()
                   for row in _authorized_api_units(user, canonical_id)):
            raise HTTPException(status_code=403, detail="La unidad no está disponible para esta conexión y sesión")

    # Importar función de ejecución
    from .repository import execute_test_query

    try:
        result = await execute_test_query(
            api_id=canonical_id,
            sql_query=data.sql_query,
            timeout=data.timeout,
            executed_by=user.get('email', 'anonymous')
        )

        # Agregar metadata
        result['connection_id'] = canonical_id
        result['tipo_uso'] = data.tipo_uso
        result['nombre_consulta'] = data.nombre_consulta

        return result

    except RuntimeError:
        raise HTTPException(status_code=503, detail="Error accediendo a EDARSAHUB SQL")
    except Exception as e:
        logging.error("[API_CONNECTIONS][TEST-QUERY] Error inesperado (%s)", type(e).__name__)
        raise HTTPException(status_code=500, detail="Error ejecutando consulta")


@router.post("/test-query-draft")
async def test_query_draft(
    data: TestQueryDraftRequest,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    _rbac: dict = Depends(require_explicit_permission("SERVIDORES_EJECUTAR")),
):
    """Read-only draft test using the bounded public HTTPS transport.

    No private/intranet destination is admitted by the canonical transport.
    Enterprise private egress requires a separately authorized SQL policy.
    """
    import json
    import time
    from urllib.parse import urlsplit
    from modules.consultas_sql.validator import get_validator
    from modules.integrations_runtime.rest_transport import (
        get_rest_bytes, RestHTTPError, RestTransportError,
    )

    get_current_user(credentials)
    validation = get_validator().validate_sql_text(data.sql_query, strict_mode=True)
    if not validation.is_valid:
        return {
            "success": False, "error": "SQL no válido",
            "validation_errors": [item["message"] for item in validation.errors],
            "sql_blocked": True,
        }

    try:
        parsed = urlsplit(data.url)
        if (parsed.scheme != "https" or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or parsed.port not in (None, 443)):
            raise ValueError("Invalid HTTPS URL")
        origin, path = "https://" + parsed.netloc, parsed.path or "/"
    except (TypeError, ValueError):
        raise HTTPException(status_code=403, detail="Destino API no permitido")

    started = time.monotonic()
    try:
        body = get_rest_bytes(
            origin, path, allowed_hosts={parsed.hostname.lower()},
            timeout=data.timeout, max_response_bytes=65536,
            api_key=data.api_key, query={"sql": data.sql_query},
        )
    except ValueError:
        raise HTTPException(status_code=403, detail="Destino API no permitido")
    except RestHTTPError as exc:
        return {
            "success": False, "status_code": exc.status_code,
            "response_time_ms": round((time.monotonic() - started) * 1000, 2),
            "error": f"HTTP {exc.status_code}",
        }
    except RestTransportError:
        return {"success": False, "error": "Conexión rechazada por política de seguridad"}

    elapsed_ms = round((time.monotonic() - started) * 1000, 2)
    try:
        result = json.loads(body)
    except (UnicodeDecodeError, ValueError):
        return {
            "success": True, "status_code": 200, "response_time_ms": elapsed_ms,
            "message": "Respuesta no es JSON válido",
        }
    if isinstance(result, list):
        rows = result[:20]
    elif isinstance(result, dict):
        value = result.get("data", result.get("results", []))
        rows = value[:20] if isinstance(value, list) else []
    else:
        rows = []
    return {
        "success": True, "status_code": 200, "response_time_ms": elapsed_ms,
        "rows_count": len(rows),
        "columns": list(rows[0].keys()) if rows and isinstance(rows[0], dict) else [],
        "preview_data": rows,
        "message": f"Consulta ejecutada ({len(rows)} filas)",
    }
