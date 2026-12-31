from contextlib import contextmanager
from contextvars import ContextVar

from core.sql_first.db import (
    _rows_to_dicts,
    fetch_all_dict,
    fetch_one_dict,
    sql_connection,
)

_DEFAULT_FETCH_ALL_DICT = fetch_all_dict
_DEFAULT_FETCH_ONE_DICT = fetch_one_dict
_ACTIVE_SQL_CONN: ContextVar = ContextVar("_rbac_sql_active_conn", default=None)


def _query_all(sql, params=None):
    """Ejecuta consulta de lectura reutilizando conexión activa cuando no hay monkeypatch."""
    if fetch_all_dict is not _DEFAULT_FETCH_ALL_DICT:
        return fetch_all_dict(sql, params)
    conn = _ACTIVE_SQL_CONN.get()
    if conn is None:
        return fetch_all_dict(sql, params)
    cur = conn.cursor()
    cur.execute(sql, params or [])
    return _rows_to_dicts(cur)


def _query_one(sql, params=None):
    """Ejecuta consulta escalar/fila única reutilizando conexión activa cuando no hay monkeypatch."""
    if fetch_one_dict is not _DEFAULT_FETCH_ONE_DICT:
        return fetch_one_dict(sql, params)
    conn = _ACTIVE_SQL_CONN.get()
    if conn is None:
        return fetch_one_dict(sql, params)
    cur = conn.cursor()
    cur.execute(sql, params or [])
    rows = _rows_to_dicts(cur)
    return rows[0] if rows else None


