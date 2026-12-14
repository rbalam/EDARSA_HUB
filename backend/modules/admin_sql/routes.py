import json
from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Router SQL-First para Administración de Usuarios, Roles y Permisos
==================================================================

ARQUITECTURA: SQL-FIRST desde EDARSAHUB_SQL
TABLAS FUENTE:
  - Usuario_Catalogo
  - Usuario_Roles
  - Usuario_RolesAsignacion
  - Usuario_Modulos
  - Usuario_ServidoresAsignacion
  - Usuario_SucursalesAsignacion
  - Servidores_Conexiones

FECHA: Junio 2026
"""

from core.sql_first.connection_factory import get_edarsahub_pymssql_connection
from fastapi import APIRouter, Depends, HTTPException
import re
from typing import Dict, Any, List, Optional
from core.security import get_current_user
from core.auth.sql_user_identity import enrich_current_user_with_sql_id
from core.rbac_helper_sql import es_admin, es_superadmin
from core.rbac.middleware import require_explicit_permission
from core.config.edarsahub_sql import get_edarsahub_connection
from modules.admin_sql import rbac_pilot_service
import logging

router = APIRouter(prefix="/api/admin-sql", tags=["Admin SQL"])


def is_admin(user: Dict[str, Any]) -> bool:
    """True para ADMIN o SUPERADMIN según resolución RBAC canónica."""
    return es_admin(user)


def require_admin(user: Dict[str, Any]) -> None:
    """Lanza excepción si el usuario no es admin."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="No autorizado - Se requiere rol de administrador")


def _has_explicit_users_menu_permission(user: Dict[str, Any]) -> bool:
    """Verifica fail-closed si el usuario posee permiso SQL explícito en Usuario_PermisosRolModulo para Usuarios."""
    actor_id = user.get("usuario_id") or user.get("UsuarioID")
    actor_email = str(user.get("email") or "").strip()
    if actor_id is None and not actor_email:
        return False
    try:
        rows = execute_query(
            """
            SELECT TOP 1 1 AS Permitido
            FROM dbo.Usuario_Catalogo u
            INNER JOIN (
                SELECT UsuarioID, RolID
                FROM dbo.Usuario_RolesContexto
                WHERE ISNULL(Activo, 1) = 1
                UNION
                SELECT UsuarioID, RolID
                FROM dbo.Usuario_RolesAsignacion
                WHERE ISNULL(Activo, 1) = 1
            ) ra
                ON ra.UsuarioID = u.UsuarioID
            INNER JOIN dbo.Usuario_Roles r
                ON r.RolID = ra.RolID AND ISNULL(r.Activo, 1) = 1
            INNER JOIN dbo.Usuario_PermisosRolModulo prm
                ON prm.RolID = r.RolID
               AND ISNULL(prm.Activo, 1) = 1
               AND prm.Permitido = 1
            INNER JOIN dbo.Usuario_Modulos m
                ON m.ModuloID = prm.ModuloID AND ISNULL(m.Activo, 1) = 1
            INNER JOIN dbo.Usuario_Acciones a
                ON a.AccionID = prm.AccionID AND ISNULL(a.Activo, 1) = 1
            WHERE ISNULL(u.Activo, 1) = 1
              AND (%s IS NOT NULL AND u.UsuarioID = %s OR LOWER(u.Email) = LOWER(%s))
              AND (
                    UPPER(CONCAT(m.CodigoModulo, '_', a.CodigoAccion)) IN (
                        'USUARIOS_VER', 'SISTEMA_USUARIOS_VER', 'USUARIOS_EDITAR', 'RBAC_ADMIN'
                    )
                 OR UPPER(m.CodigoModulo) IN ('USUARIOS', 'SISTEMA_USUARIOS', 'RBAC_ADMIN')
              )
            """,
            (actor_id, actor_id, actor_email),
        )
        return bool(rows)
    except Exception:
        return False


def require_users_menu_access(user: Dict[str, Any]) -> Dict[str, Any]:
    """Valida autorización para el menú Usuarios (admin canónico o permiso SQL explícito)."""
    enriched = enrich_current_user_with_sql_id(dict(user or {}))
    if is_admin(enriched) or _has_explicit_users_menu_permission(enriched):
        return enriched
    require_admin(enriched)
    return enriched


