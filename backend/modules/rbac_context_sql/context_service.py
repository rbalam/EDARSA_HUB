from typing import Any, Dict, List, Optional
from collections.abc import Mapping
from uuid import UUID
from core.sql_first.db import get_sql_connection
from core.auth.sql_user_identity import resolve_sql_usuario_id


def _context_row(cursor: Any, row: Any, *, allow_mapping: bool = False) -> Dict[str, Any]:
    if allow_mapping and isinstance(row, Mapping):
        return dict(row)
    return dict(zip([column[0] for column in cursor.description], row))


def _positive_sql_id(value: Any, error: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise PermissionError(error)
    return value


def _canonical_unit(value: Any) -> str:
    if not isinstance(value, (str, UUID)):
        raise PermissionError("CANONICAL_UNIDAD_ID_REQUIRED")
    try:
        unit = UUID(str(value).strip())
    except (ValueError, TypeError, AttributeError) as exc:
        raise PermissionError("CANONICAL_UNIDAD_ID_REQUIRED") from exc
    if unit.int == 0:
        raise PermissionError("CANONICAL_UNIDAD_ID_REQUIRED")
    return str(unit)


def _same_unit(value: Any, expected: str) -> bool:
    try:
        return _canonical_unit(value) == expected
    except PermissionError:
        return False


def _sql_bit_is(value: Any, expected: int) -> bool:
    return type(value) in (bool, int) and value == expected


def _exact_scope(row: Mapping, empresa_id: int, unit: str, sucursal_id: int) -> bool:
    return (
        type(row.get("EmpresaID")) is int
        and row["EmpresaID"] == empresa_id
        and _same_unit(row.get("UnidadNegocioID"), unit)
        and type(row.get("SucursalID")) is int
        and row["SucursalID"] == sucursal_id
    )


def _active_transaction(cursor: Any) -> tuple[int, int]:
    """Read only caller-session metadata; never begin, end, or change a transaction."""
    if cursor is None or any(
        not callable(getattr(cursor, method, None))
        for method in ("execute", "fetchone", "fetchall")
    ):
        raise PermissionError("TRANSACTION_CURSOR_REQUIRED")
    cursor.execute(
        "SELECT @@TRANCOUNT AS TransactionCount, "
        "XACT_STATE() AS TransactionState, @@SPID AS SessionID"
    )
    row = cursor.fetchone()
    if row is None:
        raise PermissionError("ACTIVE_SQL_TRANSACTION_REQUIRED")
    state = _context_row(cursor, row, allow_mapping=True)
    count = state.get("TransactionCount")
    status = state.get("TransactionState")
    session = state.get("SessionID")
    if (
        type(count) is not int or count <= 0
        or type(status) is not int or status != 1
        or type(session) is not int or session <= 0
    ):
        raise PermissionError("ACTIVE_SQL_TRANSACTION_REQUIRED")
    return session, count


def _verify_active_transaction(cursor: Any, expected: tuple[int, int]) -> None:
    if _active_transaction(cursor) != expected:
        raise PermissionError("CALLER_TRANSACTION_CONTEXT_CHANGED")


class RBACContextService:
    def get_user_context(
        self,
        current_user: Any,
        unidad_negocio_id: Optional[str] = None,
        empresa_id: Optional[int] = None,
        sucursal_id: Optional[int] = None,
        raise_on_forbidden: bool = False,
        raise_on_infra_error: bool = False,
    ) -> Optional[Dict[str, Any]]:
        usuario_id = resolve_sql_usuario_id(current_user)
        if not usuario_id:
            return None

        try:
            with get_sql_connection() as conn:
                cur = conn.cursor()
                return self._resolve_user_context_with_cursor(
                    cur,
                    usuario_id,
                    current_user,
                    unidad_negocio_id=unidad_negocio_id,
                    empresa_id=empresa_id,
                    sucursal_id=sucursal_id,
                    raise_on_forbidden=raise_on_forbidden,
                )
        except PermissionError:
            raise
        except Exception:
            if raise_on_infra_error:
                raise
            return None

    def _resolve_user_context_with_cursor(
        self,
        cur: Any,
        usuario_id: int,
        current_user: Any,
        *,
        unidad_negocio_id: Optional[str] = None,
        empresa_id: Optional[int] = None,
        sucursal_id: Optional[int] = None,
        raise_on_forbidden: bool = False,
        transactional_cursor: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Share existing SQL queries; legacy behavior and transaction ownership stay with callers."""
        def execute_context_query(sql: str, params: Any) -> None:
            if transactional_cursor:
                for alias in ("r", "u", "um", "ua"):
                    sql = sql.replace(f"ISNULL({alias}.Activo, 1) = 1", f"{alias}.Activo = 1")
            cur.execute(sql, params)

        # 1. Identidad SQL canónica en dbo.Usuario_Catalogo (fail-closed si inactivo, NULL o inexistente)
        execute_context_query("""
            SELECT TOP 1
                u.UsuarioID,
                u.PublicUUID,
                u.Email,
                u.NombreCompleto,
                u.Activo,
                u.FechaAlta,
                u.FechaModificacion
            FROM dbo.Usuario_Catalogo u
            WHERE u.UsuarioID = %s
              AND u.Activo = 1
        """, (usuario_id,))
        urow = cur.fetchone()
        if not urow:
            return None

        user_data = _context_row(cur, urow, allow_mapping=transactional_cursor)
        if not _sql_bit_is(user_data.get("Activo"), 1):
            return None

        canonical_uid = int(user_data.get("UsuarioID") or usuario_id)
        canonical_puuid = (
            str(user_data["PublicUUID"])
            if user_data.get("PublicUUID")
            else (
                current_user.get("public_uuid") or current_user.get("PublicUUID")
                if isinstance(current_user, dict)
                else None
            )
        )
        user_data["usuario_id"] = canonical_uid
        user_data["public_uuid"] = canonical_puuid

        # 2. Alcance contextual autorizado desde dbo.Usuario_RolesContexto
        execute_context_query("""
            SELECT DISTINCT
                urc.UnidadNegocioID,
                un.nombre AS UnidadNegocioNombre,
                urc.EmpresaID,
                e.NombreEmpresa,
                urc.SucursalID,
                s.NombreSucursal
            FROM dbo.Usuario_RolesContexto urc
            INNER JOIN dbo.Usuario_Roles r
                ON urc.RolID = r.RolID AND r.Activo = 1
            LEFT JOIN dbo.Unidades_Negocio un
                ON urc.UnidadNegocioID = un.id
            LEFT JOIN dbo.Sistema_Empresas e
                ON urc.EmpresaID = e.EmpresaID
            LEFT JOIN dbo.Sistema_Sucursales s
                ON urc.SucursalID = s.SucursalID
            WHERE urc.UsuarioID = %s
              AND urc.Activo = 1
            ORDER BY un.nombre
        """, (canonical_uid,))
        unidades = [_context_row(cur, r, allow_mapping=transactional_cursor) for r in cur.fetchall()]

        # 3. Aislamiento estricto por empresa, unidad de negocio y sucursal (fail-closed, sin fallback global)
        def _matches_scope(item: Dict[str, Any]) -> bool:
            if empresa_id is not None and str(item.get("EmpresaID")) != str(empresa_id):
                return False
            if unidad_negocio_id is not None:
                if transactional_cursor:
                    if not _same_unit(item.get("UnidadNegocioID"), unidad_negocio_id):
                        return False
                else:
                    item_unit = str(item.get("UnidadNegocioID") or "").strip().lower()
                    req_unit = str(unidad_negocio_id).strip().lower()
                    if not item_unit or item_unit != req_unit:
                        return False
            if sucursal_id is not None and str(item.get("SucursalID")) != str(sucursal_id):
                return False
            return True

        if empresa_id is not None or unidad_negocio_id is not None or sucursal_id is not None:
            scoped_unidades = [u for u in unidades if _matches_scope(u)]
            if not scoped_unidades:
                if raise_on_forbidden:
                    raise PermissionError("Contexto solicitado fuera del alcance autorizado del usuario")
                return None
        else:
            scoped_unidades = unidades

        primary_scope = (
            next((u for u in scoped_unidades if u.get("UnidadNegocioID") is not None), scoped_unidades[0])
            if scoped_unidades
            else None
        )
        unidad_activa = (
            str(primary_scope["UnidadNegocioID"])
            if primary_scope and primary_scope.get("UnidadNegocioID") is not None
            else (str(unidad_negocio_id).strip() if unidad_negocio_id is not None else None)
        )
        empresa_activa = (
            int(empresa_id)
            if empresa_id is not None
            else (
                primary_scope.get("EmpresaID")
                if primary_scope
                else None
            )
        )
        sucursal_activa = (
            int(sucursal_id)
            if sucursal_id is not None
            else (
                primary_scope.get("SucursalID")
                if primary_scope
                else None
            )
        )

        if not scoped_unidades:
            return {
                "usuario": user_data,
                "usuario_id": canonical_uid,
                "public_uuid": canonical_puuid,
                "empresa_activa": None,
                "unidad_activa": None,
                "sucursal_activa": None,
                "unidades_permitidas": [],
                "roles_contexto": [],
                "permisos_efectivos": [],
            }

        # 4. Roles contextuales activos para el alcance aislado
        execute_context_query("""
            SELECT
                urc.UsuarioRolContextoID,
                urc.UsuarioID,
                urc.RolID,
                r.CodigoRol,
                r.NombreRol,
                urc.EmpresaID,
                urc.UnidadNegocioID,
                urc.SucursalID,
                urc.EsRolPrimario,
                urc.Activo
            FROM dbo.Usuario_RolesContexto urc
            INNER JOIN dbo.Usuario_Roles r
                ON urc.RolID = r.RolID AND r.Activo = 1
            WHERE urc.UsuarioID = %s
              AND urc.Activo = 1
              AND (%s IS NULL OR LOWER(CONVERT(NVARCHAR(100), urc.UnidadNegocioID)) = LOWER(%s))
              AND (%s IS NULL OR urc.EmpresaID = %s)
              AND (%s IS NULL OR urc.SucursalID = %s)
            ORDER BY urc.EsRolPrimario DESC, r.NombreRol
        """, (
            canonical_uid,
            unidad_activa, unidad_activa,
            empresa_activa, empresa_activa,
            sucursal_activa, sucursal_activa,
        ))
        roles_contexto = [
            row
            for row in (_context_row(cur, r, allow_mapping=transactional_cursor) for r in cur.fetchall())
            if _sql_bit_is(row.get("Activo"), 1)
        ]

        if not roles_contexto:
            return {
                "usuario": user_data,
                "usuario_id": canonical_uid,
                "public_uuid": canonical_puuid,
                "empresa_activa": empresa_activa,
                "unidad_activa": unidad_activa,
                "sucursal_activa": sucursal_activa,
                "unidades_permitidas": unidades,
                "roles_contexto": [],
                "permisos_efectivos": [],
            }

        # 5. Permisos efectivos en dbo.Usuario_PermisosRolModulo (fail-closed: prm.Activo=1 AND prm.Permitido=1)
        execute_context_query("""
            SELECT
                urc.RolID,
                r.CodigoRol,
                r.NombreRol,
                urc.EmpresaID,
                urc.UnidadNegocioID,
                urc.SucursalID,
                prm.ModuloID,
                COALESCE(um.CodigoModulo, sm.Codigo) AS CodigoModulo,
                COALESCE(um.NombreModulo, sm.Nombre) AS NombreModulo,
                prm.AccionID,
                ua.CodigoAccion,
                ua.NombreAccion,
                prm.Permitido,
                prm.RestriccionPropietario,
                prm.RestriccionSucursal,
                prm.RequiereAutorizacion
            FROM dbo.Usuario_RolesContexto urc
            INNER JOIN dbo.Usuario_Roles r
                ON urc.RolID = r.RolID AND r.Activo = 1
            INNER JOIN dbo.Usuario_PermisosRolModulo prm
                ON urc.RolID = prm.RolID
               AND prm.Activo = 1
               AND prm.Permitido = 1
            LEFT JOIN dbo.Usuario_Modulos um
                ON prm.ModuloID = um.ModuloID AND um.Activo = 1
            LEFT JOIN dbo.Usuario_Acciones ua
                ON prm.AccionID = ua.AccionID AND ua.Activo = 1
            LEFT JOIN dbo.Sistema_Modulos sm
                ON prm.ModuloID = sm.ModuloID
            WHERE urc.UsuarioID = %s
              AND urc.Activo = 1
              AND (%s IS NULL OR LOWER(CONVERT(NVARCHAR(100), urc.UnidadNegocioID)) = LOWER(%s))
              AND (%s IS NULL OR urc.EmpresaID = %s)
              AND (%s IS NULL OR urc.SucursalID = %s)
            ORDER BY COALESCE(um.NombreModulo, sm.Nombre), r.NombreRol
        """, (
            canonical_uid,
            unidad_activa, unidad_activa,
            empresa_activa, empresa_activa,
            sucursal_activa, sucursal_activa,
        ))
        raw_permisos = [_context_row(cur, r, allow_mapping=transactional_cursor) for r in cur.fetchall()]
        permisos: List[Dict[str, Any]] = []
        for p in raw_permisos:
            if not _sql_bit_is(p.get("Permitido"), 1):
                continue
            cod_mod = str(p.get("CodigoModulo") or "").strip().upper()
            cod_acc = str(p.get("CodigoAccion") or "").strip().upper()
            if cod_mod and cod_acc:
                p["CodigoPermiso"] = f"{cod_mod}_{cod_acc}"
            elif cod_mod:
                p["CodigoPermiso"] = cod_mod
            permisos.append(p)

        return {
            "usuario": user_data,
            "usuario_id": canonical_uid,
            "public_uuid": canonical_puuid,
            "empresa_activa": empresa_activa,
            "unidad_activa": unidad_activa,
            "sucursal_activa": sucursal_activa,
            "unidades_permitidas": unidades,
            "roles_contexto": roles_contexto,
            "permisos_efectivos": permisos,
        }

    def _transactional_context(
        self,
        cursor: Any,
        usuario_id: int,
        *,
        empresa_id: int,
        unidad_negocio_id: Any,
        sucursal_id: int,
    ) -> tuple[Dict[str, Any], tuple[int, int]]:
        uid = _positive_sql_id(usuario_id, "CANONICAL_SQL_USER_REQUIRED")
        company = _positive_sql_id(empresa_id, "CANONICAL_EMPRESA_ID_REQUIRED")
        branch = _positive_sql_id(sucursal_id, "CANONICAL_SUCURSAL_ID_REQUIRED")
        unit = _canonical_unit(unidad_negocio_id)
        transaction = _active_transaction(cursor)
        context = self._resolve_user_context_with_cursor(
            cursor,
            uid,
            uid,
            unidad_negocio_id=unit,
            empresa_id=company,
            sucursal_id=branch,
            raise_on_forbidden=True,
            transactional_cursor=True,
        )
        if context is None:
            raise PermissionError("CANONICAL_SQL_USER_INACTIVE_OR_NOT_FOUND")
        user = context.get("usuario") or {}
        if not _sql_bit_is(user.get("Activo"), 1):
            raise PermissionError("CANONICAL_SQL_USER_INACTIVE_OR_NOT_FOUND")
        if (
            type(user.get("UsuarioID")) is not int or user["UsuarioID"] != uid
            or type(context.get("usuario_id")) is not int or context["usuario_id"] != uid
        ):
            raise PermissionError("CANONICAL_SQL_USER_MISMATCH")
        if (
            context.get("empresa_activa") != company
            or not _same_unit(context.get("unidad_activa"), unit)
            or context.get("sucursal_activa") != branch
        ):
            raise PermissionError("ENTERPRISE_SCOPE_ISOLATION_VIOLATION")
        return context, transaction

    def get_user_context_in_transaction(
        self,
        cursor: Any,
        current_user: int,
        *,
        unidad_negocio_id: Any,
        empresa_id: int,
        sucursal_id: int,
    ) -> Dict[str, Any]:
        """Read context using a canonical SQL user ID and the caller's active transaction.

        This new API accepts a SQL integer ID, never JWT claims or a user mapping.
        The caller retains exclusive use of the connection and owns its lifetime.
        """
        try:
            context, transaction = self._transactional_context(
                cursor,
                current_user,
                unidad_negocio_id=unidad_negocio_id,
                empresa_id=empresa_id,
                sucursal_id=sucursal_id,
            )
            _verify_active_transaction(cursor, transaction)
            return context
        except PermissionError:
            raise
        except Exception as exc:
            raise PermissionError("TRANSACTIONAL_RBAC_RESOLUTION_FAILED") from exc

    def require_permission_in_transaction(
        self,
        cursor: Any,
        *,
        usuario_id: int,
        empresa_id: int,
        unidad_negocio_id: Any,
        sucursal_id: int,
        permission_code: str,
    ) -> Dict[str, Any]:
        """Verify an unconditional, exact-scope SQL grant on the supplied cursor.

        Grants requiring ownership or additional approval are not usable here;
        another independently valid grant can authorize the same permission.
        Branch restriction is satisfied by the exact branch checks. Legacy
        context reads keep reporting all grants without changing their meaning.

        same_transaction means use of the caller cursor with an active,
        committable transaction observed before and after the reads. Session ID
        and nesting depth are not an immutable transaction identifier. The caller
        must not share or switch its connection concurrently during this call.
        """
        try:
            if not isinstance(permission_code, str):
                raise PermissionError("PERMISSION_CODE_REQUIRED")
            required = permission_code.strip().upper()
            if not required or "*" in required or any(char.isspace() for char in required):
                raise PermissionError("PERMISSION_CODE_INVALID")
            context, transaction = self._transactional_context(
                cursor,
                usuario_id,
                empresa_id=empresa_id,
                unidad_negocio_id=unidad_negocio_id,
                sucursal_id=sucursal_id,
            )
            unit = _canonical_unit(unidad_negocio_id)
            roles = [
                row for row in (context.get("roles_contexto") or [])
                if isinstance(row, Mapping)
                and type(row.get("UsuarioID")) is int and row["UsuarioID"] == usuario_id
                and type(row.get("RolID")) is int and row["RolID"] > 0
                and _sql_bit_is(row.get("Activo"), 1)
                and _exact_scope(row, empresa_id, unit, sucursal_id)
            ]
            if not roles:
                raise PermissionError("CONTEXTUAL_ROLE_REQUIRED")
            role_ids = {row["RolID"] for row in roles}
            matching = [
                row for row in (context.get("permisos_efectivos") or [])
                if isinstance(row, Mapping)
                and _sql_bit_is(row.get("Permitido"), 1)
                and type(row.get("RolID")) is int and row["RolID"] in role_ids
                and str(row.get("CodigoPermiso") or "").strip().upper() == required
                and _exact_scope(row, empresa_id, unit, sucursal_id)
            ]
            if not matching:
                raise PermissionError(f"TRANSACTIONAL_PERMISSION_DENIED:{required}")
            eligible = [
                row for row in matching
                if _sql_bit_is(row.get("RestriccionPropietario"), 0)
                and _sql_bit_is(row.get("RequiereAutorizacion"), 0)
                and (
                    _sql_bit_is(row.get("RestriccionSucursal"), 0)
                    or _sql_bit_is(row.get("RestriccionSucursal"), 1)
                )
            ]
            if not eligible:
                raise PermissionError("TRANSACTIONAL_PERMISSION_CONDITION_UNVERIFIED")
            _verify_active_transaction(cursor, transaction)
            return {
                "authorized": True,
                "same_transaction": True,
                "usuario_id": usuario_id,
                "public_uuid": context.get("public_uuid"),
                "empresa_id": empresa_id,
                "unidad_negocio_id": unit,
                "sucursal_id": sucursal_id,
                "permission_code": required,
                "roles_contexto": roles,
                "permisos_efectivos": eligible,
                "unidades_permitidas": context.get("unidades_permitidas") or [],
                "context": context,
            }
        except PermissionError:
            raise
        except Exception as exc:
            raise PermissionError("TRANSACTIONAL_RBAC_RESOLUTION_FAILED") from exc
