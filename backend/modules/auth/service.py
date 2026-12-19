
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
# ACTIVACIÓN SEGURA Y READINESS CANÓNICO SQL (SEC_RBAC G1)
# ============================================================================

_SUPERADMIN_ROLE_CODES = frozenset({"SUPERADMIN", "SUPERADMINISTRADOR"})
_WAREHOUSE_REQUIRED_MODULE_PREFIXES = (
    "INVENTARIO",
    "COMPRAS",
    "OPERACIONES",
    "ALMACEN",
)


def _cursor_row_to_dict(cursor, row) -> Dict[str, Any]:
    """Normaliza una fila pymssql (tuple o dict) a dict de forma segura."""
    if row is None:
        return {}
    if isinstance(row, dict):
        return dict(row)
    desc = getattr(cursor, "description", None) or []
    if desc and len(desc) == len(row):
        return {str(col[0]): row[idx] for idx, col in enumerate(desc)}
    return {f"col_{idx}": val for idx, val in enumerate(row)}


def _cursor_rows_to_dicts(cursor, rows) -> List[Dict[str, Any]]:
    return [_cursor_row_to_dict(cursor, r) for r in (rows or []) if r is not None]


def _extract_row_val(row: Any, keys: tuple, index: int = 0, default: Any = None) -> Any:
    if row is None:
        return default
    if isinstance(row, dict):
        for k in keys:
            if k in row and row[k] is not None:
                return row[k]
        lower_map = {str(k).lower(): v for k, v in row.items()}
        for k in keys:
            lv = lower_map.get(str(k).lower())
            if lv is not None:
                return lv
        return default
    if isinstance(row, (list, tuple)) and len(row) > index:
        return row[index] if row[index] is not None else default
    return default


def _resolve_actor_sql_identity_on_cursor(cursor, current_user: Dict[str, Any]) -> Dict[str, Any]:
    """Resuelve UsuarioID SQL activo del actor y verifica si posee rol SUPERADMIN activo en SQL."""
    actor_uid = None
    for key in ("_sql_usuario_id", "usuario_id", "UsuarioID"):
        raw = current_user.get(key)
        if raw is not None and not isinstance(raw, bool):
            try:
                parsed = int(str(raw).strip())
                if parsed > 0:
                    actor_uid = parsed
                    break
            except (TypeError, ValueError):
                pass

    actor_email = str(current_user.get("email") or "").strip()
    if actor_uid is not None:
        cursor.execute("""
            SELECT TOP 1 UsuarioID, Email
            FROM dbo.Usuario_Catalogo
            WHERE UsuarioID = %s AND ISNULL(Activo, 1) = 1
        """, (actor_uid,))
    elif actor_email:
        cursor.execute("""
            SELECT TOP 1 UsuarioID, Email
            FROM dbo.Usuario_Catalogo
            WHERE LOWER(Email) = LOWER(%s) AND ISNULL(Activo, 1) = 1
        """, (actor_email,))
    else:
        return {"usuario_id": None, "email": None, "is_superadmin": False}

    actor_row = cursor.fetchone()
    if not actor_row:
        return {"usuario_id": None, "email": actor_email or None, "is_superadmin": False}

    resolved_uid = int(_extract_row_val(actor_row, ("UsuarioID",), 0))
    resolved_email = str(_extract_row_val(actor_row, ("Email",), 1, actor_email) or "")

    cursor.execute("""
        SELECT TOP 1 1 AS EsSuperAdmin
        FROM (
            SELECT ra.RolID
            FROM dbo.Usuario_RolesAsignacion ra
            WHERE ra.UsuarioID = %s AND ISNULL(ra.Activo, 1) = 1
            UNION
            SELECT rc.RolID
            FROM dbo.Usuario_RolesContexto rc
            WHERE rc.UsuarioID = %s AND ISNULL(rc.Activo, 1) = 1
        ) ur
        INNER JOIN dbo.Usuario_Roles r
            ON r.RolID = ur.RolID AND ISNULL(r.Activo, 1) = 1
        WHERE UPPER(LTRIM(RTRIM(r.CodigoRol))) IN ('SUPERADMIN', 'SUPERADMINISTRADOR')
    """, (resolved_uid, resolved_uid))
    is_sa = bool(cursor.fetchone())
    return {
        "usuario_id": resolved_uid,
        "email": resolved_email,
        "is_superadmin": is_sa,
    }