def execute_query(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    """Ejecuta una consulta SQL y devuelve los resultados como lista de diccionarios."""
    cn = None
    try:
        cn = get_edarsahub_connection()
        cur = cn.cursor(as_dict=True)
        cur.execute(sql, params)
        rows = cur.fetchall()
        return rows
    except Exception as e:
        logging.error(f"[ADMIN_SQL] Error ejecutando query: {e}")
        raise HTTPException(status_code=500, detail=f"Error de base de datos")
    finally:
        if cn is not None:
            cn.close()


_DEFAULT_EXECUTE_QUERY = execute_query


def _execute_query_batch(
    specs: List[tuple],
) -> List[List[Dict[str, Any]]]:
    """
    Frente 3 Rendimiento: ejecuta un lote de consultas de solo lectura reutilizando
    UNA sola conexión SQL (evita abrir 6-8 conexiones TCP secuenciales por request).
    Si execute_query está monkeypatcheado en pruebas herméticas, delega en execute_query.
    """
    if execute_query is not _DEFAULT_EXECUTE_QUERY:
        results: List[List[Dict[str, Any]]] = []
        for spec in specs:
            sql, params, swallow = spec
            try:
                results.append(execute_query(sql, params))
            except Exception:
                if swallow:
                    results.append([])
                else:
                    raise
        return results

    cn = None
    try:
        cn = get_edarsahub_connection()
        cur = cn.cursor(as_dict=True)
        results = []
        for sql, params, swallow in specs:
            try:
                cur.execute(sql, params)
                results.append(cur.fetchall() or [])
            except Exception as exc:
                if swallow:
                    logging.warning(f"[ADMIN_SQL] Consulta opcional omitida en lote: {type(exc).__name__}")
                    results.append([])
                else:
                    logging.error(f"[ADMIN_SQL] Error ejecutando query en lote: {exc}")
                    raise HTTPException(status_code=500, detail="Error de base de datos")
        return results
    except HTTPException:
        raise
    except Exception as exc:
        logging.error(f"[ADMIN_SQL] Error abriendo conexión en lote: {exc}")
        raise HTTPException(status_code=500, detail="Error de base de datos")
    finally:
        if cn is not None:
            cn.close()


def execute_write(sql: str, params: tuple = (), fetch: bool = False) -> List[Dict[str, Any]]:
    """Ejecuta una sentencia de escritura (UPDATE/INSERT/DELETE) con commit.

    Args:
        fetch: True si la sentencia devuelve resultset (p.ej. OUTPUT INSERTED.*).
    """
    cn = get_edarsahub_connection()
    try:
        cur = cn.cursor(as_dict=True)
        cur.execute(sql, params)
        rows = cur.fetchall() if fetch else []
        cn.commit()
        return rows
    except Exception as e:
        logging.error(f"[ADMIN_SQL] Error en escritura: {e}")
        raise HTTPException(status_code=500, detail=f"Error de base de datos")
    finally:
        cn.close()


@router.get("/users")
async def get_users(
    incluir_inactivos: bool = False,
    empresa_id: Optional[int] = None,
    unidad_negocio_id: Optional[str] = None,
    sucursal_id: Optional[int] = None,
    current_user: dict = Depends(get_current_user),
):
    """
    Lista todos los usuarios del sistema desde EDARSAHUB SQL.

    Incluye:
    - Datos básicos del usuario con identidad SQL canónica (usuario_id, public_uuid)
    - Rol principal asignado (deduplicado: 1 fila por usuario)
    - Roles contextuales desde dbo.Usuario_RolesContexto
    - Servidores, empresas y sucursales asignadas
    - Aislamiento por empresa, unidad de negocio y sucursal

    Args:
        incluir_inactivos: si True, también devuelve usuarios con Activo=0
                           (para poder reactivarlos desde la pantalla Usuarios).
    """
    actor = require_users_menu_access(current_user)
    actor_id_raw = actor.get("usuario_id") or actor.get("UsuarioID")
    actor_id_str = str(actor_id_raw) if actor_id_raw is not None else ""
    actor_is_global = es_superadmin(actor)

    # Filtro de estado: por defecto solo activos (comportamiento legacy).
    where_estado = "" if incluir_inactivos else "WHERE ISNULL(u.Activo, 1) = 1"

    from fastapi.concurrency import run_in_threadpool

    # OUTER APPLY TOP 1 → evita filas duplicadas cuando un usuario tiene
    # más de una asignación de rol principal activa.
    # Frente 3: las 6 consultas se ejecutan en UNA sola conexión SQL dentro de threadpool.
    users, servidores, sucursales, almacenes, roles_ctx_rows, empresas_rows = await run_in_threadpool(
        _execute_query_batch,
        [
            (
                f"""
    SELECT
        CAST(u.UsuarioID AS NVARCHAR(100)) AS id,
        CAST(u.UsuarioID AS NVARCHAR(100)) AS UsuarioID,
        u.PublicUUID,
        u.Username AS username,
        u.Email AS email,
        u.Nombre AS nombre,
        u.NombreCompleto AS name,
        u.NombreCompleto AS nombre_completo,
        u.Apellidos AS apellidos,
        u.Puesto AS puesto,
        u.Departamento AS departamento,
        ISNULL(u.Activo, 1) AS activo,
        ISNULL(u.Bloqueado, 0) AS bloqueado,
        r.NombreRol AS role,
        r.CodigoRol AS role_code,
        r.NivelJerarquia AS role_level,
        r.RolID
    FROM Usuario_Catalogo u
    OUTER APPLY (
        SELECT TOP 1 ura.RolID
        FROM Usuario_RolesAsignacion ura
        WHERE ura.UsuarioID = u.UsuarioID
          AND ISNULL(ura.Activo, 1) = 1
          AND ISNULL(ura.EsPrincipal, 1) = 1
        ORDER BY ura.RolID
    ) ra
    LEFT JOIN Usuario_Roles r
        ON r.RolID = ra.RolID
    {where_estado}
    ORDER BY u.NombreCompleto, u.Email
    """,
                (),
                False,
            ),
            (
                """
    SELECT
        CAST(UsuarioID AS NVARCHAR(100)) AS UsuarioID,
        CAST(ServidorID AS NVARCHAR(100)) AS ServidorID
    FROM Usuario_ServidoresAsignacion
    WHERE ISNULL(Activo, 1) = 1
    """,
                (),
                False,
            ),
            (
                """
    SELECT
        CAST(UsuarioID AS NVARCHAR(100)) AS UsuarioID,
        CAST(ServidorID AS NVARCHAR(100)) AS ServidorID,
        SucursalCodigo
    FROM Usuario_SucursalesAsignacion
    WHERE ISNULL(Activo, 1) = 1
    """,
                (),
                False,
            ),
            (
                """
    SELECT
        CAST(UsuarioID AS NVARCHAR(100)) AS UsuarioID,
        CAST(ServidorID AS NVARCHAR(100)) AS ServidorID,
        AlmacenCodigo
    FROM Usuario_AlmacenesAsignacion
    WHERE ISNULL(Activo, 1) = 1
    """,
                (),
                False,
            ),
            (
                """
        SELECT
            CAST(urc.UsuarioID AS NVARCHAR(100)) AS UsuarioID,
            urc.UsuarioRolContextoID,
            urc.RolID,
            r.CodigoRol,
            r.NombreRol,
            urc.EmpresaID,
            urc.UnidadNegocioID,
            urc.SucursalID,
            ISNULL(urc.EsRolPrimario, 0) AS EsRolPrimario,
            ISNULL(urc.Activo, 1) AS Activo
        FROM dbo.Usuario_RolesContexto urc
        LEFT JOIN dbo.Usuario_Roles r ON r.RolID = urc.RolID
        WHERE ISNULL(urc.Activo, 1) = 1
        """,
                (),
                True,
            ),
            (
                """
        SELECT
            CAST(UsuarioID AS NVARCHAR(100)) AS UsuarioID,
            EmpresaID
        FROM dbo.Usuario_EmpresasAsignacion
        WHERE ISNULL(Activo, 1) = 1
        """,
                (),
                True,
            ),
        ],
    )

    # Mapear servidores por usuario (deduplicado sin alterar orden)
    map_serv: Dict[str, List[str]] = {}
    map_serv_seen: Dict[str, set] = {}
    for s in servidores or []:
        uid = str(s.get("UsuarioID", "") or "").strip()
        sid = str(s.get("ServidorID", "") or "").strip()
        if uid and sid:
            seen = map_serv_seen.setdefault(uid, set())
            if sid.lower() not in seen:
                seen.add(sid.lower())
                map_serv.setdefault(uid, []).append(sid)

    # Mapear sucursales por usuario y servidor.
    # El PUT /users/{id}/permissions espera:
    # allowed_sucursales = { servidor_id: [sucursal_codigo, ...] }
    map_suc: Dict[str, Dict[str, List[str]]] = {}
    for s in sucursales or []:
        uid = str(s.get("UsuarioID", "") or "").strip()
        sid = str(s.get("ServidorID", "") or "").strip()
        codigo = str(s.get("SucursalCodigo", "") or "").strip()
        if uid and sid and codigo:
            map_suc.setdefault(uid, {}).setdefault(sid, [])
            if codigo not in map_suc[uid][sid]:
                map_suc[uid][sid].append(codigo)

    # Mapear almacenes físicos por usuario y servidor desde Usuario_AlmacenesAsignacion.
    # El PUT /users/{id}/permissions espera:
    # allowed_warehouses = { servidor_id: [almacen_codigo, ...] }
    map_alm: Dict[str, Dict[str, List[str]]] = {}
    for a in almacenes or []:
        uid = str(a.get("UsuarioID", "") or "").strip()
        sid = str(a.get("ServidorID", "") or "").strip()
        codigo = str(a.get("AlmacenCodigo", "") or "").strip()
        if uid and sid and codigo:
            map_alm.setdefault(uid, {}).setdefault(sid, [])
            if codigo not in map_alm[uid][sid]:
                map_alm[uid][sid].append(codigo)

    map_roles_ctx: Dict[str, List[Dict[str, Any]]] = {}
    map_empresas: Dict[str, set] = {}
    map_unidades: Dict[str, set] = {}
    map_sucursales_ctx: Dict[str, set] = {}
    for rc in roles_ctx_rows or []:
        uid = str(rc.get("UsuarioID", "") or "")
        if not uid:
            continue
        map_roles_ctx.setdefault(uid, []).append({
            "usuario_rol_contexto_id": rc.get("UsuarioRolContextoID"),
            "rol_id": rc.get("RolID"),
            "codigo_rol": rc.get("CodigoRol"),
            "nombre_rol": rc.get("NombreRol"),
            "empresa_id": rc.get("EmpresaID"),
            "unidad_negocio_id": rc.get("UnidadNegocioID"),
            "sucursal_id": rc.get("SucursalID"),
            "es_rol_primario": bool(rc.get("EsRolPrimario", False)),
            "activo": bool(rc.get("Activo", True)),
        })
        if rc.get("EmpresaID") is not None:
            map_empresas.setdefault(uid, set()).add(int(rc["EmpresaID"]))
        if rc.get("UnidadNegocioID"):
            map_unidades.setdefault(uid, set()).add(str(rc["UnidadNegocioID"]).strip().upper())
        if rc.get("SucursalID") is not None:
            map_sucursales_ctx.setdefault(uid, set()).add(int(rc["SucursalID"]))

    for er in empresas_rows or []:
        uid = str(er.get("UsuarioID", "") or "")
        if uid and er.get("EmpresaID") is not None:
            map_empresas.setdefault(uid, set()).add(int(er["EmpresaID"]))

    actor_empresas = map_empresas.get(actor_id_str, set()) if actor_id_str else set()
    actor_unidades = map_unidades.get(actor_id_str, set()) if actor_id_str else set()
    actor_sucursales = map_sucursales_ctx.get(actor_id_str, set()) if actor_id_str else set()

    if not actor_is_global:
        if empresa_id is not None and actor_empresas and int(empresa_id) not in actor_empresas:
            raise HTTPException(
                status_code=403,
                detail=f"Aislamiento corporativo: sin acceso a EmpresaID={empresa_id}",
            )
        if unidad_negocio_id is not None and actor_unidades:
            if str(unidad_negocio_id).strip().upper() not in actor_unidades:
                raise HTTPException(
                    status_code=403,
                    detail=f"Aislamiento por unidad de negocio: sin acceso a UnidadNegocioID={unidad_negocio_id}",
                )
        if sucursal_id is not None and actor_sucursales and int(sucursal_id) not in actor_sucursales:
            raise HTTPException(
                status_code=403,
                detail=f"Aislamiento por sucursal: sin acceso a SucursalID={sucursal_id}",
            )

    has_actor_scope = not actor_is_global and bool(actor_empresas or actor_unidades or actor_sucursales)

    # Enriquecer usuarios con asignaciones e identidad canónica
    rbac_map = rbac_pilot_service.get_rbac_map()
    result_users: List[Dict[str, Any]] = []
    for u in users:
        uid = str(u.get("UsuarioID", ""))
        u["usuario_id"] = int(uid) if uid.isdigit() else None
        raw_uuid = u.get("PublicUUID")
        u["public_uuid"] = str(raw_uuid).strip() if raw_uuid is not None and str(raw_uuid).strip() else None
        u["roles_contexto"] = map_roles_ctx.get(uid, [])
        u["empresas_ids"] = sorted(map_empresas.get(uid, set()))
        # Normalizar estado: el frontend lee `active` (booleano). Antes solo
        # existía `activo` → todos se mostraban "Inactivo". Exponemos ambos.
        u["active"] = bool(u.get("activo"))
        u["allowed_servers"] = map_serv.get(uid, [])
        allowed_sucursales = map_suc.get(uid, {})
        u["allowed_sucursales"] = allowed_sucursales
        u["allowed_warehouses"] = map_alm.get(uid, {})
        u["sucursales"] = [
            codigo
            for codigos in allowed_sucursales.values()
            for codigo in codigos
        ]
        rbac = rbac_map.get(uid, {})
        u["sec_perfil"] = rbac.get("sec_perfil")
        u["sec_roles"] = rbac.get("sec_roles", [])
        u["sec_permisos"] = rbac.get("sec_permisos", [])

        u_empresas = map_empresas.get(uid, set())
        u_unidades = map_unidades.get(uid, set())
        u_sucursales = map_sucursales_ctx.get(uid, set())

        if has_actor_scope and uid != actor_id_str:
            if actor_empresas and u_empresas and not (actor_empresas & u_empresas):
                continue
            if actor_unidades and u_unidades and not (actor_unidades & u_unidades):
                continue
            if actor_sucursales and u_sucursales and not (actor_sucursales & u_sucursales):
                continue

        if empresa_id is not None and int(empresa_id) not in u_empresas:
            continue
        if unidad_negocio_id is not None and str(unidad_negocio_id).strip().upper() not in u_unidades:
            continue
        if sucursal_id is not None and int(sucursal_id) not in u_sucursales:
            continue

        result_users.append(u)

    return result_users


@router.get("/users/scope-catalog")
async def get_users_scope_catalog(
    current_user: dict = Depends(get_current_user),
):
    """
    Catálogo canónico de alcance asignable para Seguridad -> Usuarios -> Permisos.

    Reglas canónicas:
    - 100% EDARSAHUB SQL (sin conexiones LIVE a POS externos).
    - Autorización por RBAC de asignación (menú Usuarios / administración),
      sin confundir con el acceso operativo del actor en Usuario_ServidoresAsignacion.
    - Aislamiento corporativo fail-closed para administradores con alcance por empresa;
      SUPERADMIN recibe el catálogo global activo.
    - Almacenes físicos exclusivamente desde dbo.Inventario_Almacenes.
    - Nunca inventa entidades Grupo ni Corporativo (devuelve listas vacías y nulls
      mientras no exista catálogo SQL canónico).
    """
    actor = require_users_menu_access(current_user)
    actor_id_raw = actor.get("usuario_id") or actor.get("UsuarioID")
    actor_id_int = (
        int(actor_id_raw)
        if actor_id_raw is not None and not isinstance(actor_id_raw, bool) and str(actor_id_raw).strip().isdigit()
        else None
    )
    actor_is_global = es_superadmin(actor)

    actor_empresas: set[int] = set()
    if not actor_is_global:
        if actor_id_int is None:
            raise HTTPException(
                status_code=403,
                detail="Identidad SQL del actor requerida para consultar el catálogo de alcance asignable",
            )
        actor_emp_rows = execute_query(
            """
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
            """,
            (actor_id_int, actor_id_int),
        )
        actor_empresas = {
            int(r["EmpresaID"])
            for r in (actor_emp_rows or [])
            if r.get("EmpresaID") is not None
        }
        if not actor_empresas:
            raise HTTPException(
                status_code=403,
                detail="Sin alcance corporativo asignado para consultar el catálogo de alcance",
            )

    from fastapi.concurrency import run_in_threadpool

    empresas_rows, servers_rows, emp_srv_rows, suc_map_rows, almacenes_rows = await run_in_threadpool(
        _execute_query_batch,
        [
            (
                """
    SELECT
        EmpresaID,
        CodigoEmpresa,
        NombreEmpresa,
        NombreComercial
    FROM dbo.Sistema_Empresas
    WHERE ISNULL(Activo, 1) = 1
    ORDER BY NombreEmpresa, EmpresaID
    """,
                (),
                False,
            ),
            (
                """
    SELECT
        CAST(id AS NVARCHAR(100)) AS id,
        nombre,
        system_type,
        tipo_conexion,
        EmpresaID
    FROM dbo.Servidores_Conexiones
    WHERE ISNULL(activo, 1) = 1
    ORDER BY nombre
    """,
                (),
                False,
            ),
            (
                """
    SELECT
        EmpresaID,
        CAST(ServidorID AS NVARCHAR(100)) AS ServidorID,
        CodigoSucursalSistema,
        NombreSucursalSistema
    FROM dbo.Sistema_EmpresasServidores
    WHERE ISNULL(Activo, 1) = 1
    ORDER BY Prioridad, EmpresaServidorID
    """,
                (),
                False,
            ),
            (
                """
    SELECT
        m.SucursalID,
        CAST(m.ServidorID AS NVARCHAR(100)) AS ServidorID,
        m.SucursalOrigenID,
        s.CodigoSucursal,
        s.NombreSucursal,
        s.EmpresaID
    FROM dbo.Sistema_SucursalServidorMapeo m
    INNER JOIN dbo.Sistema_Sucursales s
        ON s.SucursalID = m.SucursalID
       AND ISNULL(s.Activo, 1) = 1
    WHERE ISNULL(m.Activo, 1) = 1
    ORDER BY s.NombreSucursal, m.MapeoID
    """,
                (),
                False,
            ),
            (
                """
    SELECT
        AlmacenID,
        EmpresaID,
        SucursalID,
        CodigoAlmacen,
        NombreAlmacen,
        TipoAlmacen,
        ISNULL(PermiteCompras, 0) AS PermiteCompras,
        ISNULL(PermiteVentas, 0) AS PermiteVentas
    FROM dbo.Inventario_Almacenes
    WHERE ISNULL(Activo, 1) = 1
    ORDER BY CodigoAlmacen, NombreAlmacen
    """,
                (),
                False,
            ),
        ],
    )

    empresas_by_id: Dict[int, Dict[str, Any]] = {}
    for row in empresas_rows or []:
        eid_raw = row.get("EmpresaID")
        if eid_raw is None:
            continue
        eid = int(eid_raw)
        if not actor_is_global and eid not in actor_empresas:
            continue
        empresas_by_id[eid] = {
            "id": eid,
            "codigo": str(row.get("CodigoEmpresa") or "").strip(),
            "nombre": str(row.get("NombreEmpresa") or "").strip(),
            "nombre_comercial": str(row.get("NombreComercial") or "").strip() or None,
        }

    # Indexar almacenes físicos por SucursalID y por EmpresaID
    almacenes_by_sucursal: Dict[int, List[Dict[str, Any]]] = {}
    almacenes_by_empresa: Dict[int, List[Dict[str, Any]]] = {}
    for row in almacenes_rows or []:
        codigo = str(row.get("CodigoAlmacen") or "").strip()
        if not codigo:
            continue
        eid = int(row["EmpresaID"]) if row.get("EmpresaID") is not None else None
        sid_suc = int(row["SucursalID"]) if row.get("SucursalID") is not None else None
        if not actor_is_global and eid is not None and eid not in actor_empresas:
            continue
        item = {
            "id": codigo,
            "almacen_id": row.get("AlmacenID"),
            "codigo": codigo,
            "nombre": str(row.get("NombreAlmacen") or codigo).strip(),
            "tipo": str(row.get("TipoAlmacen") or "ALMACEN_FISICO").strip(),
            "sucursal_id": sid_suc,
            "empresa_id": eid,
            "permite_compras": bool(row.get("PermiteCompras", False)),
            "permite_ventas": bool(row.get("PermiteVentas", False)),
        }
        if sid_suc is not None:
            almacenes_by_sucursal.setdefault(sid_suc, []).append(item)
        if eid is not None:
            almacenes_by_empresa.setdefault(eid, []).append(item)

    # Indexar relaciones servidor -> empresas y servidor -> sucursales
    srv_empresas: Dict[str, set[int]] = {}
    srv_sucursales: Dict[str, List[Dict[str, Any]]] = {}
    srv_suc_seen: Dict[str, set[str]] = {}
    srv_sucursal_ids: Dict[str, set[int]] = {}

    for row in suc_map_rows or []:
        sid_low = str(row.get("ServidorID") or "").strip().lower()
        if not sid_low:
            continue
        eid = int(row["EmpresaID"]) if row.get("EmpresaID") is not None else None
        if not actor_is_global and (eid is None or eid not in actor_empresas):
            continue
        if eid is not None:
            srv_empresas.setdefault(sid_low, set()).add(eid)
        suc_id = int(row["SucursalID"]) if row.get("SucursalID") is not None else None
        if suc_id is not None:
            srv_sucursal_ids.setdefault(sid_low, set()).add(suc_id)
        codigo = str(row.get("SucursalOrigenID") or row.get("CodigoSucursal") or "").strip()
        nombre = str(row.get("NombreSucursal") or codigo).strip()
        if codigo:
            seen = srv_suc_seen.setdefault(sid_low, set())
            if codigo.lower() not in seen:
                seen.add(codigo.lower())
                srv_sucursales.setdefault(sid_low, []).append({
                    "id": codigo,
                    "codigo": codigo,
                    "nombre": nombre,
                    "sucursal_id": suc_id,
                    "empresa_id": eid,
                })

    for row in emp_srv_rows or []:
        sid_low = str(row.get("ServidorID") or "").strip().lower()
        if not sid_low:
            continue
        eid = int(row["EmpresaID"]) if row.get("EmpresaID") is not None else None
        if not actor_is_global and (eid is None or eid not in actor_empresas):
            continue
        if eid is not None:
            srv_empresas.setdefault(sid_low, set()).add(eid)
        codigo = str(row.get("CodigoSucursalSistema") or "").strip()
        nombre = str(row.get("NombreSucursalSistema") or codigo).strip()
        if codigo:
            seen = srv_suc_seen.setdefault(sid_low, set())
            if codigo.lower() not in seen:
                seen.add(codigo.lower())
                srv_sucursales.setdefault(sid_low, []).append({
                    "id": codigo,
                    "codigo": codigo,
                    "nombre": nombre,
                    "sucursal_id": None,
                    "empresa_id": eid,
                })

    catalog_servers: List[Dict[str, Any]] = []
    for srv in servers_rows or []:
        srv_id = str(srv.get("id") or "").strip()
        if not srv_id:
            continue
        sid_low = srv_id.lower()
        emp_ids = set(srv_empresas.get(sid_low, set()))
        direct_eid = int(srv["EmpresaID"]) if srv.get("EmpresaID") is not None else None
        if direct_eid is not None and (actor_is_global or direct_eid in actor_empresas):
            emp_ids.add(direct_eid)

        if not actor_is_global and not (emp_ids & actor_empresas):
            continue

        sorted_emp_ids = sorted(eid for eid in emp_ids if eid in empresas_by_id or actor_is_global)
        server_empresas_objs = [
            empresas_by_id[eid] for eid in sorted_emp_ids if eid in empresas_by_id
        ]

        # Almacenes físicos desde dbo.Inventario_Almacenes por SucursalID mapeada (o EmpresaID)
        alm_list: List[Dict[str, Any]] = []
        alm_seen: set[str] = set()
        mapped_suc_ids = sorted(srv_sucursal_ids.get(sid_low, set()))
        if mapped_suc_ids:
            for suc_id in mapped_suc_ids:
                for alm in almacenes_by_sucursal.get(suc_id, []):
                    key = f"{alm['codigo'].lower()}::{alm.get('sucursal_id')}"
                    if key not in alm_seen:
                        alm_seen.add(key)
                        alm_list.append(alm)
        else:
            for eid in sorted_emp_ids:
                for alm in almacenes_by_empresa.get(eid, []):
                    key = f"{alm['codigo'].lower()}::{alm.get('sucursal_id')}"
                    if key not in alm_seen:
                        alm_seen.add(key)
                        alm_list.append(alm)

        catalog_servers.append({
            "id": srv_id,
            "name": str(srv.get("nombre") or srv_id).strip(),
            "nombre": str(srv.get("nombre") or srv_id).strip(),
            "system_type": srv.get("system_type"),
            "tipo_conexion": srv.get("tipo_conexion"),
            "empresa_id": direct_eid if (direct_eid in sorted_emp_ids) else (sorted_emp_ids[0] if sorted_emp_ids else None),
            "empresa_ids": sorted_emp_ids,
            "empresas": server_empresas_objs,
            "grupo_id": None,
            "grupo_nombre": None,
            "corporativo_id": None,
            "corporativo_nombre": None,
            "sucursales": srv_sucursales.get(sid_low, []),
            "almacenes": alm_list,
        })

    return {
        "servers": catalog_servers,
        "empresas": list(empresas_by_id.values()),
        "grupos": [],
        "corporativos": [],
        "metadata": {
            "source": "EDARSAHUB_SQL_CANONICAL",
            "live_pos_queries": False,
            "scope_mode": "GLOBAL_SUPERADMIN" if actor_is_global else "SCOPED_COMPANY_ADMIN",
            "warehouses_source": "dbo.Inventario_Almacenes",
            "invented_hierarchy": False,
        },
    }


@router.patch("/users/{user_id}/toggle-activo")
async def toggle_user_activo(
    user_id: str,
    current_user: dict = Depends(get_current_user),
    _rbac_admin: dict = Depends(require_explicit_permission("RBAC_ADMIN")),
):
    """Toggle a user atomically, enforcing canonical SQL corporate scope."""
    require_admin(current_user)
    actor_email = str(current_user.get("email") or "").strip()
    if not actor_email:
        raise HTTPException(status_code=403, detail="Identidad SQL requerida")

    conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10)
    try:
        cur = conn.cursor(as_dict=True)
        cur.execute("""
            SELECT TOP 1 UsuarioID
            FROM dbo.Usuario_Catalogo
            WHERE LOWER(Email) = LOWER(%s) AND Activo = 1
        """, (actor_email,))
        actor_row = cur.fetchone()
        if not actor_row:
            raise HTTPException(status_code=403, detail="Actor SQL no autorizado")
        actor_id = actor_row["UsuarioID"]

        cur.execute("""
            SELECT TOP 1 UsuarioID, PublicUUID, ISNULL(Activo, 1) AS Activo, Email, ISNULL(Bloqueado, 0) AS Bloqueado
            FROM dbo.Usuario_Catalogo WITH (UPDLOCK, HOLDLOCK)
            WHERE UsuarioID = TRY_CONVERT(INT, %s)
               OR LOWER(CAST(PublicUUID AS NVARCHAR(36))) = LOWER(%s)
        """, (user_id, user_id))
        target = cur.fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="Usuario no encontrado")
        target_id = target["UsuarioID"]
        if str(actor_id) == str(target_id):
            raise HTTPException(status_code=403, detail="No se permite modificar el propio estado")

        cur.execute("""
            SELECT TOP 1 1 AS Autorizado
            FROM dbo.Usuario_RolesAsignacion ra
            JOIN dbo.Usuario_Roles r ON r.RolID = ra.RolID
            WHERE ra.UsuarioID = %s AND ra.Activo = 1 AND r.Activo = 1
              AND r.CodigoRol IN ('SUPERADMIN', 'SUPERADMINISTRADOR')
        """, (actor_id,))
        actor_global = bool(cur.fetchone())

        # A scoped ADMIN cannot change a SUPERADMIN, even when companies overlap.
        if not actor_global:
            cur.execute("""
                SELECT TOP 1 1 AS Protegido
                FROM dbo.Usuario_RolesAsignacion ra
                JOIN dbo.Usuario_Roles r ON r.RolID = ra.RolID
                WHERE ra.UsuarioID = %s AND ra.Activo = 1 AND r.Activo = 1
                  AND r.CodigoRol IN ('SUPERADMIN', 'SUPERADMINISTRADOR')
            """, (target_id,))
            if cur.fetchone():
                raise HTTPException(status_code=403, detail="Usuario de autoridad superior")

            # Require at least one active company on the target, and EVERY
            # target company must be explicitly assigned to the actor.
            cur.execute("""
                SELECT COUNT(DISTINCT EmpresaID) AS Total
                FROM dbo.Usuario_EmpresasAsignacion
                WHERE UsuarioID = %s AND Activo = 1
            """, (target_id,))
            total = int((cur.fetchone() or {}).get("Total") or 0)
            if total == 0:
                raise HTTPException(status_code=403, detail="Usuario sin alcance corporativo verificable")
            cur.execute("""
                SELECT COUNT(DISTINCT target.EmpresaID) AS FueraAlcance
                FROM dbo.Usuario_EmpresasAsignacion target
                WHERE target.UsuarioID = %s AND target.Activo = 1
                  AND NOT EXISTS (
                    SELECT 1 FROM dbo.Usuario_EmpresasAsignacion actor
                    WHERE actor.UsuarioID = %s AND actor.Activo = 1
                      AND actor.EmpresaID = target.EmpresaID
                  )
            """, (target_id, actor_id))
            if int((cur.fetchone() or {}).get("FueraAlcance") or 0):
                raise HTTPException(status_code=403, detail="Usuario fuera del alcance corporativo")

        nuevo = 0 if bool(target["Activo"]) else 1
        activation_readiness = None
        if nuevo == 1:
            from modules.auth.service import assert_user_activation_ready
            activation_readiness = assert_user_activation_ready(cur, int(target_id), target_row=target)

        cur.execute(
            "UPDATE dbo.Usuario_Catalogo SET Activo = %s WHERE UsuarioID = %s",
            (nuevo, target_id),
        )
        sesiones_revocadas = 0
        if nuevo == 0:
            cur.execute("""
                UPDATE dbo.Sesiones
                SET EstaActiva = 0, FechaRevocacion = GETUTCDATE(),
                    MotivoRevocacion = 'user_deactivated',
                    FechaModificacion = GETUTCDATE()
                OUTPUT INSERTED.SesionID
                WHERE EstaActiva = 1 AND UsuarioID IN (%s, %s)
            """, (str(target.get("PublicUUID") or ""), str(target_id)))
            sesiones_revocadas = len(cur.fetchall() or [])
        conn.commit()
        response = {
            "success": True, "id": str(target_id), "email": target["Email"],
            "activo": bool(nuevo), "active": bool(nuevo),
            "sesiones_revocadas": sesiones_revocadas,
        }
        if activation_readiness is not None:
            response["activation_readiness"] = activation_readiness
        return response
    except HTTPException:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        logging.exception("[ADMIN_SQL] toggle-activo SQL failed; rolled back")
        raise HTTPException(status_code=500, detail="Error transaccional al modificar usuario")
    finally:
        conn.close()




