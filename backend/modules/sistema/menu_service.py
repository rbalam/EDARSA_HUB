import logging
import threading
from fastapi import HTTPException
from typing import Dict, Any, List, Optional
from core.sql_first.connection_factory import get_edarsahub_pymssql_connection
from modules.rbac_context_sql.context_service import RBACContextService

logger = logging.getLogger(__name__)

_FAVORITES_LOCKS_GUARD = threading.Lock()
_FAVORITES_USER_LOCKS: Dict[str, threading.Lock] = {}


def _get_favorites_user_lock(usuario_id: str) -> threading.Lock:
    key = str(usuario_id or "").strip()
    with _FAVORITES_LOCKS_GUARD:
        lock = _FAVORITES_USER_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _FAVORITES_USER_LOCKS[key] = lock
        return lock


class MenuService:
    _usuario_catalogo_columns_cache = None

    def _get_connection(self):
        return get_edarsahub_pymssql_connection()

    def _get_readonly_connection(self):
        """Reutiliza el pool web de SQL Server para lecturas de menú/favoritos.

        Si un test sustituye ``_get_connection`` en la instancia o clase, respeta el
        monkeypatch para no romper pruebas herméticas.
        """
        if (
            "_get_connection" in self.__dict__
            or type(self)._get_connection is not MenuService._get_connection
        ):
            return self._get_connection()
        try:
            from core.config.edarsahub_config import get_edarsahub_sql_config
            from core.pool import get_connection as get_pooled_connection, POOL_CONTEXT_WEB

            cfg = get_edarsahub_sql_config("default")
            return get_pooled_connection(
                cfg.host,
                int(cfg.port),
                cfg.database,
                cfg.user,
                cfg.password,
                context=POOL_CONTEXT_WEB,
            )
        except Exception as exc:
            logger.debug("[MENU_SERVICE] Pool web no disponible, usando conexión directa: %s", type(exc).__name__)
            return self._get_connection()

    def _get_context_service(self) -> RBACContextService:
        return RBACContextService()

    @staticmethod
    def _sql_bit_is_one(value: Any) -> bool:
        return type(value) in (bool, int) and value == 1

    @staticmethod
    def _norm(value):
        return str(value or "").strip().upper().replace("-", "_").replace(" ", "_")

    def _get_usuario_catalogo_columns(self, cur) -> set:
        if MenuService._usuario_catalogo_columns_cache is not None:
            return MenuService._usuario_catalogo_columns_cache

        cur.execute("""
            SELECT COLUMN_NAME
            FROM INFORMATION_SCHEMA.COLUMNS
            WHERE TABLE_SCHEMA='dbo'
              AND TABLE_NAME='Usuario_Catalogo'
        """)
        cols = {str(r["COLUMN_NAME"]) for r in (cur.fetchall() or [])}
        MenuService._usuario_catalogo_columns_cache = cols
        return cols

    def _resolver_usuario_id_canonico(self, cur, current_user: Dict[str, Any]) -> str:
        """
        Resuelve el UsuarioID canonico desde dbo.Usuario_Catalogo.
        No usa MongoDB, no usa hardcodes de correos ni roles.
        """
        candidatos = [
            current_user.get("UsuarioID"),
            current_user.get("usuario_id"),
            current_user.get("user_id"),
            current_user.get("id"),
            current_user.get("sub"),
            current_user.get("email"),
            current_user.get("correo"),
            current_user.get("preferred_username"),
            current_user.get("username"),
        ]

        candidatos = [str(x).strip() for x in candidatos if x and str(x).strip()]

        if not candidatos:
            raise HTTPException(status_code=401, detail="Token sin identidad de usuario")

        cols = self._get_usuario_catalogo_columns(cur)
        columnas_preferidas = [
            "UsuarioID",
            "UserID",
            "Id",
            "ID",
            "PublicUUID",
            "Email",
            "Correo",
            "CorreoElectronico",
            "Usuario",
            "UserName",
            "Username",
            "Login",
            "AuthUserID",
            "Auth0ID",
            "ExternalID",
            "ExternalUserID",
            "CodigoUsuario",
        ]
        columnas = [c for c in columnas_preferidas if c in cols]

        if not columnas:
            raise HTTPException(
                status_code=500,
                detail="Usuario_Catalogo no tiene columnas candidatas para resolver identidad",
            )

        condiciones = []
        params = []
        for col in columnas:
            for valor in candidatos:
                condiciones.append(f"LOWER(CONVERT(NVARCHAR(255), [{col}])) = LOWER(%s)")
                params.append(valor)

        sql = f"""
            SELECT TOP 1 UsuarioID
            FROM dbo.Usuario_Catalogo
            WHERE {" OR ".join(condiciones)}
            ORDER BY UsuarioID
        """
        cur.execute(sql, tuple(params))
        row = cur.fetchone()

        if not row:
            logger.warning(
                "No se pudo resolver UsuarioID canonico para token. Keys=%s",
                sorted(current_user.keys()),
            )
            raise HTTPException(status_code=403, detail="Usuario no encontrado en SQL canonico")

        return str(row["UsuarioID"])

    def resolver_usuario_id_canonico(self, current_user: Dict[str, Any]) -> str:
        """
        Resuelve el UsuarioID canonico desde dbo.Usuario_Catalogo.
        No usa MongoDB, no usa hardcodes de correos ni roles.
        """
        conn = self._get_connection()
        try:
            cur = conn.cursor(as_dict=True)
            return self._resolver_usuario_id_canonico(cur, current_user)
        finally:
            conn.close()

    def _obtener_roles_usuario(self, cur, usuario_id: str) -> List[Dict[str, Any]]:
        cur.execute("""
            SELECT r.RolID, r.CodigoRol, r.NombreRol, r.NivelJerarquia
            FROM dbo.Usuario_RolesAsignacion ura
            INNER JOIN dbo.Usuario_Roles r ON r.RolID = ura.RolID
            WHERE TRY_CONVERT(NVARCHAR(100), ura.UsuarioID) = %s
              AND ura.Activo = 1
              AND r.Activo = 1
        """, (str(usuario_id),))
        return cur.fetchall() or []

    @staticmethod
    def _es_superadmin_from_roles(roles: List[Dict[str, Any]]) -> bool:
        for rol in roles:
            code = MenuService._norm(rol.get("CodigoRol") or rol.get("NombreRol"))
            nivel = int(rol.get("NivelJerarquia") or 0)
            if code in {"SUPERADMIN", "SUPERADMINISTRADOR", "SUPER_ADMIN"} or nivel >= 100:
                return True
        return False

    @staticmethod
    def _es_superadmin_from_current_user(current_user: Dict[str, Any]) -> bool:
        legacy_role = MenuService._norm(
            current_user.get("role")
            or current_user.get("rol")
            or current_user.get("role_legacy")
        )
        return legacy_role in {"SUPERADMIN", "SUPERADMINISTRADOR", "SUPER_ADMIN"}

    def obtener_roles_usuario(self, usuario_id: str) -> List[Dict[str, Any]]:
        conn = self._get_connection()
        try:
            cur = conn.cursor(as_dict=True)
            return self._obtener_roles_usuario(cur, usuario_id)
        finally:
            conn.close()

    def es_superadmin(self, usuario_id: str) -> bool:
        return self._es_superadmin_from_roles(self.obtener_roles_usuario(usuario_id))

    def obtener_permisos_usuario(self, usuario_id: str) -> List[Dict[str, Any]]:
        conn = self._get_connection()
        try:
            cur = conn.cursor(as_dict=True)

            if self.es_superadmin(usuario_id):
                cur.execute("""
                    SELECT DISTINCT
                        m.ModuloID,
                        m.CodigoModulo,
                        m.NombreModulo,
                        a.AccionID,
                        a.CodigoAccion,
                        a.NombreAccion,
                        CAST(1 AS BIT) AS Permitido
                    FROM dbo.Usuario_Modulos m
                    CROSS JOIN dbo.Usuario_Acciones a
                    WHERE ISNULL(m.Activo,1)=1
                      AND ISNULL(a.Activo,1)=1
                """)
                return cur.fetchall() or []

            cur.execute("""
                SELECT DISTINCT
                    m.ModuloID,
                    m.CodigoModulo,
                    m.NombreModulo,
                    a.AccionID,
                    a.CodigoAccion,
                    a.NombreAccion,
                    prm.Permitido
                FROM dbo.Usuario_RolesAsignacion ura
                INNER JOIN dbo.Usuario_Roles r ON r.RolID = ura.RolID AND r.Activo = 1
                INNER JOIN dbo.Usuario_PermisosRolModulo prm ON prm.RolID = ura.RolID
                INNER JOIN dbo.Usuario_Modulos m ON m.ModuloID = prm.ModuloID
                INNER JOIN dbo.Usuario_Acciones a ON a.AccionID = prm.AccionID
                WHERE TRY_CONVERT(NVARCHAR(100), ura.UsuarioID) = %s
                  AND ura.Activo = 1
                  AND prm.Activo = 1
                  AND prm.Permitido = 1
                  AND m.Activo = 1
                  AND a.Activo = 1
            """, (str(usuario_id),))
            return [r for r in (cur.fetchall() or []) if self._sql_bit_is_one(r.get("Permitido"))]
        finally:
            conn.close()

    def obtener_permisos_usuario_por_unidad(self, usuario_id: str, unidad_negocio_id: str) -> List[Dict[str, Any]]:
        """
        Permisos efectivos del usuario EN UNA UNIDAD DE NEGOCIO especifica,
        resueltos desde el contexto canonico (Usuario_RolesContexto).
        Sin hardcodes: los roles aplicables salen del contexto activo.
        """
        conn = self._get_connection()
        try:
            cur = conn.cursor(as_dict=True)
            cur.execute("""
                SELECT DISTINCT
                    m.ModuloID,
                    m.CodigoModulo,
                    m.NombreModulo,
                    a.AccionID,
                    a.CodigoAccion,
                    a.NombreAccion,
                    prm.Permitido
                FROM dbo.Usuario_RolesContexto urc
                INNER JOIN dbo.Usuario_Roles r ON r.RolID = urc.RolID AND r.Activo = 1
                INNER JOIN dbo.Usuario_PermisosRolModulo prm ON prm.RolID = urc.RolID
                INNER JOIN dbo.Usuario_Modulos m ON m.ModuloID = prm.ModuloID
                INNER JOIN dbo.Usuario_Acciones a ON a.AccionID = prm.AccionID
                WHERE TRY_CONVERT(NVARCHAR(100), urc.UsuarioID) = %s
                  AND urc.Activo = 1
                  AND LOWER(CONVERT(NVARCHAR(100), urc.UnidadNegocioID)) = LOWER(%s)
                  AND prm.Activo = 1
                  AND prm.Permitido = 1
                  AND m.Activo = 1
                  AND a.Activo = 1
            """, (str(usuario_id), str(unidad_negocio_id).strip()))
            return [r for r in (cur.fetchall() or []) if self._sql_bit_is_one(r.get("Permitido"))]
        finally:
            conn.close()

    def _obtener_modulos_asignacion_global_estricta(self, cur, usuario_id: str) -> set:
        """Permisos globales por Usuario_RolesAsignacion (solo cuando NO hay unidad solicitada ni contexto)."""
        cur.execute("""
            SELECT DISTINCT m.CodigoModulo, prm.Permitido
            FROM dbo.Usuario_RolesAsignacion ura
            INNER JOIN dbo.Usuario_Roles r ON r.RolID = ura.RolID AND r.Activo = 1
            INNER JOIN dbo.Usuario_PermisosRolModulo prm ON prm.RolID = ura.RolID
            INNER JOIN dbo.Usuario_Modulos m ON m.ModuloID = prm.ModuloID
            INNER JOIN dbo.Usuario_Acciones a ON a.AccionID = prm.AccionID
            WHERE TRY_CONVERT(NVARCHAR(100), ura.UsuarioID) = %s
              AND ura.Activo = 1
              AND prm.Activo = 1
              AND prm.Permitido = 1
              AND m.Activo = 1
              AND a.Activo = 1
        """, (str(usuario_id),))
        return {
            self._norm(r.get("CodigoModulo"))
            for r in (cur.fetchall() or [])
            if r.get("CodigoModulo") and self._sql_bit_is_one(r.get("Permitido"))
        }

    def _resolver_permisos_menu_canonico(
        self,
        cur,
        usuario_id: str,
        unidad_negocio_id: Optional[str],
        superadmin: bool,
        current_user: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Reutiliza RBACContextService como autoridad unica de contexto y unidades (fail-closed)."""
        requested = str(unidad_negocio_id).strip() if unidad_negocio_id and str(unidad_negocio_id).strip() else None
        if superadmin:
            return {
                "permisos_modulo": set(),
                "resolved_unidad_negocio_id": requested,
                "context_resolution_mode": "SUPERADMIN",
            }

        actor: Any = (
            int(str(usuario_id).strip())
            if str(usuario_id).strip().isdigit()
            else (current_user or usuario_id)
        )
        ctx = self._get_context_service().get_user_context(
            actor,
            unidad_negocio_id=requested,
            raise_on_forbidden=True,
            raise_on_infra_error=True,
        )
        if ctx is None:
            if requested is not None:
                raise PermissionError("Contexto solicitado fuera del alcance autorizado del usuario")
            return {
                "permisos_modulo": set(),
                "resolved_unidad_negocio_id": None,
                "context_resolution_mode": "USER_INACTIVE_OR_NOT_FOUND",
            }

        has_context_scope = bool(ctx.get("unidades_permitidas") or ctx.get("roles_contexto"))
        if has_context_scope:
            permisos_modulo = {
                self._norm(p.get("CodigoModulo"))
                for p in (ctx.get("permisos_efectivos") or [])
                if p.get("CodigoModulo") and self._sql_bit_is_one(p.get("Permitido"))
            }
            resolved_unit = ctx.get("unidad_activa")
            mode = (
                "UNIT_CONTEXT"
                if requested is not None
                else ("DEFAULT_UNIT_CONTEXT" if resolved_unit is not None else "GLOBAL_CONTEXT")
            )
            return {
                "permisos_modulo": permisos_modulo,
                "resolved_unidad_negocio_id": resolved_unit,
                "context_resolution_mode": mode,
            }

        # Solo usuarios activos sin contexto y sin unidad especifica solicitada pueden consultar asignacion global
        if requested is not None:
            raise PermissionError("Contexto solicitado fuera del alcance autorizado del usuario")

        return {
            "permisos_modulo": self._obtener_modulos_asignacion_global_estricta(cur, usuario_id),
            "resolved_unidad_negocio_id": None,
            "context_resolution_mode": "ROLE_ASSIGNMENT",
        }

    def _obtener_modulos_permitidos_usuario(
        self,
        cur,
        usuario_id: str,
        unidad_negocio_id: Optional[str],
        superadmin: bool,
    ) -> set:
        resolved = self._resolver_permisos_menu_canonico(
            cur,
            usuario_id,
            unidad_negocio_id,
            superadmin,
        )
        return resolved["permisos_modulo"]

    def obtener_menus_usuario(self, usuario_id: str, unidad_negocio_id: Optional[str] = None) -> List[Dict[str, Any]]:
        conn = self._get_connection()
        try:
            cur = conn.cursor(as_dict=True)
            roles = self._obtener_roles_usuario(cur, usuario_id)
            superadmin = self._es_superadmin_from_roles(roles)
            resolved = self._resolver_permisos_menu_canonico(
                cur,
                usuario_id,
                unidad_negocio_id,
                superadmin,
            )
            return self._obtener_menus_usuario_resuelto(cur, superadmin, resolved["permisos_modulo"])
        finally:
            conn.close()

    def _obtener_menus_usuario_resuelto(
        self,
        cur,
        superadmin: bool,
        permisos_modulo: set,
    ) -> List[Dict[str, Any]]:
        cur.execute("""
            SELECT
                ModuloID,
                Codigo,
                Nombre,
                Descripcion,
                Icono,
                Orden,
                EsPrincipal,
                EsSatelite,
                EsPortal,
                URLExterna,
                Activo
            FROM dbo.Sistema_Modulos
            WHERE ISNULL(Activo,1)=1
            ORDER BY Orden, Nombre
        """)
        modulos = cur.fetchall() or []

        cur.execute("""
            SELECT
                MenuID,
                ModuloID,
                MenuPadreID,
                Codigo,
                Nombre,
                Descripcion,
                Icono,
                Ruta,
                Orden,
                RequierePermiso,
                Activo
            FROM dbo.Sistema_ModulosMenus
            ORDER BY ModuloID, Orden, Nombre
        """)
        menus_por_modulo: Dict[Any, List[Dict[str, Any]]] = {}
        for menu in cur.fetchall() or []:
            menus_por_modulo.setdefault(menu.get("ModuloID"), []).append(menu)

        def _norm_ruta_permiso(ruta: Any) -> str:
            ruta_limpia = str(ruta or "").strip().strip("/")
            if not ruta_limpia:
                return ""
            return self._norm(ruta_limpia.replace("-", "_").replace("/", "."))

        def _menu_autorizado(menu: Dict[str, Any]) -> bool:
            if superadmin:
                return True

            candidatos = {
                self._norm(menu.get("RequierePermiso")),
                self._norm(menu.get("Codigo")),
                _norm_ruta_permiso(menu.get("Ruta")),
            }
            candidatos.discard("")
            return bool(candidatos.intersection(permisos_modulo))

        resultado = []
        for modulo in modulos:
            modulo_codigo = self._norm(modulo.get("Codigo"))
            menus = menus_por_modulo.get(modulo.get("ModuloID"), [])
            menus_autorizados = [
                m
                for m in menus
                if _menu_autorizado(m)
                or (
                    not bool(m.get("Activo"))
                    and (
                        superadmin
                        or modulo_codigo in permisos_modulo
                    )
                )
            ]

            modulo_autorizado = (
                superadmin
                or modulo_codigo in permisos_modulo
                or bool(menus_autorizados)
            )

            if not modulo_autorizado:
                continue

            resultado.append({
                "id": modulo["ModuloID"],
                "codigo": modulo.get("Codigo"),
                "nombre": modulo.get("Nombre"),
                "descripcion": modulo.get("Descripcion"),
                "icono": modulo.get("Icono"),
                "ruta": modulo.get("URLExterna"),
                "orden": modulo.get("Orden"),
                "es_principal": modulo.get("EsPrincipal"),
                "es_satelite": modulo.get("EsSatelite"),
                "es_portal": modulo.get("EsPortal"),
                "url_externa": modulo.get("URLExterna"),
                "activo": bool(modulo.get("Activo")),
                "visible": True,
                "menus": [
                    {
                        "id": m.get("MenuID"),
                        "codigo": m.get("Codigo"),
                        "nombre": m.get("Nombre"),
                        "descripcion": m.get("Descripcion"),
                        "icono": m.get("Icono"),
                        "ruta": m.get("Ruta"),
                        "orden": m.get("Orden"),
                        "padre_id": m.get("MenuPadreID"),
                        "requiere_permiso": m.get("RequierePermiso"),
                        "activo": bool(m.get("Activo")),
                        "visible": True,
                    }
                    for m in menus_autorizados
                ],
            })

        return resultado


    def _normalizar_rutas_favoritas(self, rutas: Any) -> List[str]:
        if not isinstance(rutas, list):
            return []

        normalizadas = []
        vistas = set()

        for value in rutas:
            ruta = str(value or "").strip()
            if not ruta or not ruta.startswith("/") or len(ruta) > 300:
                continue
            if ruta in vistas:
                continue

            vistas.add(ruta)
            normalizadas.append(ruta)

            if len(normalizadas) >= 12:
                break

        return normalizadas

    def _tabla_favoritos_existe(self, cur) -> bool:
        cur.execute("""
            SELECT CASE
                WHEN OBJECT_ID('dbo.Usuario_MenuFavoritos', 'U') IS NULL THEN 0
                ELSE 1
            END AS Existe
        """)
        row = cur.fetchone()
        return bool(row and int(row.get("Existe") or 0) == 1)

    def _rutas_menu_permitidas_usuario(self, cur, usuario_id: str) -> set:
        roles = self._obtener_roles_usuario(cur, usuario_id)
        superadmin = self._es_superadmin_from_roles(roles)
        permisos_modulo = self._obtener_modulos_permitidos_usuario(
            cur,
            usuario_id,
            None,
            superadmin,
        )
        menus = self._obtener_menus_usuario_resuelto(cur, superadmin, permisos_modulo)

        rutas = set()
        for modulo in menus:
            ruta_modulo = modulo.get("ruta")
            if ruta_modulo:
                rutas.add(str(ruta_modulo))

            for menu in modulo.get("menus") or []:
                if not bool(menu.get("activo")):
                    continue

                ruta = menu.get("ruta")
                if ruta:
                    rutas.add(str(ruta))

        return rutas

    def _leer_favoritos_usuario_resuelto(self, cur, usuario_id: str, rutas_permitidas: set) -> Dict[str, Any]:
        if not self._tabla_favoritos_existe(cur):
            return {
                "rutas": [],
                "total": 0,
                "has_configuracion": False,
                "source": "SQL_USUARIO_MENU_FAVORITOS",
            }

        cur.execute("""
            SELECT COUNT(1) AS Total
            FROM dbo.Usuario_MenuFavoritos
            WHERE TRY_CONVERT(NVARCHAR(100), UsuarioID) = %s
        """, (str(usuario_id),))
        row_total = cur.fetchone() or {}
        total_historico = int(row_total.get("Total") or 0)

        cur.execute("""
            SELECT Ruta
            FROM dbo.Usuario_MenuFavoritos
            WHERE TRY_CONVERT(NVARCHAR(100), UsuarioID) = %s
              AND ISNULL(Activo, 1) = 1
            ORDER BY Orden ASC, UsuarioMenuFavoritoID ASC
        """, (str(usuario_id),))

        rutas = []
        vistas = set()
        for row in cur.fetchall() or []:
            ruta = str(row.get("Ruta") or "").strip()
            if not ruta or ruta in vistas:
                continue
            if rutas_permitidas and ruta not in rutas_permitidas:
                continue

            rutas.append(ruta)
            vistas.add(ruta)

        return {
            "rutas": rutas,
            "total": len(rutas),
            "has_configuracion": total_historico > 0,
            "source": "SQL_USUARIO_MENU_FAVORITOS",
            "usuario_id": str(usuario_id),
        }

    def obtener_favoritos_current_user(self, current_user: Dict[str, Any]) -> Dict[str, Any]:
        conn = self._get_readonly_connection()
        try:
            cur = conn.cursor(as_dict=True)
            usuario_id = self._resolver_usuario_id_canonico(cur, current_user)
            rutas_permitidas = self._rutas_menu_permitidas_usuario(cur, usuario_id)
            return self._leer_favoritos_usuario_resuelto(cur, usuario_id, rutas_permitidas)
        finally:
            conn.close()

    def actualizar_favoritos_current_user(self, current_user: Dict[str, Any], rutas: Any) -> Dict[str, Any]:
        rutas_normalizadas = self._normalizar_rutas_favoritas(rutas)

        conn = self._get_connection()
        try:
            cur = conn.cursor(as_dict=True)
            usuario_id = self._resolver_usuario_id_canonico(cur, current_user)

            if not self._tabla_favoritos_existe(cur):
                raise HTTPException(
                    status_code=500,
                    detail="No existe dbo.Usuario_MenuFavoritos. Ejecutar migracion SQL.",
                )

            rutas_permitidas = self._rutas_menu_permitidas_usuario(cur, usuario_id)
            rutas_validas = [ruta for ruta in rutas_normalizadas if ruta in rutas_permitidas]

            # Serializar escrituras por usuario para garantizar orden determinista en SQL Server
            # sin bloqueos cruzados entre usuarios distintos ni cambios de RBAC.
            with _get_favorites_user_lock(str(usuario_id)):
                cur.execute("""
                    UPDATE dbo.Usuario_MenuFavoritos WITH (UPDLOCK, HOLDLOCK)
                    SET Activo = 0,
                        FechaModificacion = SYSUTCDATETIME(),
                        ModifiedBy = %s
                    WHERE TRY_CONVERT(NVARCHAR(100), UsuarioID) = %s
                      AND ISNULL(Activo, 1) = 1
                """, (str(usuario_id), str(usuario_id)))

                for orden, ruta in enumerate(rutas_validas):
                    cur.execute("""
                        DECLARE @UsuarioID INT = TRY_CONVERT(INT, %s);
                        DECLARE @Ruta NVARCHAR(300) = %s;
                        DECLARE @Orden INT = TRY_CONVERT(INT, %s);
                        DECLARE @Actor NVARCHAR(100) = %s;

                        IF EXISTS (
                            SELECT 1
                            FROM dbo.Usuario_MenuFavoritos WITH (UPDLOCK, HOLDLOCK)
                            WHERE UsuarioID = @UsuarioID
                              AND Ruta = @Ruta
                        )
                        BEGIN
                            UPDATE dbo.Usuario_MenuFavoritos
                            SET Orden = @Orden,
                                Activo = 1,
                                FechaModificacion = SYSUTCDATETIME(),
                                ModifiedBy = @Actor
                            WHERE UsuarioID = @UsuarioID
                              AND Ruta = @Ruta;
                        END
                        ELSE
                        BEGIN
                            INSERT INTO dbo.Usuario_MenuFavoritos (
                                UsuarioID, Ruta, Orden, Activo, FechaAlta, CreatedBy
                            )
                            VALUES (
                                @UsuarioID, @Ruta, @Orden, 1, SYSUTCDATETIME(), @Actor
                            );
                        END
                    """, (str(usuario_id), ruta, str(orden), str(usuario_id)))

                conn.commit()
                return self._leer_favoritos_usuario_resuelto(cur, usuario_id, rutas_permitidas)

        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


    def obtener_menus_current_user(
        self,
        current_user: Dict[str, Any],
        unidad_negocio_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        conn = self._get_readonly_connection()
        try:
            cur = conn.cursor(as_dict=True)
            usuario_id = self._resolver_usuario_id_canonico(cur, current_user)
            roles = self._obtener_roles_usuario(cur, usuario_id)
            superadmin = (
                self._es_superadmin_from_roles(roles)
                or self._es_superadmin_from_current_user(current_user)
            )
            resolved = self._resolver_permisos_menu_canonico(
                cur,
                usuario_id,
                unidad_negocio_id,
                superadmin,
                current_user=current_user,
            )
            permisos_modulo = resolved["permisos_modulo"]
            effective_unidad_id = resolved["resolved_unidad_negocio_id"]
            menus = self._obtener_menus_usuario_resuelto(cur, superadmin, permisos_modulo)
            inconsistency_detected = False
            inconsistency_code = None
            if not superadmin and permisos_modulo and not menus:
                inconsistency_detected = True
                inconsistency_code = "AUTHORIZED_PERMISSIONS_EMPTY_MENU_PROJECTION"
                logger.warning(
                    "[RBAC_MENU_INCONSISTENCY] code=%s usuario_id=%s unidad=%s permisos_count=%s",
                    inconsistency_code,
                    usuario_id,
                    effective_unidad_id,
                    len(permisos_modulo),
                )
            return {
                "usuario_id": usuario_id,
                "menus": menus,
                "es_superadmin": superadmin,
                "resolved_unidad_negocio_id": effective_unidad_id,
                "context_resolution_mode": resolved["context_resolution_mode"],
                "inconsistency_detected": inconsistency_detected,
                "inconsistency_code": inconsistency_code,
            }
        finally:
            conn.close()


_menu_service = None

def get_menu_service() -> MenuService:
    global _menu_service
    if _menu_service is None:
        _menu_service = MenuService()
    return _menu_service