def evaluate_user_activation_readiness(
    cursor,
    usuario_id: int,
    *,
    target_row: Any = None,
) -> Dict[str, Any]:
    """
    Validador canónico único de readiness para activar o reactivar un usuario en SQL.

    Verifica de forma fail-closed sobre el cursor transaccional activo:
    1. Identidad SQL válida y no bloqueada (Usuario_Catalogo).
    2. Rol canónico activo (Usuario_RolesAsignacion / Usuario_RolesContexto + Usuario_Roles activo).
    3. Permisos efectivos activos del rol (Usuario_PermisosRolModulo + Usuario_Modulos + Usuario_Acciones).
    4. Para roles no SUPERADMIN:
       - Alcance de empresa canónico activo (Usuario_EmpresasAsignacion, Usuario_RolesContexto o derivado de servidor/sucursal).
       - Servidores activos asignados (Usuario_ServidoresAsignacion + Servidores_Conexiones activo).
       - Sucursales requeridas en servidores compartidos o cuando exista RestriccionSucursal=1.
       - Almacenes físicos requeridos cuando el usuario tenga permisos de inventario/compras/operaciones
         y existan almacenes activos en Inventario_Almacenes para su alcance.
    """
    uid = int(usuario_id)
    if target_row is None:
        cursor.execute("""
            SELECT TOP 1
                UsuarioID,
                CAST(PublicUUID AS NVARCHAR(36)) AS PublicUUID,
                Email,
                ISNULL(Activo, 0) AS Activo,
                ISNULL(Bloqueado, 0) AS Bloqueado
            FROM dbo.Usuario_Catalogo
            WHERE UsuarioID = %s
        """, (uid,))
        target_row = cursor.fetchone()

    missing_requirements: List[Dict[str, Any]] = []
    if not target_row:
        missing_requirements.append({
            "code": "MISSING_SQL_IDENTITY",
            "category": "identity",
            "label": "Identidad SQL inexistente",
            "message": "El usuario no existe en dbo.Usuario_Catalogo.",
            "action": "verify_identity",
        })
        return {
            "ready": False,
            "usuario_id": uid,
            "public_uuid": None,
            "missing_requirements": missing_requirements,
            "summary": {
                "is_superadmin": False,
                "bloqueado": False,
                "active_roles_count": 0,
                "active_role_codes": [],
                "effective_permissions_count": 0,
                "empresas_count": 0,
                "servers_count": 0,
                "branches_count": 0,
                "warehouses_count": 0,
                "warehouses_required": False,
            },
        }

    email = str(_extract_row_val(target_row, ("Email", "email"), 2, "") or "").strip()
    public_uuid = _extract_row_val(target_row, ("PublicUUID", "public_uuid"), 1, None)
    public_uuid_str = str(public_uuid).strip() if public_uuid else None
    bloqueado = bool(_extract_row_val(target_row, ("Bloqueado", "bloqueado"), 4, False))

    if not email:
        missing_requirements.append({
            "code": "MISSING_SQL_IDENTITY",
            "category": "identity",
            "label": "Email canónico faltante",
            "message": "El usuario carece de email válido en dbo.Usuario_Catalogo.",
            "action": "verify_identity",
        })

    if bloqueado:
        missing_requirements.append({
            "code": "USER_BLOCKED",
            "category": "identity",
            "label": "Cuenta bloqueada",
            "message": "La cuenta está bloqueada (Bloqueado=1) y no puede activarse hasta desbloquearse.",
            "action": "unblock_user",
        })

    # 2. Roles canónicos activos (Usuario_RolesAsignacion UNION Usuario_RolesContexto)
    cursor.execute("""
        SELECT DISTINCT
            r.RolID,
            UPPER(LTRIM(RTRIM(r.CodigoRol))) AS CodigoRol,
            r.NombreRol
        FROM (
            SELECT ra.RolID
            FROM dbo.Usuario_RolesAsignacion ra
            WHERE ra.UsuarioID = %s AND ISNULL(ra.Activo, 1) = 1
            UNION
            SELECT rc.RolID
            FROM dbo.Usuario_RolesContexto rc
            WHERE rc.UsuarioID = %s AND ISNULL(rc.Activo, 1) = 1
        ) ur
        INNER JOIN dbo.Usuario_Roles r
            ON r.RolID = ur.RolID AND ISNULL(r.Activo, 1) = 1
    """, (uid, uid))
    role_rows = cursor.fetchall() or []
    active_role_ids: List[int] = []
    active_role_codes: set[str] = set()
    for r in role_rows:
        rid = _extract_row_val(r, ("RolID",), 0)
        rcode = str(_extract_row_val(r, ("CodigoRol",), 1, "") or "").strip().upper()
        if rid is not None:
            active_role_ids.append(int(rid))
        if rcode:
            active_role_codes.add(rcode)

    is_superadmin = bool(active_role_codes & _SUPERADMIN_ROLE_CODES)

    if not active_role_ids:
        missing_requirements.append({
            "code": "MISSING_ACTIVE_ROLE",
            "category": "role",
            "label": "Rol canónico activo requerido",
            "message": "El usuario debe tener al menos un rol activo en Usuario_RolesAsignacion o Usuario_RolesContexto.",
            "action": "assign_role",
        })

    # 3. Permisos efectivos activos del rol (respeta denies explícitos Permitido=0)
    effective_permissions_count = 0
    requires_branch_restriction = False
    requires_warehouse_module = False

    if active_role_ids:
        if is_superadmin:
            cursor.execute("""
                SELECT DISTINCT
                    UPPER(LTRIM(RTRIM(m.CodigoModulo))) AS CodigoModulo,
                    UPPER(LTRIM(RTRIM(a.CodigoAccion))) AS CodigoAccion,
                    0 AS RestriccionSucursal
                FROM dbo.Usuario_PermisosRolModulo prm
                INNER JOIN dbo.Usuario_Modulos m
                    ON m.ModuloID = prm.ModuloID AND ISNULL(m.Activo, 1) = 1
                INNER JOIN dbo.Usuario_Acciones a
                    ON a.AccionID = prm.AccionID AND ISNULL(a.Activo, 1) = 1
                WHERE ISNULL(prm.Activo, 1) = 1
                  AND prm.Permitido = 1
                  AND NOT EXISTS (
                      SELECT 1
                      FROM dbo.Usuario_PermisosRolModulo d
                      INNER JOIN dbo.Usuario_Roles dr
                          ON dr.RolID = d.RolID AND ISNULL(dr.Activo, 1) = 1
                      WHERE d.ModuloID = prm.ModuloID
                        AND d.AccionID = prm.AccionID
                        AND ISNULL(d.Activo, 1) = 1
                        AND d.Permitido = 0
                        AND UPPER(LTRIM(RTRIM(dr.CodigoRol))) IN ('SUPERADMIN', 'SUPERADMINISTRADOR')
                  )
            """)
        else:
            cursor.execute("""
                SELECT DISTINCT
                    UPPER(LTRIM(RTRIM(m.CodigoModulo))) AS CodigoModulo,
                    UPPER(LTRIM(RTRIM(a.CodigoAccion))) AS CodigoAccion,
                    CAST(ISNULL(prm.RestriccionSucursal, 0) AS INT) AS RestriccionSucursal
                FROM (
                    SELECT ra.RolID
                    FROM dbo.Usuario_RolesAsignacion ra
                    WHERE ra.UsuarioID = %s AND ISNULL(ra.Activo, 1) = 1
                    UNION
                    SELECT rc.RolID
                    FROM dbo.Usuario_RolesContexto rc
                    WHERE rc.UsuarioID = %s AND ISNULL(rc.Activo, 1) = 1
                ) ur
                INNER JOIN dbo.Usuario_Roles r
                    ON r.RolID = ur.RolID AND ISNULL(r.Activo, 1) = 1
                INNER JOIN dbo.Usuario_PermisosRolModulo prm
                    ON prm.RolID = r.RolID AND ISNULL(prm.Activo, 1) = 1 AND prm.Permitido = 1
                INNER JOIN dbo.Usuario_Modulos m
                    ON m.ModuloID = prm.ModuloID AND ISNULL(m.Activo, 1) = 1
                INNER JOIN dbo.Usuario_Acciones a
                    ON a.AccionID = prm.AccionID AND ISNULL(a.Activo, 1) = 1
            """, (uid, uid))

        perm_rows = cursor.fetchall() or []
        effective_permissions_count = len(perm_rows)
        for pr in perm_rows:
            mod_code = str(_extract_row_val(pr, ("CodigoModulo",), 0, "") or "").strip().upper()
            rest_suc = bool(_extract_row_val(pr, ("RestriccionSucursal",), 2, 0))
            if rest_suc:
                requires_branch_restriction = True
            if any(mod_code.startswith(pref) for pref in _WAREHOUSE_REQUIRED_MODULE_PREFIXES):
                requires_warehouse_module = True

    if active_role_ids and effective_permissions_count == 0:
        missing_requirements.append({
            "code": "MISSING_ROLE_PERMISSIONS",
            "category": "permissions",
            "label": "Permisos activos del rol requeridos",
            "message": "El rol asignado no tiene permisos efectivos activos en Usuario_PermisosRolModulo.",
            "action": "configure_role_permissions",
        })

    # 4 y 5. Alcance corporativo y operativo (obligatorio para no SUPERADMIN)
    active_empresas: set[int] = set()
    active_servers: List[str] = []
    active_branches_by_server: Dict[str, set[str]] = {}
    active_warehouses_by_server: Dict[str, set[str]] = {}
    warehouses_required = False

    if not is_superadmin:
        # Empresas explícitas (Usuario_EmpresasAsignacion + Usuario_RolesContexto)
        cursor.execute("""
            SELECT DISTINCT e.EmpresaID
            FROM (
                SELECT ue.EmpresaID
                FROM dbo.Usuario_EmpresasAsignacion ue
                WHERE ue.UsuarioID = %s AND ISNULL(ue.Activo, 1) = 1 AND ue.EmpresaID IS NOT NULL
                UNION
                SELECT rc.EmpresaID
                FROM dbo.Usuario_RolesContexto rc
                WHERE rc.UsuarioID = %s AND ISNULL(rc.Activo, 1) = 1 AND rc.EmpresaID IS NOT NULL
            ) emp
            INNER JOIN dbo.Sistema_Empresas e
                ON e.EmpresaID = emp.EmpresaID AND ISNULL(e.Activo, 1) = 1
        """, (uid, uid))
        for r in (cursor.fetchall() or []):
            eid = _extract_row_val(r, ("EmpresaID",), 0)
            if eid is not None:
                active_empresas.add(int(eid))

        # Servidores activos asignados
        cursor.execute("""
            SELECT DISTINCT LOWER(CAST(s.id AS VARCHAR(36))) AS ServidorID, s.EmpresaID
            FROM dbo.Usuario_ServidoresAsignacion us
            INNER JOIN dbo.Servidores_Conexiones s
                ON LOWER(CAST(s.id AS VARCHAR(36))) = LOWER(CAST(us.ServidorID AS VARCHAR(36)))
               AND ISNULL(s.activo, 1) = 1
            WHERE us.UsuarioID = %s AND ISNULL(us.Activo, 1) = 1
        """, (uid,))
        server_direct_company: Dict[str, int] = {}
        seen_servers: set[str] = set()
        for r in (cursor.fetchall() or []):
            sid = str(_extract_row_val(r, ("ServidorID", "id"), 0, "") or "").strip().lower()
            seid = _extract_row_val(r, ("EmpresaID",), 1)
            if sid and sid not in seen_servers:
                seen_servers.add(sid)
                active_servers.append(sid)
            if sid and seid is not None:
                server_direct_company[sid] = int(seid)

        # Sucursales activas asignadas (solo sobre servidores activos asignados)
        cursor.execute("""
            SELECT DISTINCT
                LOWER(CAST(ServidorID AS VARCHAR(36))) AS ServidorID,
                LTRIM(RTRIM(SucursalCodigo)) AS SucursalCodigo
            FROM dbo.Usuario_SucursalesAsignacion
            WHERE UsuarioID = %s
              AND ISNULL(Activo, 1) = 1
              AND NULLIF(LTRIM(RTRIM(SucursalCodigo)), '') IS NOT NULL
        """, (uid,))
        for r in (cursor.fetchall() or []):
            sid = str(_extract_row_val(r, ("ServidorID",), 0, "") or "").strip().lower()
            scod = str(_extract_row_val(r, ("SucursalCodigo",), 1, "") or "").strip()
            if sid and scod and sid in seen_servers:
                active_branches_by_server.setdefault(sid, set()).add(scod.lower())

        # Almacenes activos asignados (solo sobre servidores activos asignados)
        cursor.execute("""
            SELECT DISTINCT
                LOWER(CAST(ServidorID AS VARCHAR(36))) AS ServidorID,
                LTRIM(RTRIM(AlmacenCodigo)) AS AlmacenCodigo
            FROM dbo.Usuario_AlmacenesAsignacion
            WHERE UsuarioID = %s
              AND ISNULL(Activo, 1) = 1
              AND NULLIF(LTRIM(RTRIM(AlmacenCodigo)), '') IS NOT NULL
        """, (uid,))
        for r in (cursor.fetchall() or []):
            sid = str(_extract_row_val(r, ("ServidorID",), 0, "") or "").strip().lower()
            acod = str(_extract_row_val(r, ("AlmacenCodigo",), 1, "") or "").strip()
            if sid and acod and sid in seen_servers:
                active_warehouses_by_server.setdefault(sid, set()).add(acod.lower())

        # Evaluar empresas derivadas y sucursales obligatorias en servidores compartidos
        servers_missing_branches: List[str] = []
        for sid in active_servers:
            cursor.execute("""
                SELECT DISTINCT
                    s.EmpresaID,
                    LOWER(LTRIM(RTRIM(COALESCE(NULLIF(m.SucursalOrigenID, ''), s.CodigoSucursal)))) AS CodigoSucursal
                FROM dbo.Sistema_SucursalServidorMapeo m
                INNER JOIN dbo.Sistema_Sucursales s
                    ON s.SucursalID = m.SucursalID AND ISNULL(s.Activo, 1) = 1
                INNER JOIN dbo.Sistema_Empresas e
                    ON e.EmpresaID = s.EmpresaID AND ISNULL(e.Activo, 1) = 1
                WHERE LOWER(CAST(m.ServidorID AS VARCHAR(36))) = %s
                  AND ISNULL(m.Activo, 1) = 1
                UNION
                SELECT DISTINCT
                    ses.EmpresaID,
                    LOWER(LTRIM(RTRIM(ISNULL(ses.CodigoSucursalSistema, '')))) AS CodigoSucursal
                FROM dbo.Sistema_EmpresasServidores ses
                INNER JOIN dbo.Sistema_Empresas e
                    ON e.EmpresaID = ses.EmpresaID AND ISNULL(e.Activo, 1) = 1
                WHERE LOWER(CAST(ses.ServidorID AS VARCHAR(36))) = %s
                  AND ISNULL(ses.Activo, 1) = 1
            """, (sid, sid))
            map_rows = cursor.fetchall() or []
            mapped_companies: set[int] = set()
            mapped_branches: Dict[str, set[int]] = {}
            for mr in map_rows:
                meid = _extract_row_val(mr, ("EmpresaID",), 0)
                mb = str(_extract_row_val(mr, ("CodigoSucursal",), 1, "") or "").strip().lower()
                if meid is not None:
                    mapped_companies.add(int(meid))
                    if mb:
                        mapped_branches.setdefault(mb, set()).add(int(meid))
            if sid in server_direct_company:
                mapped_companies.add(server_direct_company[sid])

            is_shared_server = len(mapped_companies) > 1 or len(mapped_branches) > 1
            user_srv_branches = active_branches_by_server.get(sid, set())

            if is_shared_server:
                matched_branches = [b for b in user_srv_branches if (not mapped_branches or b in mapped_branches)]
                if not matched_branches:
                    servers_missing_branches.append(sid)
                else:
                    for b in matched_branches:
                        active_empresas.update(mapped_branches.get(b, set()))
            else:
                active_empresas.update(mapped_companies)
                if requires_branch_restriction and mapped_branches and not user_srv_branches:
                    servers_missing_branches.append(sid)

        if not active_empresas:
            missing_requirements.append({
                "code": "MISSING_COMPANY_SCOPE",
                "category": "company",
                "label": "Empresa corporativa requerida",
                "message": "El usuario debe tener al menos una empresa activa asignada o derivada de su alcance válido.",
                "action": "assign_company",
            })

        if not active_servers:
            missing_requirements.append({
                "code": "MISSING_SERVER_SCOPE",
                "category": "server",
                "label": "Servidor operativo requerido",
                "message": "El usuario debe tener al menos un servidor activo asignado en Usuario_ServidoresAsignacion.",
                "action": "configure_operational_scope",
            })

        if servers_missing_branches:
            missing_requirements.append({
                "code": "MISSING_BRANCH_SCOPE",
                "category": "branch",
                "label": "Sucursal obligatoria faltante",
                "message": "Falta asignar al menos una sucursal válida para servidores compartidos o permisos con restricción de sucursal.",
                "action": "configure_operational_scope",
                "servers": servers_missing_branches,
            })

        # Almacenes: requeridos solo cuando el rol incluye módulos de inventario/compras/operaciones
        # y existen almacenes físicos activos en el catálogo del alcance del usuario.
        total_warehouses = sum(len(v) for v in active_warehouses_by_server.values())
        if requires_warehouse_module and active_servers:
            available_wh_count = 0
            for sid in active_servers:
                cursor.execute("""
                    SELECT COUNT(DISTINCT a.CodigoAlmacen) AS TotalAlmacenes
                    FROM dbo.Inventario_Almacenes a
                    INNER JOIN dbo.Sistema_SucursalServidorMapeo m
                        ON m.SucursalID = a.SucursalID AND ISNULL(m.Activo, 1) = 1
                    WHERE LOWER(CAST(m.ServidorID AS VARCHAR(36))) = %s
                      AND ISNULL(a.Activo, 1) = 1
                """, (sid,))
                wrow = cursor.fetchone()
                available_wh_count += int(_extract_row_val(wrow, ("TotalAlmacenes",), 0, 0) or 0)
            if available_wh_count > 0:
                warehouses_required = True
                if total_warehouses == 0:
                    missing_requirements.append({
                        "code": "MISSING_WAREHOUSE_SCOPE",
                        "category": "warehouse",
                        "label": "Almacén físico requerido",
                        "message": "El rol incluye permisos de inventarios/compras/operaciones y requiere al menos un almacén activo asignado.",
                        "action": "configure_operational_scope",
                    })

    total_branches = sum(len(v) for v in active_branches_by_server.values())
    total_warehouses = sum(len(v) for v in active_warehouses_by_server.values())

    return {
        "ready": len(missing_requirements) == 0,
        "usuario_id": uid,
        "public_uuid": public_uuid_str,
        "missing_requirements": missing_requirements,
        "summary": {
            "is_superadmin": is_superadmin,
            "bloqueado": bloqueado,
            "active_roles_count": len(active_role_ids),
            "active_role_codes": sorted(active_role_codes),
            "effective_permissions_count": effective_permissions_count,
            "empresas_count": len(active_empresas),
            "servers_count": len(active_servers),
            "branches_count": total_branches,
            "warehouses_count": total_warehouses,
            "warehouses_required": warehouses_required,
        },
    }