@router.get("/users/{user_id}/activation-readiness")
async def get_user_activation_readiness(
    user_id: str,
    current_user: dict = Depends(get_current_user),
):
    """Evalúa en modo solo lectura si un usuario cumple el contrato canónico de activación SEC_RBAC G1."""
    current_user = require_users_menu_access(current_user)
    actor_email = str(current_user.get("email") or "").strip()
    if not actor_email:
        raise HTTPException(status_code=403, detail="Identidad SQL requerida")

    conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10)
    try:
        cur = conn.cursor(as_dict=True)
        cur.execute("""
            SELECT TOP 1 UsuarioID
            FROM dbo.Usuario_Catalogo
            WHERE LOWER(Email) = LOWER(%s) AND Activo = 1
        """, (actor_email,))
        actor_row = cur.fetchone()
        if not actor_row:
            raise HTTPException(status_code=403, detail="Actor SQL no autorizado")
        actor_id = int(actor_row["UsuarioID"])

        cur.execute("""
            SELECT TOP 1 UsuarioID, CAST(PublicUUID AS NVARCHAR(36)) AS PublicUUID,
                         Email, ISNULL(Activo, 0) AS Activo, ISNULL(Bloqueado, 0) AS Bloqueado
            FROM dbo.Usuario_Catalogo
            WHERE UsuarioID = TRY_CONVERT(INT, %s)
               OR LOWER(CAST(PublicUUID AS NVARCHAR(36))) = LOWER(%s)
        """, (user_id, user_id))
        target = cur.fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="Usuario no encontrado")
        target_id = int(target["UsuarioID"])

        cur.execute("""
            SELECT TOP 1 1 AS Autorizado
            FROM dbo.Usuario_RolesAsignacion ra
            JOIN dbo.Usuario_Roles r ON r.RolID = ra.RolID
            WHERE ra.UsuarioID = %s AND ra.Activo = 1 AND r.Activo = 1
              AND r.CodigoRol IN ('SUPERADMIN', 'SUPERADMINISTRADOR')
        """, (actor_id,))
        actor_global = bool(cur.fetchone())

        if not actor_global:
            cur.execute("""
                SELECT DISTINCT EmpresaID
                FROM (
                    SELECT EmpresaID FROM dbo.Usuario_EmpresasAsignacion
                    WHERE UsuarioID = %s AND ISNULL(Activo, 1) = 1 AND EmpresaID IS NOT NULL
                    UNION
                    SELECT EmpresaID FROM dbo.Usuario_RolesContexto
                    WHERE UsuarioID = %s AND ISNULL(Activo, 1) = 1 AND EmpresaID IS NOT NULL
                ) e
            """, (actor_id, actor_id))
            actor_emps = {int(r["EmpresaID"]) for r in (cur.fetchall() or []) if r.get("EmpresaID") is not None}
            cur.execute("""
                SELECT DISTINCT EmpresaID
                FROM (
                    SELECT EmpresaID FROM dbo.Usuario_EmpresasAsignacion
                    WHERE UsuarioID = %s AND ISNULL(Activo, 1) = 1 AND EmpresaID IS NOT NULL
                    UNION
                    SELECT EmpresaID FROM dbo.Usuario_RolesContexto
                    WHERE UsuarioID = %s AND ISNULL(Activo, 1) = 1 AND EmpresaID IS NOT NULL
                ) e
            """, (target_id, target_id))
            target_emps = {int(r["EmpresaID"]) for r in (cur.fetchall() or []) if r.get("EmpresaID") is not None}
            if target_emps and not target_emps.issubset(actor_emps):
                raise HTTPException(status_code=403, detail="Usuario fuera del alcance corporativo")

        from modules.auth.service import evaluate_user_activation_readiness
        readiness = evaluate_user_activation_readiness(cur, target_id, target_row=target)
        return {
            **readiness,
            "active": bool(target.get("Activo")),
            "activo": bool(target.get("Activo")),
            "email": target.get("Email"),
        }
    except HTTPException:
        raise
    except Exception:
        logging.exception("[ADMIN_SQL] Error evaluando activation-readiness")
        raise HTTPException(status_code=500, detail="Error al evaluar requisitos de activación")
    finally:
        conn.close()