class RBACSQLService:
    """
    Modelo canónico:
    - Sys_Usuarios = usuarios/login
    - Usuario_Roles = catálogo canónico de roles
    - Usuario_RolesAsignacion = asignación usuario-rol
    - Usuario_EmpresasAsignacion = alcance empresa
    - Usuario_SucursalesAsignacion = alcance sucursal
    - Usuario_ServidoresAsignacion = alcance servidor

    NO usar Sys_Roles ni RBAC_* como fuente final.
    NO cachear permisos: toda consulta lee SQL vivo reutilizando conexión por request.
    """

    @staticmethod
    @contextmanager
    def shared_connection():
        """Reutiliza una sola conexión SQL viva por operación compuesta (sin caché de permisos)."""
        if (
            fetch_all_dict is not _DEFAULT_FETCH_ALL_DICT
            or fetch_one_dict is not _DEFAULT_FETCH_ONE_DICT
            or _ACTIVE_SQL_CONN.get() is not None
        ):
            yield _ACTIVE_SQL_CONN.get()
            return
        with sql_connection() as conn:
            token = _ACTIVE_SQL_CONN.set(conn)
            try:
                yield conn
            finally:
                _ACTIVE_SQL_CONN.reset(token)

    @staticmethod
    def get_roles(usuario_id):
        return _query_all("""
            SELECT
                r.CodigoRol,
                r.NombreRol,
                r.NivelJerarquia
            FROM dbo.Usuario_RolesAsignacion ura
            INNER JOIN dbo.Usuario_Roles r
                ON r.RolID = ura.RolID
            WHERE ura.UsuarioID = %s
              AND ISNULL(ura.Activo, 1) = 1
              AND ISNULL(r.Activo, 1) = 1
        """, [usuario_id])

    @staticmethod
    def get_empresas(usuario_id):
        """
        Devuelve el alcance efectivo de empresas.

        Conserva las asignaciones explicitas y agrega empresas derivadas
        exclusivamente desde el mismo scope canonico servidor/sucursal que
        resuelve unidades. No infiere por nombres, aliases ni MongoDB.

        Politica:
        - servidor con una sola unidad activa: la asignacion del servidor o
          de su sucursal puede proyectar la empresa canonica del servidor;
        - servidor compartido: exige sucursal exacta y toma la EmpresaID de
          Sistema_Sucursales;
        - relaciones incompletas no conceden empresa.
        """
        return _query_all("""
            WITH UnitBase AS (
                SELECT
                    TRY_CONVERT(
                        UNIQUEIDENTIFIER,
                        u.server_id
                    ) AS ServidorID,
                    NULLIF(
                        LTRIM(RTRIM(
                            TRY_CONVERT(
                                NVARCHAR(100),
                                u.sucursal_origen_id
                            )
                        )),
                        ''
                    ) AS SucursalOrigenID,
                    COUNT_BIG(*) OVER (
                        PARTITION BY u.server_id
                    ) AS ActiveUnitsOnServer
                FROM dbo.Unidades_Negocio AS u
                WHERE ISNULL(u.activo, 0) = 1
            ),
            ActiveUnits AS (
                SELECT
                    ub.ServidorID,
                    ub.SucursalOrigenID,
                    ub.ActiveUnitsOnServer,
                    s.EmpresaID AS ServerEmpresaID,
                    ss.EmpresaID AS BranchEmpresaID
                FROM UnitBase AS ub
                INNER JOIN dbo.Servidores_Conexiones AS s
                    ON s.id = ub.ServidorID
                   AND ISNULL(s.activo, 1) = 1
                LEFT JOIN dbo.Sistema_SucursalServidorMapeo AS sm
                    ON sm.ServidorID = s.id
                   AND ISNULL(sm.Activo, 1) = 1
                   AND ub.SucursalOrigenID IS NOT NULL
                   AND UPPER(
                        LTRIM(RTRIM(
                            ISNULL(sm.SucursalOrigenID, '')
                        ))
                   ) = UPPER(
                        LTRIM(RTRIM(
                            ub.SucursalOrigenID
                        ))
                   )
                LEFT JOIN dbo.Sistema_Sucursales AS ss
                    ON ss.SucursalID = sm.SucursalID
                   AND ISNULL(ss.Activo, 1) = 1
            ),
            ExplicitScope AS (
                SELECT
                    usa.UsuarioID,
                    usa.ServidorID,
                    CAST(NULL AS NVARCHAR(100)) AS SucursalCodigo,
                    CAST('SERVER' AS VARCHAR(10)) AS ScopeType
                FROM dbo.Usuario_ServidoresAsignacion AS usa
                WHERE usa.UsuarioID = %s
                  AND ISNULL(usa.Activo, 1) = 1

                UNION ALL

                SELECT
                    usa.UsuarioID,
                    usa.ServidorID,
                    NULLIF(
                        LTRIM(RTRIM(
                            TRY_CONVERT(
                                NVARCHAR(100),
                                usa.SucursalCodigo
                            )
                        )),
                        ''
                    ) AS SucursalCodigo,
                    CAST('BRANCH' AS VARCHAR(10)) AS ScopeType
                FROM dbo.Usuario_SucursalesAsignacion AS usa
                WHERE usa.UsuarioID = %s
                  AND ISNULL(usa.Activo, 1) = 1
            ),
            DerivedCompanies AS (
                SELECT DISTINCT
                    CASE
                        WHEN au.ActiveUnitsOnServer > 1
                            THEN au.BranchEmpresaID
                        ELSE COALESCE(
                            au.BranchEmpresaID,
                            au.ServerEmpresaID
                        )
                    END AS EmpresaID
                FROM ActiveUnits AS au
                INNER JOIN ExplicitScope AS es
                    ON es.ServidorID = au.ServidorID
                   AND (
                        au.ActiveUnitsOnServer = 1
                        OR (
                            au.ActiveUnitsOnServer > 1
                            AND es.ScopeType = 'BRANCH'
                            AND au.SucursalOrigenID IS NOT NULL
                            AND es.SucursalCodigo IS NOT NULL
                            AND UPPER(
                                LTRIM(RTRIM(
                                    au.SucursalOrigenID
                                ))
                            ) = UPPER(
                                LTRIM(RTRIM(
                                    es.SucursalCodigo
                                ))
                            )
                        )
                   )
            ),
            ExplicitCompanies AS (
                SELECT EmpresaID
                FROM dbo.Usuario_EmpresasAsignacion
                WHERE UsuarioID = %s
                  AND ISNULL(Activo, 1) = 1
            )
            SELECT DISTINCT EmpresaID
            FROM (
                SELECT EmpresaID
                FROM ExplicitCompanies

                UNION ALL

                SELECT EmpresaID
                FROM DerivedCompanies
            ) AS EffectiveCompanies
            WHERE EmpresaID IS NOT NULL
            ORDER BY EmpresaID
        """, [usuario_id, usuario_id, usuario_id])

    @staticmethod
    def get_sucursales(usuario_id):
        return _query_all("""
            SELECT
                UsuarioID,
                ServidorID,
                SucursalCodigo
            FROM dbo.Usuario_SucursalesAsignacion
            WHERE UsuarioID = %s
              AND ISNULL(Activo, 1) = 1
        """, [usuario_id])

    @staticmethod
    def get_servidores(usuario_id):
        return _query_all("""
            SELECT ServidorID
            FROM dbo.Usuario_ServidoresAsignacion
            WHERE UsuarioID = %s
              AND ISNULL(Activo, 1) = 1
        """, [usuario_id])

    @staticmethod
    def get_unidades(usuario_id):
            """
            Resuelve unidades de negocio desde el scope RBAC explícito
            y dbo.Unidades_Negocio.

            Política:
            - servidor dedicado: una asignación exacta de servidor
              puede resolver su única unidad activa;
            - servidor compartido: requiere asignación exacta
              servidor + sucursal;
            - una asignación de servidor por sí sola nunca concede
              todas las unidades de un servidor compartido;
            - asignaciones que no proyectan a una unidad canónica
              activa no conceden acceso.
            """
            return _query_all("""
                WITH ActiveUnits AS (
                    SELECT
                        TRY_CONVERT(
                            NVARCHAR(100),
                            u.id
                        ) AS UnidadNegocioID,
                        TRY_CONVERT(
                            NVARCHAR(100),
                            u.server_id
                        ) AS ServidorID,
                        NULLIF(
                            LTRIM(RTRIM(
                                TRY_CONVERT(
                                    NVARCHAR(100),
                                    u.sucursal_origen_id
                                )
                            )),
                            ''
                        ) AS SucursalOrigenID,
                        COUNT_BIG(*) OVER (
                            PARTITION BY u.server_id
                        ) AS ActiveUnitsOnServer
                    FROM dbo.Unidades_Negocio AS u
                    WHERE ISNULL(u.activo, 0) = 1
                ),
                ExplicitScope AS (
                    SELECT
                        usa.UsuarioID,
                        TRY_CONVERT(
                            NVARCHAR(100),
                            usa.ServidorID
                        ) AS ServidorID,
                        CAST(NULL AS NVARCHAR(100))
                            AS SucursalCodigo,
                        CAST('SERVER' AS VARCHAR(10))
                            AS ScopeType
                    FROM dbo.Usuario_ServidoresAsignacion AS usa
                    WHERE usa.UsuarioID = %s
                      AND ISNULL(usa.Activo, 1) = 1

                    UNION ALL

                    SELECT
                        usa.UsuarioID,
                        TRY_CONVERT(
                            NVARCHAR(100),
                            usa.ServidorID
                        ) AS ServidorID,
                        NULLIF(
                            LTRIM(RTRIM(
                                TRY_CONVERT(
                                    NVARCHAR(100),
                                    usa.SucursalCodigo
                                )
                            )),
                            ''
                        ) AS SucursalCodigo,
                        CAST('BRANCH' AS VARCHAR(10))
                            AS ScopeType
                    FROM dbo.Usuario_SucursalesAsignacion AS usa
                    WHERE usa.UsuarioID = %s
                      AND ISNULL(usa.Activo, 1) = 1
                )
                SELECT DISTINCT
                    au.UnidadNegocioID
                FROM ActiveUnits AS au
                INNER JOIN ExplicitScope AS es
                    ON LOWER(au.ServidorID) =
                       LOWER(es.ServidorID)
                   AND (
                        (
                            au.ActiveUnitsOnServer = 1
                            AND es.ScopeType = 'SERVER'
                        )
                        OR
                        (
                            au.ActiveUnitsOnServer = 1
                            AND es.ScopeType = 'BRANCH'
                        )
                        OR
                        (
                            au.ActiveUnitsOnServer > 1
                            AND es.ScopeType = 'BRANCH'
                            AND au.SucursalOrigenID IS NOT NULL
                            AND es.SucursalCodigo IS NOT NULL
                            AND UPPER(
                                LTRIM(RTRIM(
                                    au.SucursalOrigenID
                                ))
                            ) =
                            UPPER(
                                LTRIM(RTRIM(
                                    es.SucursalCodigo
                                ))
                            )
                        )
                   )
                WHERE au.UnidadNegocioID IS NOT NULL
            """, [usuario_id, usuario_id])

    @staticmethod
    def build_context(usuario_id):
        with RBACSQLService.shared_connection():
            return {
                "roles": RBACSQLService.get_roles(usuario_id),
                "empresas": RBACSQLService.get_empresas(usuario_id),
                "sucursales": RBACSQLService.get_sucursales(usuario_id),
                "servidores": RBACSQLService.get_servidores(usuario_id),
                "unidades_negocio": RBACSQLService.get_unidades(usuario_id),
                "source": "SQL_CANONICO_SYS_USUARIOS_USUARIO_ROLES"
            }

    @staticmethod
    def _has_superadmin_role(usuario_id):
        if not usuario_id:
            return False

        row = _query_one("""
            SELECT TOP 1 1 AS permitido
            FROM dbo.Usuario_RolesAsignacion AS ura
            INNER JOIN dbo.Usuario_Roles AS r
                ON r.RolID = ura.RolID
            WHERE ura.UsuarioID = %s
              AND UPPER(LTRIM(RTRIM(r.CodigoRol))) = 'SUPERADMIN'
              AND ISNULL(ura.Activo, 1) = 1
              AND ISNULL(r.Activo, 1) = 1
        """, [usuario_id])
        return bool((row or {}).get("permitido"))

    @staticmethod
    def _has_supremum_permission(usuario_id, normalized_permission):
        """Garantiza en SQL que SUPERADMIN nunca tenga menos permisos que otro rol activo,
        respetando cualquier restriccion explicita activa (Activo=1 AND Permitido=0)."""
        with RBACSQLService.shared_connection():
            if not RBACSQLService._has_superadmin_role(usuario_id):
                return False

            row = _query_one("""
                SELECT TOP 1 1 AS permitido
                FROM dbo.Usuario_PermisosRolModulo AS prm
                INNER JOIN dbo.Usuario_Roles AS r
                    ON r.RolID = prm.RolID
                   AND ISNULL(r.Activo, 1) = 1
                INNER JOIN dbo.Usuario_Modulos AS m
                    ON m.ModuloID = prm.ModuloID
                   AND ISNULL(m.Activo, 1) = 1
                INNER JOIN dbo.Usuario_Acciones AS a
                    ON a.AccionID = prm.AccionID
                   AND ISNULL(a.Activo, 1) = 1
                WHERE ISNULL(prm.Activo, 1) = 1
                  AND ISNULL(prm.Permitido, 0) = 1
                  AND UPPER(CONCAT(m.CodigoModulo, '_', a.CodigoAccion)) = UPPER(%s)
                  AND NOT EXISTS (
                      SELECT 1
                      FROM dbo.Usuario_PermisosRolModulo AS prm_deny
                      INNER JOIN dbo.Usuario_Roles AS r_deny
                          ON r_deny.RolID = prm_deny.RolID
                      WHERE UPPER(LTRIM(RTRIM(r_deny.CodigoRol))) = 'SUPERADMIN'
                        AND prm_deny.ModuloID = prm.ModuloID
                        AND prm_deny.AccionID = prm.AccionID
                        AND ISNULL(prm_deny.Activo, 1) = 1
                        AND ISNULL(prm_deny.Permitido, 0) = 0
                  )
            """, [normalized_permission])
            return bool((row or {}).get("permitido"))

    @staticmethod
    def _list_supremum_permissions(usuario_id):
        """Devuelve permisos adicionales activos de cualquier rol activo para SUPERADMIN SQL,
        excluyendo restricciones explicitas activas (Activo=1 AND Permitido=0)."""
        with RBACSQLService.shared_connection():
            if not RBACSQLService._has_superadmin_role(usuario_id):
                return []

            rows = _query_all("""
                SELECT DISTINCT
                    CONCAT(m.CodigoModulo, '_', a.CodigoAccion) AS PermissionCode
                FROM dbo.Usuario_PermisosRolModulo AS prm
                INNER JOIN dbo.Usuario_Roles AS r
                    ON r.RolID = prm.RolID
                   AND ISNULL(r.Activo, 1) = 1
                INNER JOIN dbo.Usuario_Modulos AS m
                    ON m.ModuloID = prm.ModuloID
                   AND ISNULL(m.Activo, 1) = 1
                INNER JOIN dbo.Usuario_Acciones AS a
                    ON a.AccionID = prm.AccionID
                   AND ISNULL(a.Activo, 1) = 1
                WHERE ISNULL(prm.Activo, 1) = 1
                  AND ISNULL(prm.Permitido, 0) = 1
                  AND NOT EXISTS (
                      SELECT 1
                      FROM dbo.Usuario_PermisosRolModulo AS prm_deny
                      INNER JOIN dbo.Usuario_Roles AS r_deny
                          ON r_deny.RolID = prm_deny.RolID
                      WHERE UPPER(LTRIM(RTRIM(r_deny.CodigoRol))) = 'SUPERADMIN'
                        AND prm_deny.ModuloID = prm.ModuloID
                        AND prm_deny.AccionID = prm.AccionID
                        AND ISNULL(prm_deny.Activo, 1) = 1
                        AND ISNULL(prm_deny.Permitido, 0) = 0
                  )
                ORDER BY PermissionCode
            """, [])
            return [
                str(r.get("PermissionCode") or "").strip()
                for r in (rows or [])
                if str(r.get("PermissionCode") or "").strip()
            ]

    @staticmethod
    def can_access_empresa(usuario_id, empresa_id):
        if not usuario_id or empresa_id is None:
            return False

        empresa_id_text = str(empresa_id).strip()
        if not empresa_id_text:
            return False

        try:
            if int(empresa_id_text) <= 0:
                return False
        except (TypeError, ValueError):
            return False

        with RBACSQLService.shared_connection():
            if RBACSQLService._has_superadmin_role(usuario_id):
                return True

            for row in RBACSQLService.get_empresas(usuario_id) or []:
                resolved = str(
                    row.get("EmpresaID") or ""
                ).strip()

                if resolved and resolved == empresa_id_text:
                    return True

        return False

    @staticmethod
    def can_access_sucursal(usuario_id, servidor_id, sucursal_codigo):
        return bool(_query_one("""
            SELECT TOP 1 1 AS permitido
            FROM dbo.Usuario_SucursalesAsignacion
            WHERE UsuarioID = %s
              AND ServidorID = %s
              AND SucursalCodigo = %s
              AND ISNULL(Activo, 1) = 1
        """, [usuario_id, servidor_id, sucursal_codigo]))

    @staticmethod
    def can_access_servidor(usuario_id, servidor_id):
        return bool(_query_one("""
            SELECT TOP 1 1 AS permitido
            FROM dbo.Usuario_ServidoresAsignacion
            WHERE UsuarioID = %s
              AND ServidorID = %s
              AND ISNULL(Activo, 1) = 1
        """, [usuario_id, servidor_id]))

    @staticmethod
    def can_access_unidad(usuario_id, unidad_id):
            """
            Verifica acceso de scope a una unidad canónica activa.

            No concede acceso por servidor compartido sin sucursal
            exacta y usa exclusivamente el scope SQL canónico.
            """
            if not usuario_id or not unidad_id:
                return False

            try:
                unidades = RBACSQLService.get_unidades(
                    usuario_id
                )
            except Exception:
                return False

            objetivo = str(unidad_id).strip().lower()

            if not objetivo:
                return False

            for row in unidades or []:
                resolved = str(
                    row.get("UnidadNegocioID") or ""
                ).strip().lower()

                if resolved and resolved == objetivo:
                    return True

            return False

    @staticmethod
    def get_permission_scope_by_code(
        usuario_id,
        permission_code,
    ):
        """
        Resuelve un permiso funcional activo para el UsuarioID SQL.

        No usa nombre de rol, jerarquía hardcodeada ni datos del JWT.
        """
        normalized_permission = str(
            permission_code or ""
        ).strip()

        if not usuario_id or not normalized_permission:
            return None

        with RBACSQLService.shared_connection():
            row = _query_one("""
                SELECT
                    CASE
                        WHEN COUNT_BIG(*) > 0 THEN 1
                        ELSE 0
                    END AS permitido,
                    CASE
                        WHEN MIN(
                            CASE
                                WHEN ISNULL(
                                    prm.RestriccionSucursal,
                                    0
                                ) = 0
                                THEN 0
                                ELSE 1
                            END
                        ) = 1
                        THEN 1
                        ELSE 0
                    END AS restriccion_sucursal
                FROM dbo.Usuario_RolesAsignacion AS ura
                INNER JOIN dbo.Usuario_Roles AS r
                    ON r.RolID = ura.RolID
                INNER JOIN dbo.Usuario_PermisosRolModulo AS prm
                    ON prm.RolID = r.RolID
                INNER JOIN dbo.Usuario_Modulos AS m
                    ON m.ModuloID = prm.ModuloID
                INNER JOIN dbo.Usuario_Acciones AS a
                    ON a.AccionID = prm.AccionID
                WHERE ura.UsuarioID = %s
                  AND CONCAT(
                        m.CodigoModulo,
                        '_',
                        a.CodigoAccion
                      ) = %s
                  AND ISNULL(ura.Activo, 1) = 1
                  AND ISNULL(r.Activo, 1) = 1
                  AND ISNULL(prm.Activo, 1) = 1
                  AND ISNULL(prm.Permitido, 0) = 1
                  AND ISNULL(m.Activo, 1) = 1
                  AND ISNULL(a.Activo, 1) = 1
            """, [usuario_id, normalized_permission])

            if not row or not bool(row.get("permitido")):
                if RBACSQLService._has_supremum_permission(
                    usuario_id,
                    normalized_permission,
                ):
                    return {
                        "permission_code": normalized_permission,
                        "permitido": True,
                        "restriccion_sucursal": False,
                    }
                return None

            return {
                "permission_code": normalized_permission,
                "permitido": True,
                "restriccion_sucursal": bool(
                    row.get("restriccion_sucursal")
                ),
            }

    @staticmethod
    def get_effective_permissions(usuario_id):
        """
        Enumera permisos funcionales efectivos activos
        del usuario desde RBAC SQL canónico.

        No deriva autorización desde nombres de rol,
        JWT ni fuentes legacy o reglas hardcodeadas.
        """
        if not usuario_id:
            return []

        with RBACSQLService.shared_connection():
            rows = _query_all("""
                SELECT DISTINCT
                    CONCAT(
                        m.CodigoModulo,
                        '_',
                        a.CodigoAccion
                    ) AS PermissionCode
                FROM dbo.Usuario_RolesAsignacion AS ura
                INNER JOIN dbo.Usuario_Roles AS r
                    ON r.RolID = ura.RolID
                INNER JOIN dbo.Usuario_PermisosRolModulo AS prm
                    ON prm.RolID = r.RolID
                INNER JOIN dbo.Usuario_Modulos AS m
                    ON m.ModuloID = prm.ModuloID
                INNER JOIN dbo.Usuario_Acciones AS a
                    ON a.AccionID = prm.AccionID
                WHERE ura.UsuarioID = %s
                  AND ISNULL(ura.Activo, 1) = 1
                  AND ISNULL(r.Activo, 1) = 1
                  AND ISNULL(prm.Activo, 1) = 1
                  AND ISNULL(prm.Permitido, 0) = 1
                  AND ISNULL(m.Activo, 1) = 1
                  AND ISNULL(a.Activo, 1) = 1
                ORDER BY PermissionCode
            """, [usuario_id])

            permisos = []

            for row in rows or []:
                code = str(
                    row.get("PermissionCode") or ""
                ).strip()

                if code:
                    permisos.append(code)

            extra = RBACSQLService._list_supremum_permissions(
                usuario_id
            )
            if extra:
                permisos = sorted(set(permisos) | set(extra))

            return permisos

    @staticmethod
    def can_access_permission(
        usuario_id,
        permission_code,
    ):
        try:
            return bool(
                RBACSQLService.get_permission_scope_by_code(
                    usuario_id,
                    permission_code,
                )
            )
        except Exception:
            return False

    @staticmethod
    def get_scope_assignment_state(usuario_id):
        """
        Devuelve únicamente el estado agregado de asignaciones explícitas.

        Cualquier error será tratado como denegación por el consumidor.
        """
        if not usuario_id:
            return None

        row = _query_one("""
            SELECT
                (
                    SELECT COUNT_BIG(*)
                    FROM dbo.Usuario_ServidoresAsignacion
                    WHERE UsuarioID = %s
                      AND ISNULL(Activo, 1) = 1
                ) AS server_assignment_count,
                (
                    SELECT COUNT_BIG(*)
                    FROM dbo.Usuario_SucursalesAsignacion
                    WHERE UsuarioID = %s
                      AND ISNULL(Activo, 1) = 1
                ) AS branch_assignment_count
        """, [usuario_id, usuario_id])

        if not row:
            return None

        return {
            "server_assignment_count": int(
                row.get("server_assignment_count") or 0
            ),
            "branch_assignment_count": int(
                row.get("branch_assignment_count") or 0
            ),
        }

    @staticmethod
    def can_access_unit_metadata(
        usuario_id,
        permission_code,
        metadata,
    ):
        """
        Combina permiso funcional y alcance explícito de unidad (fail-closed P0-4).

        Política:
        - sin permiso: denegar;
        - metadata incompleta o inactiva: denegar;
        - sin asignaciones servidor/sucursal:
          * rol global canónico (SQL): permitir;
          * permiso sin restricción de sucursal con empresa asignada explícitamente: permitir;
          * en cualquier otro caso: denegar (fail-closed);
        - con cualquier asignación: limitar al alcance exacto;
        - servidor compartido: exigir servidor + sucursal exactos.
        """
        try:
            with RBACSQLService.shared_connection():
                permission = (
                    RBACSQLService.get_permission_scope_by_code(
                        usuario_id,
                        permission_code,
                    )
                )

                if not permission:
                    return False

                unit = dict(metadata or {})

                server_id = str(
                    unit.get("server_id") or ""
                ).strip()

                branch_id = str(
                    unit.get("sucursal_origen_id") or ""
                ).strip()

                unit_pk = str(
                    unit.get("unidad_negocio_pk") or ""
                ).strip()

                unit_code = str(
                    unit.get("unidad_negocio_codigo") or ""
                ).strip()

                if not server_id:
                    return False

                if not unit_pk and not unit_code:
                    return False

                if not bool(unit.get("unidad_activo")):
                    return False

                if not bool(unit.get("servidor_activo")):
                    return False

                try:
                    active_units_on_server = int(
                        unit.get("active_units_on_server")
                    )
                except (TypeError, ValueError):
                    return False

                if active_units_on_server < 1:
                    return False

                shared_server = active_units_on_server > 1

                if shared_server and not branch_id:
                    return False

                assignment_state = (
                    RBACSQLService.get_scope_assignment_state(
                        usuario_id
                    )
                )

                if assignment_state is None:
                    return False

                server_assignment_count = int(
                    assignment_state.get(
                        "server_assignment_count",
                        0,
                    )
                )

                branch_assignment_count = int(
                    assignment_state.get(
                        "branch_assignment_count",
                        0,
                    )
                )

                has_explicit_scope = (
                    server_assignment_count > 0
                    or branch_assignment_count > 0
                )

                if not has_explicit_scope:
                    if RBACSQLService._has_superadmin_role(usuario_id):
                        return True
                    empresa_id = unit.get("empresa_id")
                    if (
                        not bool(permission.get("restriccion_sucursal"))
                        and empresa_id is not None
                        and RBACSQLService.can_access_empresa(usuario_id, empresa_id)
                    ):
                        return True
                    return False

                if shared_server:
                    return RBACSQLService.can_access_sucursal(
                        usuario_id,
                        server_id,
                        branch_id,
                    )

                if RBACSQLService.can_access_servidor(
                    usuario_id,
                    server_id,
                ):
                    return True

                if branch_id and RBACSQLService.can_access_sucursal(
                    usuario_id,
                    server_id,
                    branch_id,
                ):
                    return True

                return False
        except Exception:
            return False