def assert_user_activation_ready(
    cursor,
    usuario_id: int,
    *,
    target_row: Any = None,
) -> Dict[str, Any]:
    """Lanza HTTP 409 estructurado (fail-closed) si el usuario no cumple readiness de activación."""
    readiness = evaluate_user_activation_readiness(cursor, usuario_id, target_row=target_row)
    if not readiness["ready"]:
        reasons_text = "; ".join(
            item["message"] for item in readiness["missing_requirements"]
        )
        raise HTTPException(
            status_code=409,
            detail={
                "code": "USER_ACTIVATION_REQUIREMENTS_NOT_MET",
                "message": f"No se puede activar el usuario porque faltan requisitos obligatorios: {reasons_text}",
                "usuario_id": readiness["usuario_id"],
                "public_uuid": readiness["public_uuid"],
                "ready": False,
                "missing_requirements": readiness["missing_requirements"],
                "summary": readiness["summary"],
            },
        )
    return readiness


def _parse_bool_flag(raw: Any, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in {"1", "true", "yes", "si", "sí", "on"}:
            return True
        if val in {"0", "false", "no", "off", ""}:
            return False
    return default


def _g1_dedupe_codes(values: Any, *, field_name: str = "allowed_servers") -> List[str]:
    if values is None:
        return []
    if not isinstance(values, list):
        raise HTTPException(status_code=400, detail=f"{field_name} debe ser una lista")
    result: List[str] = []
    seen: set[str] = set()
    for raw in values:
        if not isinstance(raw, str):
            raise HTTPException(status_code=400, detail=f"{field_name} debe contener cadenas válidas")
        clean = raw.strip()
        if not clean:
            continue
        key = clean.lower()
        if key not in seen:
            seen.add(key)
            result.append(clean)
    return result


def _g1_normalize_server_map(raw_map: Any, field_name: str) -> Dict[str, List[str]]:
    if raw_map is None:
        return {}
    if not isinstance(raw_map, dict):
        raise HTTPException(status_code=400, detail=f"{field_name} debe ser un diccionario")
    normalized: Dict[str, List[str]] = {}
    for srv_id, codes in raw_map.items():
        if not isinstance(srv_id, str) or not srv_id.strip():
            raise HTTPException(status_code=400, detail=f"{field_name} contiene servidor inválido")
        normalized[srv_id.strip()] = _g1_dedupe_codes(codes, field_name=field_name)
    return normalized


# ============================================================================
# AUTENTICACIÓN
# ============================================================================

async def register_user(user_data: UserCreate) -> Dict[str, Any]:
    """
    Registra un nuevo usuario en modo borrador INACTIVO (fail-closed SEC_RBAC G1).

    Invariantes de seguridad:
    - Ninguna cuenta auto-registrada queda activa ni recibe JWT operable sin
      validación y activación administrativa con rol, permisos y alcance SQL canónico.
    - Persiste atómicamente en dbo.Usuario_Catalogo con Activo = 0 y PublicUUID canónico.
    """
    existing = await repo.find_user_by_email(user_data.email)
    if existing:
        raise HTTPException(status_code=400, detail="El usuario ya existe")

    valid_password, password_error = validate_password_strength(user_data.password)
    if not valid_password:
        raise HTTPException(status_code=400, detail=password_error)

    hashed_pw = hash_password(user_data.password)

    user_dict = user_data.model_dump()
    del user_dict['password']
    user = User(**user_dict)

    # SEC-001: el AUTO-REGISTRO nunca puede asignarse un rol elevado ni quedar activo.
    SAFE_ROLE = "Usuario"
    if (user.role or "").strip() != SAFE_ROLE:
        logger.warning(
            f"SEC-001: auto-registro solicitó rol '{user.role}' para {user.email}; forzado a '{SAFE_ROLE}'"
        )
    user.role = SAFE_ROLE
    resolved_public_uuid = str(user.public_uuid or user.id or uuid.uuid4())
    email_clean = str(user.email or "").strip()
    full_name = str(user.name or "").strip()
    nombre = full_name
    apellidos = ""
    if " " in full_name:
        parts = full_name.split(" ", 1)
        nombre, apellidos = parts[0], parts[1]

    conn = None
    try:
        conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10)
        cursor = conn.cursor()

        cursor.execute("""
            SELECT TOP 1 UsuarioID
            FROM dbo.Usuario_Catalogo
            WHERE LOWER(Email) = LOWER(%s)
        """, (email_clean,))
        if cursor.fetchone():
            raise HTTPException(status_code=400, detail="El usuario ya existe")

        cursor.execute("""
            INSERT INTO dbo.Usuario_Catalogo
            (CodigoUsuario, Username, Email, PasswordHashTexto, Nombre, Apellidos, Activo, FechaAlta, PublicUUID)
            VALUES (%s, %s, %s, %s, %s, %s, 0, GETDATE(), %s)
        """, (
            email_clean[:50],
            email_clean,
            email_clean,
            hashed_pw,
            nombre,
            apellidos,
            resolved_public_uuid,
        ))
        cursor.execute("SELECT SCOPE_IDENTITY()")
        id_row = cursor.fetchone()
        created_uid = int(_extract_row_val(id_row, ("UsuarioID", ""), 0))
        conn.commit()
    except HTTPException:
        if conn:
            conn.rollback()
        raise
    except Exception as exc:
        if conn:
            conn.rollback()
        logger.error(f"[SEC_RBAC-G1] Error en auto-registro inactivo para {email_clean}: {exc}")
        raise HTTPException(status_code=500, detail="Error al registrar usuario en SQL")
    finally:
        if conn:
            conn.close()

    user_payload = user.model_dump()
    user_payload["id"] = resolved_public_uuid
    user_payload["usuario_id"] = created_uid
    user_payload["public_uuid"] = resolved_public_uuid
    user_payload["active"] = False
    user_payload["activo"] = False
    return {
        "token": None,
        "active": False,
        "status": "pending_activation",
        "message": "Registro recibido. La cuenta permanecerá inactiva hasta que un administrador configure rol, permisos y alcance corporativo.",
        "user": user_payload,
    }