@router.put("/users/{user_id}/empresas")
async def update_user_empresas_sql(
    user_id: str,
    payload: Dict[str, Any],
    current_user: dict = Depends(get_current_user),
    _rbac_admin: dict = Depends(require_explicit_permission("RBAC_ADMIN")),
):
    """Asigna empresas canónicas en dbo.Usuario_EmpresasAsignacion (soporta borradores inactivos)."""
    require_admin(current_user)
    actor_email = str(current_user.get("email") or "").strip()
    if not actor_email:
        raise HTTPException(status_code=403, detail="Identidad SQL requerida")

    raw_empresas = payload.get("empresas_ids") if isinstance(payload, dict) else None
    if not isinstance(raw_empresas, list):
        raise HTTPException(status_code=400, detail="empresas_ids debe ser una lista de enteros")
    empresas_ids: List[int] = []
    seen_emp: set[int] = set()
    for item in raw_empresas:
        try:
            eid = int(item)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="empresas_ids contiene valores inválidos")
        if eid > 0 and eid not in seen_emp:
            seen_emp.add(eid)
            empresas_ids.append(eid)

    conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10)
    try:
        cur = conn.cursor(as_dict=True)
        cur.execute("""
            SELECT TOP 1 UsuarioID
            FROM dbo.Usuario_Catalogo
            WHERE LOWER(Email) = LOWER(%s) AND Activo = 1
        """, (actor_email,))
        actor_row = cur.fetchone()
        if not actor_row:
            raise HTTPException(status_code=403, detail="Actor SQL no autorizado")
        actor_id = int(actor_row["UsuarioID"])

        cur.execute("""
            SELECT TOP 1 UsuarioID, CAST(PublicUUID AS NVARCHAR(36)) AS PublicUUID,
                         Email, ISNULL(Activo, 0) AS Activo, ISNULL(Bloqueado, 0) AS Bloqueado
            FROM dbo.Usuario_Catalogo WITH (UPDLOCK, HOLDLOCK)
            WHERE UsuarioID = TRY_CONVERT(INT, %s)
               OR LOWER(CAST(PublicUUID AS NVARCHAR(36))) = LOWER(%s)
        """, (user_id, user_id))
        target = cur.fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="Usuario no encontrado")
        target_id = int(target["UsuarioID"])

        cur.execute("""
            SELECT TOP 1 1 AS Autorizado
            FROM dbo.Usuario_RolesAsignacion ra
            JOIN dbo.Usuario_Roles r ON r.RolID = ra.RolID
            WHERE ra.UsuarioID = %s AND ra.Activo = 1 AND r.Activo = 1
              AND r.CodigoRol IN ('SUPERADMIN', 'SUPERADMINISTRADOR')
        """, (actor_id,))
        actor_global = bool(cur.fetchone())

        if not actor_global:
            if actor_id == target_id:
                raise HTTPException(status_code=403, detail="Anti-escalamiento RBAC: no puede modificar sus propias empresas")
            cur.execute("""
                SELECT TOP 1 1 AS Protegido
                FROM dbo.Usuario_RolesAsignacion ra
                JOIN dbo.Usuario_Roles r ON r.RolID = ra.RolID
                WHERE ra.UsuarioID = %s AND ra.Activo = 1 AND r.Activo = 1
                  AND r.CodigoRol IN ('SUPERADMIN', 'SUPERADMINISTRADOR')
            """, (target_id,))
            if cur.fetchone():
                raise HTTPException(status_code=403, detail="Usuario de autoridad superior")
            cur.execute("""
                SELECT DISTINCT EmpresaID
                FROM (
                    SELECT EmpresaID FROM dbo.Usuario_EmpresasAsignacion
                    WHERE UsuarioID = %s AND ISNULL(Activo, 1) = 1 AND EmpresaID IS NOT NULL
                    UNION
                    SELECT EmpresaID FROM dbo.Usuario_RolesContexto
                    WHERE UsuarioID = %s AND ISNULL(Activo, 1) = 1 AND EmpresaID IS NOT NULL
                ) e
            """, (actor_id, actor_id))
            actor_emps = {int(r["EmpresaID"]) for r in (cur.fetchall() or []) if r.get("EmpresaID") is not None}
            out_scope = [eid for eid in empresas_ids if eid not in actor_emps]
            if out_scope:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "message": "Anti-escalamiento RBAC: empresa fuera del alcance autorizado del actor",
                        "unauthorized_empresas": out_scope,
                    },
                )

        invalid_emps: List[int] = []
        for eid in empresas_ids:
            cur.execute("""
                SELECT TOP 1 EmpresaID
                FROM dbo.Sistema_Empresas
                WHERE EmpresaID = %s AND ISNULL(Activo, 1) = 1
            """, (eid,))
            if not cur.fetchone():
                invalid_emps.append(eid)
        if invalid_emps:
            raise HTTPException(
                status_code=400,
                detail={
                    "message": "Una o más empresas no existen o están inactivas",
                    "invalid_empresas": invalid_emps,
                },
            )

        cur.execute("""
            UPDATE dbo.Usuario_EmpresasAsignacion
            SET Activo = 0, UpdatedAt = GETDATE(), UpdatedBy = %s
            WHERE UsuarioID = %s AND ISNULL(Activo, 1) = 1
        """, (actor_id, target_id))

        for idx, eid in enumerate(empresas_ids):
            cur.execute("""
                INSERT INTO dbo.Usuario_EmpresasAsignacion
                (UsuarioID, EmpresaID, EsPrincipal, FechaInicio, Activo, CreatedAt, CreatedBy)
                VALUES (%s, %s, %s, GETDATE(), 1, GETDATE(), %s)
            """, (target_id, eid, 1 if idx == 0 else 0, actor_id))

        from modules.auth.service import evaluate_user_activation_readiness
        readiness = evaluate_user_activation_readiness(cur, target_id, target_row=target)
        conn.commit()
        return {
            "success": True,
            "usuario_id": target_id,
            "empresas_ids": empresas_ids,
            "activation_readiness": readiness,
        }
    except HTTPException:
        conn.rollback()
        raise
    except Exception:
        conn.rollback()
        logging.exception("[ADMIN_SQL] Error actualizando Usuario_EmpresasAsignacion")
        raise HTTPException(status_code=500, detail="Error transaccional al actualizar empresas del usuario")
    finally:
        conn.close()


@router.get("/roles")
async def get_roles(current_user: dict = Depends(get_current_user)):
    """
    Lista todos los roles del sistema desde EDARSAHUB SQL.
    """
    require_admin(current_user)

    roles = execute_query("""
    SELECT
        CAST(RolID AS NVARCHAR(100)) AS id,
        RolID,
        CodigoRol AS codigo,
        NombreRol AS name,
        NombreRol AS nombre,
        Descripcion AS descripcion,
        ISNULL(EsRolSistema, 0) AS es_sistema,
        ISNULL(Activo, 1) AS activo,
        NivelJerarquia AS nivel
    FROM Usuario_Roles
    WHERE ISNULL(Activo, 1) = 1
    ORDER BY NivelJerarquia, NombreRol
    """)

    # Obtener permisos por rol
    permisos = execute_query("""
    SELECT
        prm.RolID,
        prm.AccionID,
        m.ModuloID,
        CAST(m.ModuloID AS NVARCHAR(100)) AS modulo_id,
        m.CodigoModulo AS codigo,
        m.NombreModulo AS nombre,
        a.CodigoAccion AS accion,
        prm.Permitido
    FROM Usuario_PermisosRolModulo prm
    LEFT JOIN Usuario_Modulos m ON m.ModuloID = prm.ModuloID
    LEFT JOIN Usuario_Acciones a ON a.AccionID = prm.AccionID
    WHERE ISNULL(prm.Activo, 1) = 1
      AND ISNULL(prm.Permitido, 1) = 1
    """)

    # RBAC canonico: preservar la granularidad ModuloID + AccionID.
    # Usuario_PermisosRolModulo es la fuente unica de asignaciones del rol.
    pmap = {}
    for p in permisos:
        rid = p.get("RolID")
        modulo_id = p.get("modulo_id")
        accion_id = p.get("AccionID")
        accion_codigo = p.get("accion")

        if rid is None or modulo_id is None or accion_id is None:
            continue

        key = (str(modulo_id), int(accion_id))
        pmap.setdefault(rid, {})[key] = {
            "modulo_id": str(modulo_id),
            "accion_id": int(accion_id),
            "accion_codigo": accion_codigo,
        }

    # Orden determinista para evitar cambios espurios en frontend/tests.
    for r in roles:
        permisos_rol = list(pmap.get(r.get("RolID"), {}).values())
        r["permisos"] = sorted(
            permisos_rol,
            key=lambda p: (
                int(p["modulo_id"]) if str(p["modulo_id"]).isdigit() else str(p["modulo_id"]),
                int(p["accion_id"]),
            ),
        )

    return roles