async def login_user(email: str, password: str) -> Dict[str, Any]:
    """
    Autentica un usuario.
    
    Returns:
        Dict con token y datos del usuario (sin password)
        
    Raises:
        HTTPException 401: Credenciales inválidas o usuario inactivo
    """
    import asyncio
    import logging
    logger = logging.getLogger(__name__)

    from modules.auth import lockout_repository as lockout

    # Protección contra fuerza bruta: offload SQL síncrono fuera del event loop (MB-P0-01)
    locked_until = await asyncio.to_thread(lockout.check_lockout, email)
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
        await asyncio.to_thread(lockout.register_failed_attempt, email)
        raise HTTPException(status_code=401, detail="Credenciales inválidas")

    password_ok = await asyncio.to_thread(verify_password, password, user['password'])
    if not password_ok:
        logger.warning(f"Login failed: invalid password for {email}")
        await asyncio.to_thread(lockout.register_failed_attempt, email)
        raise HTTPException(status_code=401, detail="Credenciales inválidas")

    if not user.get('active', True):
        raise HTTPException(status_code=401, detail="Usuario inactivo")

    # Login exitoso: limpiar contador de intentos fallidos
    await asyncio.to_thread(lockout.clear_attempts, email)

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


async def get_user_by_id(user_id, *, raise_on_error: bool = False) -> Dict[str, Any]:
    """
    FASE A P1-REFRESH-TOKENS: Obtiene un usuario por su ID.
    
    Args:
        user_id: ID del usuario (puede ser string o int)
        raise_on_error: Si es True, propaga fallas transitorias de SQL en vez de devolver None
        
    Returns:
        Dict con datos del usuario (sin password) o None si no existe
    """
    try:
        # El ID puede venir como int (de SQL) o como string (MongoDB ObjectId)
        user = await repo.find_user_by_id(str(user_id), raise_on_error=raise_on_error)
        
        if not user:
            return None
        
        # Retornar sin password
        return {k: v for k, v in user.items() if k != 'password'}
        
    except Exception as e:
        logger.error(f"Error obteniendo usuario por ID {user_id}: {e}")
        if raise_on_error:
            raise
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

        # Resolver UsuarioID SQL objetivo (permite configurar borradores INACTIVOS antes de activar).
        ident = str(user_id)
        cursor.execute("""
            SELECT UsuarioID
            FROM Usuario_Catalogo
            WHERE (UsuarioID = TRY_CONVERT(INT, %s)
                   OR LOWER(CAST(PublicUUID AS VARCHAR(36))) = LOWER(%s))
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

                unknown_suc = [code for code in codes if code.lower() not in branch_companies]
                if unknown_suc:
                    raise HTTPException(status_code=400, detail={
                        "message": "Sucursal desconocida o inactiva en el catálogo SQL del servidor",
                        "invalid_sucursales": unknown_suc,
                        "server_id": canonical_server_ids.get(low_srv, srv_uuid),
                    })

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

                unknown_wh = [code for code in codes if code.lower() not in wh_companies]
                if unknown_wh:
                    raise HTTPException(status_code=400, detail={
                        "message": "Almacén desconocido o inactivo en el catálogo SQL del servidor",
                        "invalid_warehouses": unknown_wh,
                        "server_id": canonical_server_ids.get(low_srv, srv_uuid),
                    })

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
    Crea un usuario desde administración con política fail-closed SEC_RBAC G1.

    Garantías:
    - Permite alta segura en borrador INACTIVO (active=False por defecto cuando se omite).
    - Si se solicita creación ACTIVA (active=True / activo=True), valida atómicamente en la
      misma transacción SQL: identidad canónica, rol activo + permisos efectivos, empresa
      corporativa y alcance operativo requerido (servidores/sucursales/almacenes). Si falta
      cualquier requisito, hace rollback completo y responde HTTP 409 estructurado.
    - Preserva menor privilegio ADMIN vs SUPERADMIN y anti-escalamiento corporativo.
    - Devuelve identidad SQL canónica real (usuario_id y public_uuid).
    """
    tiene_permiso_rbac = await verificar_permiso_rbac(current_user, 'SISTEMA_USUARIOS_CREAR')
    if not tiene_permiso_rbac:
        current_level = _get_role_level(current_user.get('role', ''))
        if current_level < 3:
            raise HTTPException(status_code=403, detail="No autorizado para crear usuarios")

    email = str(user_data.get('email') or '').strip()
    name = str(user_data.get('name') or '').strip()
    password = user_data.get('password')
    role = str(user_data.get('role') or '').strip()

    if not email or not name or not password:
        raise HTTPException(status_code=400, detail="Email, nombre y contraseña son requeridos")

    valid_password, password_error = validate_password_strength(password)
    if not valid_password:
        raise HTTPException(status_code=400, detail=password_error)

    raw_active = user_data.get('active') if 'active' in user_data else user_data.get('activo')
    requested_active = _parse_bool_flag(raw_active, default=False)

    # Normalizar alcance opcional enviado en el alta integrada
    raw_empresas = user_data.get('empresas_ids')
    if raw_empresas is None and user_data.get('empresa_id') is not None:
        raw_empresas = [user_data.get('empresa_id')]
    normalized_empresas: List[int] = []
    if raw_empresas is not None:
        if not isinstance(raw_empresas, list):
            raise HTTPException(status_code=400, detail="empresas_ids debe ser una lista de enteros")
        seen_emp: set[int] = set()
        for item in raw_empresas:
            try:
                eid = int(item)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="empresas_ids contiene valores inválidos")
            if eid > 0 and eid not in seen_emp:
                seen_emp.add(eid)
                normalized_empresas.append(eid)

    normalized_servers = _g1_dedupe_codes(user_data.get('allowed_servers') or [], field_name="allowed_servers") if user_data.get('allowed_servers') is not None else []
    normalized_sucursales = _g1_normalize_server_map(user_data.get('allowed_sucursales') or {}, "allowed_sucursales") if user_data.get('allowed_sucursales') is not None else {}
    normalized_warehouses = _g1_normalize_server_map(user_data.get('allowed_warehouses') or {}, "allowed_warehouses") if user_data.get('allowed_warehouses') is not None else {}

    servers_set_lower = {s.lower() for s in normalized_servers}
    orphan_suc = [s for s, codes in normalized_sucursales.items() if codes and s.lower() not in servers_set_lower]
    if orphan_suc:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "No se pueden asignar sucursales de servidores no habilitados",
                "orphan_servers": orphan_suc,
            },
        )
    orphan_wh = [s for s, codes in normalized_warehouses.items() if codes and s.lower() not in servers_set_lower]
    if orphan_wh:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "No se pueden asignar almacenes de servidores no habilitados",
                "orphan_servers": orphan_wh,
            },
        )

    existing = await repo.find_user_by_email(email)
    if existing:
        raise HTTPException(status_code=400, detail="El email ya está registrado")

    hashed_pw = hash_password(password)
    public_uuid = str(uuid.uuid4())
    nombre = name
    apellidos = ""
    if " " in name:
        parts = name.split(" ", 1)
        nombre, apellidos = parts[0], parts[1]

    conn = None
    try:
        conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10)
        cursor = conn.cursor()

        actor_sql = _resolve_actor_sql_identity_on_cursor(cursor, current_user)
        actor_usuario_id = actor_sql["usuario_id"]
        actor_is_superadmin = bool(actor_sql["is_superadmin"])

        if actor_usuario_id is None:
            raise HTTPException(
                status_code=403,
                detail="Identidad SQL activa del actor requerida para crear usuarios",
            )

        cursor.execute("""
            SELECT TOP 1 UsuarioID
            FROM dbo.Usuario_Catalogo
            WHERE LOWER(Email) = LOWER(%s)
        """, (email,))
        if cursor.fetchone():
            raise HTTPException(status_code=400, detail="El email ya está registrado")

        resolved_rol_id = None
        resolved_rol_code = None
        resolved_rol_name = role or None
        if role:
            cursor.execute("""
                SELECT TOP 1 RolID, UPPER(LTRIM(RTRIM(CodigoRol))) AS CodigoRol, NombreRol
                FROM dbo.Usuario_Roles
                WHERE ISNULL(Activo, 1) = 1
                  AND (UPPER(LTRIM(RTRIM(CodigoRol))) = UPPER(%s)
                       OR LOWER(LTRIM(RTRIM(NombreRol))) = LOWER(%s))
            """, (role, role))
            rol_row = cursor.fetchone()
            if not rol_row:
                raise HTTPException(status_code=400, detail=f"Rol inválido o inactivo: {role}")
            resolved_rol_id = int(_extract_row_val(rol_row, ("RolID",), 0))
            resolved_rol_code = str(_extract_row_val(rol_row, ("CodigoRol",), 1, "") or "").strip().upper()
            resolved_rol_name = str(_extract_row_val(rol_row, ("NombreRol",), 2, role) or role)

            if resolved_rol_code in _SUPERADMIN_ROLE_CODES and not actor_is_superadmin:
                raise HTTPException(
                    status_code=403,
                    detail="Solo un SuperAdministrador puede crear usuarios SuperAdministrador",
                )

        # Validar empresas solicitadas + anti-escalamiento para ADMIN no SuperAdmin
        actor_empresas: set[int] = set()
        actor_servers: set[str] = set()
        if not actor_is_superadmin and (normalized_empresas or normalized_servers):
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
                int(_extract_row_val(r, ("EmpresaID",), 0))
                for r in (cursor.fetchall() or [])
                if _extract_row_val(r, ("EmpresaID",), 0) is not None
            }
            cursor.execute("""
                SELECT DISTINCT LOWER(CAST(ServidorID AS VARCHAR(36))) AS ServidorID
                FROM dbo.Usuario_ServidoresAsignacion
                WHERE UsuarioID = %s AND ISNULL(Activo, 1) = 1
            """, (actor_usuario_id,))
            actor_servers = {
                str(_extract_row_val(r, ("ServidorID",), 0, "")).strip().lower()
                for r in (cursor.fetchall() or [])
                if _extract_row_val(r, ("ServidorID",), 0)
            }
            if not actor_empresas and not actor_servers:
                raise HTTPException(
                    status_code=403,
                    detail="Anti-escalamiento RBAC: el actor no posee alcance asignable verificable",
                )

        if normalized_empresas:
            invalid_empresas: List[int] = []
            for eid in normalized_empresas:
                cursor.execute("""
                    SELECT TOP 1 EmpresaID
                    FROM dbo.Sistema_Empresas
                    WHERE EmpresaID = %s AND ISNULL(Activo, 1) = 1
                """, (eid,))
                if not cursor.fetchone():
                    invalid_empresas.append(eid)
            if invalid_empresas:
                raise HTTPException(
                    status_code=400,
                    detail={
                        "message": "Una o más empresas no existen o están inactivas",
                        "invalid_empresas": invalid_empresas,
                    },
                )
            if not actor_is_superadmin:
                out_emp = [eid for eid in normalized_empresas if eid not in actor_empresas]
                if out_emp:
                    raise HTTPException(
                        status_code=403,
                        detail={
                            "message": "Anti-escalamiento RBAC: empresa fuera del alcance autorizado del actor",
                            "unauthorized_empresas": out_emp,
                        },
                    )

        canonical_server_ids: Dict[str, str] = {}
        if normalized_servers:
            invalid_servers: List[str] = []
            for srv_uuid in normalized_servers:
                cursor.execute("""
                    SELECT id
                    FROM Servidores_Conexiones
                    WHERE LOWER(CAST(id AS VARCHAR(36))) = %s AND activo = 1
                """, (srv_uuid.lower(),))
                srow = cursor.fetchone()
                if srow and _extract_row_val(srow, ("id",), 0) is not None:
                    canonical_server_ids[srv_uuid.lower()] = str(_extract_row_val(srow, ("id",), 0)).strip()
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
            if not actor_is_superadmin:
                unauthorized_servers: List[str] = []
                for srv_uuid in normalized_servers:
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
                        int(_extract_row_val(r, ("EmpresaID",), 0))
                        for r in (cursor.fetchall() or [])
                        if _extract_row_val(r, ("EmpresaID",), 0) is not None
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

        # Insertar SIEMPRE inicialmente como Activo = 0 dentro de la transacción atómica
        cursor.execute("""
            INSERT INTO dbo.Usuario_Catalogo
            (CodigoUsuario, Username, Email, PasswordHashTexto, Nombre, Apellidos, Activo, FechaAlta, PublicUUID, CreatedBy)
            VALUES (%s, %s, %s, %s, %s, %s, 0, GETDATE(), %s, %s)
        """, (
            email[:50],
            email,
            email,
            hashed_pw,
            nombre,
            apellidos,
            public_uuid,
            actor_usuario_id,
        ))
        cursor.execute("SELECT SCOPE_IDENTITY()")
        id_row = cursor.fetchone()
        usuario_id_sql = int(_extract_row_val(id_row, ("UsuarioID", ""), 0))

        if resolved_rol_id is not None:
            cursor.execute("""
                INSERT INTO dbo.Usuario_RolesAsignacion
                (UsuarioID, RolID, EsPrincipal, Activo, FechaInicio, CreatedAt, CreatedBy)
                VALUES (%s, %s, 1, 1, GETDATE(), GETDATE(), %s)
            """, (usuario_id_sql, resolved_rol_id, actor_usuario_id))

        for idx, eid in enumerate(normalized_empresas):
            cursor.execute("""
                INSERT INTO dbo.Usuario_EmpresasAsignacion
                (UsuarioID, EmpresaID, EsPrincipal, FechaInicio, Activo, CreatedAt, CreatedBy)
                VALUES (%s, %s, %s, GETDATE(), 1, GETDATE(), %s)
            """, (usuario_id_sql, eid, 1 if idx == 0 else 0, actor_usuario_id))

        for srv_uuid in normalized_servers:
            canonical_sid = canonical_server_ids[srv_uuid.lower()]
            cursor.execute("""
                INSERT INTO Usuario_ServidoresAsignacion
                (UsuarioID, ServidorID, LegacyMongoValue, Activo, FechaCreacion, CreadoPor, Observaciones)
                VALUES (%s, %s, %s, 1, GETDATE(), %s, 'SEC_RBAC-G1: Alta integrada')
            """, (usuario_id_sql, canonical_sid, canonical_sid, actor_usuario_id))

        for srv_uuid, sucursales in normalized_sucursales.items():
            if not sucursales:
                continue
            canonical_sid = canonical_server_ids[srv_uuid.lower()]
            for suc_codigo in sucursales:
                cursor.execute("""
                    INSERT INTO Usuario_SucursalesAsignacion
                    (UsuarioID, ServidorID, SucursalCodigo, LegacyMongoValue, Activo, FechaCreacion, CreadoPor, Observaciones)
                    VALUES (%s, %s, %s, %s, 1, GETDATE(), %s, 'SEC_RBAC-G1: Alta integrada')
                """, (usuario_id_sql, canonical_sid, suc_codigo, suc_codigo, actor_usuario_id))

        for srv_uuid, almacenes in normalized_warehouses.items():
            if not almacenes:
                continue
            canonical_sid = canonical_server_ids[srv_uuid.lower()]
            for alm_codigo in almacenes:
                cursor.execute("""
                    INSERT INTO Usuario_AlmacenesAsignacion
                    (UsuarioID, ServidorID, AlmacenCodigo, LegacyMongoValue, Activo, FechaCreacion, CreadoPor, Observaciones)
                    VALUES (%s, %s, %s, %s, 1, GETDATE(), %s, 'SEC_RBAC-G1: Alta integrada')
                """, (usuario_id_sql, canonical_sid, alm_codigo, alm_codigo, actor_usuario_id))

        target_snapshot = {
            "UsuarioID": usuario_id_sql,
            "PublicUUID": public_uuid,
            "Email": email,
            "Activo": 0,
            "Bloqueado": 0,
        }
        if requested_active:
            readiness = assert_user_activation_ready(cursor, usuario_id_sql, target_row=target_snapshot)
            cursor.execute(
                "UPDATE dbo.Usuario_Catalogo SET Activo = 1 WHERE UsuarioID = %s",
                (usuario_id_sql,),
            )
            final_active = True
        else:
            readiness = evaluate_user_activation_readiness(cursor, usuario_id_sql, target_row=target_snapshot)
            final_active = False

        conn.commit()
    except HTTPException:
        if conn:
            conn.rollback()
        raise
    except Exception as exc:
        if conn:
            conn.rollback()
        logger.exception(f"[SEC_RBAC-G1] Error transaccional en create_user_admin: {exc}")
        raise HTTPException(status_code=500, detail="Error transaccional al crear usuario en SQL")
    finally:
        if conn:
            conn.close()

    user_response = {
        "id": public_uuid,
        "usuario_id": usuario_id_sql,
        "UsuarioID": usuario_id_sql,
        "public_uuid": public_uuid,
        "PublicUUID": public_uuid,
        "email": email,
        "name": name,
        "role": resolved_rol_name or role,
        "role_code": resolved_rol_code,
        "telefono": user_data.get('telefono'),
        "empresas_ids": normalized_empresas,
        "sucursales": user_data.get('sucursales', []),
        "allowed_servers": [canonical_server_ids[s.lower()] for s in normalized_servers],
        "allowed_sucursales": normalized_sucursales,
        "allowed_warehouses": normalized_warehouses,
        "active": final_active,
        "activo": final_active,
        "status": "active" if final_active else "draft_inactive",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": actor_usuario_id,
    }
    return {
        "message": (
            "Usuario creado y activado exitosamente"
            if final_active
            else "Usuario creado en borrador INACTIVO (pendiente de completar configuración para activar)"
        ),
        "active": final_active,
        "status": "active" if final_active else "draft_inactive",
        "activation_readiness": readiness,
        "user": user_response,
    }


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