@router.get("/roles/modulos")
async def get_modulos(current_user: dict = Depends(get_current_user)):
    """
    Lista todos los módulos del sistema desde EDARSAHUB SQL.
    Devuelve jerarquía RBAC para que la UI trate MODULO como grupo y SUBMODULO como permiso.
    """
    require_admin(current_user)

    rows = execute_query("""
      SELECT
          CAST(m.ModuloID AS NVARCHAR(100)) AS id,
          m.ModuloID,
          CAST(m.ModuloPadreID AS NVARCHAR(100)) AS modulo_padre_id,
          m.ModuloPadreID,
          p.CodigoModulo AS padre_codigo,
          p.NombreModulo AS padre_nombre,
          m.CodigoModulo AS codigo,
          m.NombreModulo AS name,
          m.NombreModulo AS nombre,
          m.Descripcion AS descripcion,
          m.TipoModulo AS tipo_modulo,
          m.TipoModulo,
          m.Ruta AS ruta,
          m.Icono AS icono,
          m.OrdenMenu AS orden,
          ISNULL(m.EsVisibleMenu, 1) AS visible,
          ISNULL(m.Activo, 1) AS activo,
          (
              SELECT
                  a.AccionID AS accion_id,
                  a.CodigoAccion AS accion_codigo,
                  a.NombreAccion AS accion_nombre
              FROM dbo.Usuario_Acciones a
              WHERE ISNULL(a.Activo, 1) = 1
                AND EXISTS (
                    SELECT 1
                    FROM dbo.Usuario_PermisosRolModulo prm
                    WHERE prm.ModuloID = m.ModuloID
                      AND prm.AccionID = a.AccionID
                      AND ISNULL(prm.Permitido, 1) = 1
                      AND ISNULL(prm.Activo, 1) = 1
                )
              ORDER BY a.AccionID
              FOR JSON PATH
          ) AS acciones_json,
          CASE
              WHEN EXISTS (
                  SELECT 1
                  FROM dbo.Usuario_Modulos h
                  WHERE h.ModuloPadreID = m.ModuloID
                    AND ISNULL(h.Activo, 1) = 1
              ) THEN 1 ELSE 0
          END AS tiene_hijos,
          CASE
              WHEN EXISTS (
                  SELECT 1
                  FROM dbo.Sistema_Modulos sm
                  INNER JOIN dbo.Sistema_ModulosMenus smm
                      ON smm.ModuloID = sm.ModuloID
                  WHERE ISNULL(sm.Activo, 1) = 1
                    AND ISNULL(smm.Activo, 1) = 1
                    AND LOWER(LTRIM(RTRIM(smm.RequierePermiso))) = LOWER(LTRIM(RTRIM(m.CodigoModulo)))
              ) THEN 1 ELSE 0
          END AS tiene_permiso_menu_propio
      FROM dbo.Usuario_Modulos m
      LEFT JOIN dbo.Usuario_Modulos p
          ON p.ModuloID = m.ModuloPadreID
      WHERE ISNULL(m.Activo, 1) = 1
      ORDER BY
          COALESCE(p.OrdenMenu, m.OrdenMenu),
          CASE WHEN m.ModuloPadreID IS NULL THEN 0 ELSE 1 END,
          m.OrdenMenu,
          m.NombreModulo
      """)

    for row in rows:
        raw_actions = row.pop("acciones_json", None)
        if not raw_actions:
            row["acciones"] = []
            continue

        try:
            parsed_actions = json.loads(raw_actions)
        except (TypeError, ValueError, json.JSONDecodeError):
            parsed_actions = []

        row["acciones"] = [
            {
                "accion_id": int(action["accion_id"]),
                "accion_codigo": str(action["accion_codigo"]),
                "accion_nombre": str(action["accion_nombre"]),
            }
            for action in parsed_actions
            if action.get("accion_id") is not None
            and action.get("accion_codigo") is not None
        ]

    return rows


@router.get("/servers")
async def get_servers(current_user: dict = Depends(get_current_user)):
    """
    Lista todos los servidores configurados desde EDARSAHUB SQL.
    """
    require_admin(current_user)

    return execute_query("""
    SELECT
        CAST(id AS NVARCHAR(100)) AS id,
        nombre AS name,
        nombre,
        system_type,
        tipo_conexion,
        host,
        port,
        database_name,
        EmpresaID,
        ISNULL(activo, 1) AS activo
    FROM Servidores_Conexiones
    WHERE ISNULL(activo, 1) = 1
    ORDER BY nombre
    """)



@router.get("/usuarios-asignables")
async def get_usuarios_asignables(current_user: dict = Depends(get_current_user)):
    """
    Lista usuarios asignables para permisos de catálogos desde EDARSAHUB SQL.
    Usa Sistema_CatalogosPermisos como fuente canónica de permisos por catálogo.
    """
    require_admin(current_user)

    conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10)
    cur = conn.cursor(as_dict=True)
    try:
        cur.execute("""
            SELECT
                CAST(u.UsuarioID AS NVARCHAR(100)) AS id,
                u.UsuarioID AS usuario_id,
                ISNULL(NULLIF(LTRIM(RTRIM(u.NombreCompleto)), ''), u.Email) AS name,
                u.Email AS email,
                ISNULL(rol.NombreRol, 'Sin rol') AS role,
                CAST(ISNULL(f.PuedeSolicitar, 0) AS bit) AS puede_solicitar,
                CAST(ISNULL(f.PuedeAutorizar, 0) AS bit) AS puede_autorizar,
                CAST(ISNULL(f.PuedeLiberar, 0) AS bit) AS puede_liberar,
                pc.permisos_catalogos_csv
            FROM dbo.Usuario_Catalogo u
            OUTER APPLY (
                SELECT TOP 1 r.NombreRol
                FROM dbo.Usuario_RolesAsignacion ura
                INNER JOIN dbo.Usuario_Roles r
                    ON r.RolID = ura.RolID
                WHERE ura.UsuarioID = u.UsuarioID
                  AND ISNULL(ura.Activo, 1) = 1
                ORDER BY ISNULL(r.EsRolSistema, 0) DESC, r.NombreRol
            ) rol
            LEFT JOIN dbo.Usuario_PermisosCatalogosFlujo f
                ON f.UsuarioID = u.UsuarioID
               AND ISNULL(f.Activo, 1) = 1
            OUTER APPLY (
                SELECT STUFF((
                    SELECT '|' + p.CodigoCatalogo
                    FROM dbo.Sistema_CatalogosPermisos p
                    WHERE p.UsuarioID = u.UsuarioID
                      AND ISNULL(p.Activo, 1) = 1
                      AND ISNULL(p.PuedeVer, 0) = 1
                    ORDER BY p.CodigoCatalogo
                    FOR XML PATH(''), TYPE
                ).value('.', 'nvarchar(max)'), 1, 1, '') AS permisos_catalogos_csv
            ) pc
            WHERE ISNULL(u.Activo, 1) = 1
            ORDER BY ISNULL(NULLIF(LTRIM(RTRIM(u.NombreCompleto)), ''), u.Email)
        """)

        result = []
        for row in cur.fetchall():
            csv = row.pop("permisos_catalogos_csv", None)
            row["permisos_catalogos"] = [
                item.strip()
                for item in str(csv or "").split("|")
                if item and item.strip()
            ]
            result.append(row)

        return result
    finally:
        conn.close()

@router.get("/catalogos-disponibles")
async def get_catalogos_disponibles(current_user: dict = Depends(get_current_user)):
    """
    Lista catálogos funcionales desde fuentes canónicas SQL.
    No usa Usuario_Modulos porque esa tabla pertenece a RBAC/menú.
    """
    require_admin(current_user)

    return execute_query("""
        WITH CatalogosCanonicos AS (
            SELECT
                LTRIM(RTRIM(CodigoCatalogo)) AS CodigoCatalogo,
                NULLIF(LTRIM(RTRIM(NombreCatalogo)), '') AS NombreCatalogo,
                NULLIF(LTRIM(RTRIM(Descripcion)), '') AS Descripcion,
                TipoConfiguracion,
                ConfigJSON
            FROM dbo.Sistema_CatalogosConfig
            WHERE ISNULL(Activo, 1) = 1
              AND NULLIF(LTRIM(RTRIM(CodigoCatalogo)), '') IS NOT NULL
        )
        SELECT
            CodigoCatalogo AS id,
            CodigoCatalogo AS codigo,
            COALESCE(MAX(NombreCatalogo), CodigoCatalogo) AS name,
            COALESCE(MAX(NombreCatalogo), CodigoCatalogo) AS nombre,
            MAX(Descripcion) AS descripcion,
            'Catálogos Workflow' AS modulo,
            'CATALOGOS_WORKFLOW' AS tipo_configuracion,
            COALESCE(
                MAX(CASE
                    WHEN ISJSON(ConfigJSON) = 1
                    THEN TRY_CONVERT(INT, JSON_VALUE(ConfigJSON, '$.niveles_aprobacion'))
                    ELSE NULL
                END),
                1
            ) AS niveles_aprobacion
        FROM CatalogosCanonicos
        GROUP BY CodigoCatalogo
        ORDER BY nombre
    """)


@router.post("/permisos-catalogos")
async def save_permisos_catalogos(payload: dict, current_user: dict = Depends(get_current_user), _rbac_admin: dict = Depends(require_explicit_permission("RBAC_ADMIN"))):
    """
    Guarda permisos de catálogos en fuentes canónicas SQL.
    - Usuario_PermisosCatalogosFlujo: flags globales del flujo.
    - Sistema_CatalogosPermisos: permisos por CodigoCatalogo.
    """
    require_admin(current_user)

    raw_user_id = str(payload.get("user_id") or payload.get("usuario_id") or "").strip()
    if not raw_user_id:
        raise HTTPException(status_code=400, detail="user_id requerido")

    catalogos = payload.get("catalogos_permitidos") or []
    if not isinstance(catalogos, list):
        raise HTTPException(status_code=400, detail="catalogos_permitidos debe ser lista")

    puede_solicitar = 1 if payload.get("puede_solicitar") else 0
    puede_autorizar = 1 if payload.get("puede_autorizar") else 0
    puede_liberar = 1 if payload.get("puede_liberar") else 0
    puede_aprobar = 1 if (puede_autorizar or puede_liberar) else 0
    actor = current_user.get("email") or current_user.get("username") or "admin-sql"

    conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10)
    cur = conn.cursor(as_dict=True)

    try:
        cur.execute("""
            SELECT TOP 1 UsuarioID
            FROM dbo.Usuario_Catalogo
            WHERE UsuarioID = TRY_CONVERT(INT, %s)
               OR LOWER(CAST(PublicUUID AS NVARCHAR(36))) = LOWER(%s)
               OR LOWER(ISNULL(MongoLegacyID, '')) = LOWER(%s)
        """, (raw_user_id, raw_user_id, raw_user_id))

        usuario = cur.fetchone()
        if not usuario:
            raise HTTPException(status_code=404, detail="Usuario no encontrado")

        usuario_id = usuario["UsuarioID"]

        # FAIL CLOSED: los registros escritos abajo tienen EmpresaID NULL
        # (alcance global). No se permite a un administrador de alcance
        # limitado crear o modificar concesiones globales.
        actor_email = str(current_user.get("email") or "").strip()
        if not actor_email:
            raise HTTPException(status_code=403, detail="Identidad SQL del actor requerida")

        cur.execute("""
            SELECT TOP 1 1 AS Autorizado
            FROM dbo.Usuario_Catalogo actor
            INNER JOIN dbo.Usuario_RolesAsignacion ra
                ON ra.UsuarioID = actor.UsuarioID AND ra.Activo = 1
            INNER JOIN dbo.Usuario_Roles rol
                ON rol.RolID = ra.RolID AND rol.Activo = 1
            WHERE actor.Activo = 1
              AND LOWER(actor.Email) = LOWER(%s)
              AND rol.CodigoRol IN ('SUPERADMIN', 'SUPERADMINISTRADOR')
        """, (actor_email,))
        if not cur.fetchone():
            raise HTTPException(
                status_code=403,
                detail="Permisos globales de catálogos requieren SUPERADMIN SQL",
            )

        cur.execute("""
            UPDATE dbo.Usuario_PermisosCatalogosFlujo
            SET PuedeSolicitar = %s,
                PuedeAutorizar = %s,
                PuedeLiberar = %s,
                Activo = 1,
                FechaModificacion = SYSUTCDATETIME(),
                ModifiedBy = %s
            WHERE UsuarioID = %s
        """, (puede_solicitar, puede_autorizar, puede_liberar, actor, usuario_id))

        if cur.rowcount == 0:
            cur.execute("""
                INSERT INTO dbo.Usuario_PermisosCatalogosFlujo
                (UsuarioID, PuedeSolicitar, PuedeAutorizar, PuedeLiberar, Activo, CreatedBy)
                VALUES (%s, %s, %s, %s, 1, %s)
            """, (usuario_id, puede_solicitar, puede_autorizar, puede_liberar, actor))

        cur.execute("""
            UPDATE dbo.Sistema_CatalogosPermisos
            SET PuedeVer = 0,
                PuedeCrear = 0,
                PuedeEditar = 0,
                PuedeEliminar = 0,
                PuedeAprobar = 0,
                Activo = 0,
                UpdatedAt = SYSUTCDATETIME(),
                UpdatedBy = %s
            WHERE UsuarioID = %s
              AND RolID IS NULL
              AND EmpresaID IS NULL
              AND UnidadNegocioID IS NULL
              AND SucursalID IS NULL
        """, (actor, usuario_id))

        guardados = []

        for raw in catalogos:
            codigo = str(raw or "").strip().upper()
            if not codigo:
                continue

            cur.execute("""
                SELECT TOP 1
                    LTRIM(RTRIM(CodigoCatalogo)) AS CodigoCatalogo
                FROM dbo.Sistema_CatalogosConfig
                WHERE ISNULL(Activo, 1) = 1
                  AND UPPER(LTRIM(RTRIM(CodigoCatalogo))) = %s
            """, (codigo,))

            row = cur.fetchone()
            if not row:
                continue

            codigo_catalogo = row["CodigoCatalogo"]
            guardados.append(codigo_catalogo)

            cur.execute("""
                UPDATE dbo.Sistema_CatalogosPermisos
                SET PuedeVer = 1,
                    PuedeCrear = %s,
                    PuedeEditar = 0,
                    PuedeEliminar = 0,
                    PuedeAprobar = %s,
                    Activo = 1,
                    UpdatedAt = SYSUTCDATETIME(),
                    UpdatedBy = %s
                WHERE CodigoCatalogo = %s
                  AND UsuarioID = %s
                  AND RolID IS NULL
                  AND EmpresaID IS NULL
                  AND UnidadNegocioID IS NULL
                  AND SucursalID IS NULL
            """, (puede_solicitar, puede_aprobar, actor, codigo_catalogo, usuario_id))

            if cur.rowcount == 0:
                cur.execute("""
                    INSERT INTO dbo.Sistema_CatalogosPermisos
                    (
                        CodigoCatalogo,
                        UsuarioID,
                        RolID,
                        PuedeVer,
                        PuedeCrear,
                        PuedeEditar,
                        PuedeEliminar,
                        PuedeAprobar,
                        EmpresaID,
                        UnidadNegocioID,
                        SucursalID,
                        Activo,
                        CreatedAt,
                        CreatedBy
                    )
                    VALUES
                    (
                        %s, %s, NULL,
                        1, %s, 0, 0, %s,
                        NULL, NULL, NULL,
                        1, SYSUTCDATETIME(), %s
                    )
                """, (codigo_catalogo, usuario_id, puede_solicitar, puede_aprobar, actor))

        conn.commit()

        return {
            "success": True,
            "source": "EDARSAHUB_SQL_CANONICAL",
            "message": "Permisos guardados correctamente",
            "usuario_id": usuario_id,
            "catalogos_guardados": guardados,
            "puede_solicitar": bool(puede_solicitar),
            "puede_autorizar": bool(puede_autorizar),
            "puede_liberar": bool(puede_liberar),
        }

    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=f"Error guardando permisos de catálogos")
    finally:
        conn.close()

@router.put("/roles/{role_id}")
async def update_role_sql(role_id: str, role_data: dict, current_user: dict = Depends(get_current_user), _rbac_admin: dict = Depends(require_explicit_permission("RBAC_ADMIN"))):
    """
    Actualiza rol y permisos en EDARSAHUB SQL.
    Fuente única: Usuario_Roles + Usuario_PermisosRolModulo.
    """
    require_admin(current_user)
    _require_global_role_admin(current_user)

    nombre = role_data.get("nombre")
    descripcion = role_data.get("descripcion")
    permisos = role_data.get("permisos", [])

    conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10)
    cur = conn.cursor(as_dict=True)
    try:
        cur.execute("""
            SELECT RolID, EsRolSistema
            FROM dbo.Usuario_Roles
            WHERE RolID = %s AND Activo = 1
        """, (role_id,))
        rol = cur.fetchone()
        if not rol:
            raise HTTPException(status_code=404, detail="Rol no encontrado")

        rol_id_sql = rol["RolID"]

        if descripcion is not None:
            cur.execute("""
                UPDATE dbo.Usuario_Roles
                SET Descripcion = %s, FechaModificacion = GETDATE()
                WHERE RolID = %s
            """, (descripcion, rol_id_sql))

        if nombre and not rol.get("EsRolSistema"):
            cur.execute("""
                UPDATE dbo.Usuario_Roles
                SET NombreRol = %s, CodigoRol = UPPER(REPLACE(%s, ' ', '_')), FechaModificacion = GETDATE()
                WHERE RolID = %s
            """, (nombre, nombre, rol_id_sql))

        if isinstance(permisos, list):
            cur.execute("""
                UPDATE dbo.Usuario_PermisosRolModulo
                SET Activo = 0, Permitido = 0, FechaModificacion = GETDATE(), ModifiedBy = 'admin-sql'
                WHERE RolID = %s
            """, (rol_id_sql,))

            for p in permisos:
                modulo_id = None
                accion_id = None

                if isinstance(p, dict):
                    modulo_id = p.get("modulo_id") or p.get("ModuloID") or p.get("id")
                    accion_id = p.get("accion_id") or p.get("AccionID")
                    accion_codigo = p.get("accion_codigo") or p.get("accion") or "VER"
                else:
                    modulo_id = p
                    accion_codigo = "VER"

                if accion_id is None:
                    cur.execute("""
                        SELECT AccionID
                        FROM dbo.Usuario_Acciones
                        WHERE CodigoAccion = %s AND Activo = 1
                    """, (str(accion_codigo).upper(),))
                    acc = cur.fetchone()
                    if not acc:
                        continue
                    accion_id = acc["AccionID"]

                cur.execute("""
                    SELECT ModuloID
                    FROM dbo.Usuario_Modulos
                    WHERE ModuloID = TRY_CONVERT(INT, %s) AND Activo = 1
                """, (str(modulo_id),))
                mod = cur.fetchone()
                if not mod:
                    continue

                cur.execute("""
                    UPDATE dbo.Usuario_PermisosRolModulo
                    SET Activo = 1, Permitido = 1, FechaModificacion = GETDATE(), ModifiedBy = 'admin-sql'
                    WHERE RolID = %s AND ModuloID = %s AND AccionID = %s
                """, (rol_id_sql, mod["ModuloID"], accion_id))

                if cur.rowcount == 0:
                    cur.execute("""
                        INSERT INTO dbo.Usuario_PermisosRolModulo
                        (RolID, ModuloID, AccionID, Permitido, RestriccionPropietario,
                         RestriccionSucursal, RequiereAutorizacion, Activo, FechaAlta, CreatedBy)
                        VALUES (%s, %s, %s, 1, 0, 0, 0, 1, GETDATE(), 'admin-sql')
                    """, (rol_id_sql, mod["ModuloID"], accion_id))

        conn.commit()
        return {"ok": True, "message": "Rol y permisos actualizados", "rol_id": rol_id_sql}

    except HTTPException:
        conn.rollback()
        raise
    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=f"Error guardando permisos del rol")
    finally:
        conn.close()


def _require_global_role_admin(current_user: dict) -> None:
    """Fail closed: Usuario_Roles/Usuario_PermisosRolModulo are global tables.

    RBAC_ADMIN is separately enforced by each route's dependency.
    Scoped ADMIN must use a future company-scoped assignment endpoint.
    """
    actor_email = str(current_user.get("email") or "").strip()
    if not actor_email:
        raise HTTPException(status_code=403, detail="Identidad SQL del actor requerida")
    conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10)
    try:
        cur = conn.cursor(as_dict=True)
        cur.execute("""
            SELECT TOP 1 1 AS Autorizado
            FROM dbo.Usuario_Catalogo actor
            JOIN dbo.Usuario_RolesAsignacion ra
              ON ra.UsuarioID = actor.UsuarioID AND ra.Activo = 1
            JOIN dbo.Usuario_Roles rol
              ON rol.RolID = ra.RolID AND rol.Activo = 1
            WHERE actor.Activo = 1
              AND LOWER(actor.Email) = LOWER(%s)
              AND rol.CodigoRol IN ('SUPERADMIN', 'SUPERADMINISTRADOR')
        """, (actor_email,))
        if not cur.fetchone():
            raise HTTPException(
                status_code=403,
                detail="Mutaciones de roles globales requieren SUPERADMIN SQL",
            )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=503, detail="No se pudo validar autoridad SQL")
    finally:
        conn.close()


@router.post("/roles")
async def create_role_sql(role_data: dict, current_user: dict = Depends(get_current_user), _rbac_admin: dict = Depends(require_explicit_permission("RBAC_ADMIN"))):
    require_admin(current_user)
    _require_global_role_admin(current_user)

    nombre = role_data.get("nombre")
    descripcion = role_data.get("descripcion") or nombre or ""
    if not nombre:
        raise HTTPException(status_code=400, detail="Nombre requerido")

    conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=10)
    cur = conn.cursor(as_dict=True)
    try:
        codigo = nombre.upper().replace(" ", "_")
        cur.execute("""
            INSERT INTO dbo.Usuario_Roles
            (CodigoRol, NombreRol, Descripcion, EsRolSistema, Activo, FechaAlta, NivelJerarquia)
            VALUES (%s, %s, %s, 0, 1, GETDATE(), 0)
        """, (codigo, nombre, descripcion))

        cur.execute("SELECT SCOPE_IDENTITY() AS RolID")
        rol_id = int(cur.fetchone()["RolID"])
        conn.commit()
        return await update_role_sql(str(rol_id), role_data, current_user)

    except Exception as e:
        conn.rollback()
        raise HTTPException(status_code=500, detail=f"Error creando rol")
    finally:
        conn.close()


@router.delete("/roles/{role_id}")
async def delete_role_sql(role_id: str, current_user: dict = Depends(get_current_user), _rbac_admin: dict = Depends(require_explicit_permission("RBAC_ADMIN"))):
    require_admin(current_user)
    _require_global_role_admin(current_user)
    execute_write("""
        UPDATE dbo.Usuario_Roles
        SET Activo = 0, FechaModificacion = GETDATE()
        WHERE RolID = %s AND ISNULL(EsRolSistema, 0) = 0
    """, (role_id,))
    return {"ok": True, "message": "Rol desactivado"}

