"""Pruebas P0 UX-RBAC-P0-001 — Hardening backend RBAC, menus, contexto y presupuestos.

Fixtures 100% sinteticos (sin PII, correos, UUIDs ni identificadores reales).
Cubre:
1. Invocacion valida de dependencia dual `Depends(get_current_user_dual_dependency())` en:
   - `modules/comercial_v2/presupuestos_routes.py`
   - `modules/fase2_operativo/control_operativo_routes.py`
   - `modules/rbac_context_sql/context_routes.py`
   - `modules/sistema/menu_routes.py`
2. Reutilizacion estricta del resolver canonico `RBACContextService` dentro de `MenuService`
   (sin autoridad paralela de resolucion de unidades).
3. Semantica fail-closed de permisos NULL / 0, roles inactivos, usuarios inactivos,
   permisos globales y contextuales preservando minimo privilegio.
4. Rechazo explicito (PermissionError / HTTP 403) de unidades fuera del alcance autorizado,
   sin fallback a permisos globales.
5. Regresiones de autenticacion Cookie HttpOnly y Bearer, cambio de unidad, concurrencia,
   renovacion de sesion (rotacion de `sid`) y recuperacion ante errores temporales (503 -> 200).
"""

from __future__ import annotations

import concurrent.futures
import inspect
import os
from datetime import date
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-only-not-production-32bytes")
os.environ.setdefault("EDARSAHUB_SQL_HOST", "127.0.0.1")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "HRLectura")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "test-only")

from core.security import AUTH_COOKIE_NAME, create_access_token
from modules.comercial_v2 import presupuestos_routes
from modules.fase2_operativo import control_operativo_routes
from modules.rbac_context_sql import context_routes, context_service as cs_mod
from modules.rbac_context_sql.context_service import RBACContextService
from modules.sistema import menu_routes
from modules.sistema.menu_service import MenuService


# Fixtures estrictamente sinteticos (RFC 2606 .invalid / UUIDs sinteticos)
SYNTH_USER_ID = 9001
SYNTH_PUBLIC_UUID = "11111111-1111-4111-8111-111111111101"
SYNTH_EMAIL = "usuario.sintetico@test.invalid"
SYNTH_ROLE = "Gerencia"
SYNTH_UNIT_ALPHA = "22222222-2222-4222-8222-222222222201"
SYNTH_UNIT_BETA = "22222222-2222-4222-8222-222222222202"
SYNTH_UNIT_FORBIDDEN = "33333333-3333-4333-8333-333333333399"
SYNTH_SESSION_1 = "sess-synth-0001"
SYNTH_SESSION_2 = "sess-synth-0002"
SYNTH_UNIT_CODES = ("UN_ALFA", "UN_BETA", "UN_GAMMA")


def _synth_user() -> dict:
    return {
        "id": SYNTH_PUBLIC_UUID,
        "usuario_id": SYNTH_USER_ID,
        "UsuarioID": SYNTH_USER_ID,
        "public_uuid": SYNTH_PUBLIC_UUID,
        "email": SYNTH_EMAIL,
        "role": SYNTH_ROLE,
        "active": True,
    }


def _synth_token(session_id: str = SYNTH_SESSION_1) -> str:
    user = _synth_user()
    return create_access_token(
        user["id"],
        user["email"],
        user["role"],
        usuario_id=SYNTH_USER_ID,
        public_uuid=user["public_uuid"],
        session_id=session_id,
    )


def _assert_dual_dependency_invoked(router, expected_paths):
    seen = set()
    for route in router.routes:
        if not hasattr(route, "dependant"):
            continue
        if route.path in expected_paths:
            seen.add(route.path)
            calls = [dep.call for dep in route.dependant.dependencies]
            assert calls, f"{route.path} sin dependencias de autenticacion"
            for fn in calls:
                assert fn.__name__ != "get_current_user_dual_dependency", (
                    f"{route.path} paso la factory get_current_user_dual_dependency sin ()"
                )
                assert inspect.iscoroutinefunction(fn), (
                    f"{route.path} debe resolver una dependencia async (request -> user dict)"
                )
    assert seen == set(expected_paths)


class _SynthRBACSQLCursor:
    """Cursor SQL sintetico para validar RBACContextService sin datos reales."""

    def __init__(
        self,
        *,
        user_activo=1,
        scope_rows=None,
        roles_by_unit=None,
        perms_by_unit=None,
    ):
        self.user_activo = user_activo
        self.scope_rows = (
            list(scope_rows)
            if scope_rows is not None
            else [
                (SYNTH_UNIT_ALPHA, "UNIDAD_ALFA", None, None, None, None),
                (SYNTH_UNIT_BETA, "UNIDAD_BETA", None, None, None, None),
            ]
        )
        self.roles_by_unit = (
            dict(roles_by_unit)
            if roles_by_unit is not None
            else {
                SYNTH_UNIT_ALPHA.lower(): [
                    (701, SYNTH_USER_ID, 12, "OPERADOR_ALFA", "Operador Alfa", None, SYNTH_UNIT_ALPHA, None, 1, 1),
                ],
                SYNTH_UNIT_BETA.lower(): [
                    (702, SYNTH_USER_ID, 13, "OPERADOR_BETA", "Operador Beta", None, SYNTH_UNIT_BETA, None, 1, 1),
                ],
            }
        )
        self.perms_by_unit = (
            dict(perms_by_unit)
            if perms_by_unit is not None
            else {
                SYNTH_UNIT_ALPHA.lower(): [
                    (12, "OPERADOR_ALFA", "Operador Alfa", None, SYNTH_UNIT_ALPHA, None, 60, "COMERCIAL", "Comercial", 1, "VER", "Ver", 1, 0, 0, 0),
                ],
                SYNTH_UNIT_BETA.lower(): [
                    (13, "OPERADOR_BETA", "Operador Beta", None, SYNTH_UNIT_BETA, None, 61, "FINANZAS", "Finanzas", 1, "VER", "Ver", 1, 0, 0, 0),
                ],
            }
        )
        self.queries = []
        self.description = []
        self._one = None
        self._all = []

    def execute(self, sql, params=()):
        compact = " ".join(sql.split())
        self.queries.append((compact, params))
        self._one = None
        self._all = []

        if "FROM dbo.Usuario_Catalogo u" in compact:
            self.description = [
                (c,)
                for c in (
                    "UsuarioID",
                    "PublicUUID",
                    "Email",
                    "NombreCompleto",
                    "Activo",
                    "FechaAlta",
                    "FechaModificacion",
                )
            ]
            self._one = (
                SYNTH_USER_ID,
                SYNTH_PUBLIC_UUID,
                SYNTH_EMAIL,
                "Usuario Sintetico",
                self.user_activo,
                None,
                None,
            )
        elif "LEFT JOIN dbo.Unidades_Negocio un" in compact:
            self.description = [
                (c,)
                for c in (
                    "UnidadNegocioID",
                    "UnidadNegocioNombre",
                    "EmpresaID",
                    "NombreEmpresa",
                    "SucursalID",
                    "NombreSucursal",
                )
            ]
            self._all = list(self.scope_rows)
        elif "urc.UsuarioRolContextoID" in compact:
            self.description = [
                (c,)
                for c in (
                    "UsuarioRolContextoID",
                    "UsuarioID",
                    "RolID",
                    "CodigoRol",
                    "NombreRol",
                    "EmpresaID",
                    "UnidadNegocioID",
                    "SucursalID",
                    "EsRolPrimario",
                    "Activo",
                )
            ]
            req_unit = params[1]
            if req_unit is None:
                rows = []
                for unit_rows in self.roles_by_unit.values():
                    rows.extend(unit_rows)
                self._all = rows
            else:
                self._all = list(self.roles_by_unit.get(str(req_unit).strip().lower(), []))
        elif "Usuario_PermisosRolModulo" in compact:
            self.description = [
                (c,)
                for c in (
                    "RolID",
                    "CodigoRol",
                    "NombreRol",
                    "EmpresaID",
                    "UnidadNegocioID",
                    "SucursalID",
                    "ModuloID",
                    "CodigoModulo",
                    "NombreModulo",
                    "AccionID",
                    "CodigoAccion",
                    "NombreAccion",
                    "Permitido",
                    "RestriccionPropietario",
                    "RestriccionSucursal",
                    "RequiereAutorizacion",
                )
            ]
            req_unit = params[1]
            if req_unit is None:
                rows = []
                for unit_rows in self.perms_by_unit.values():
                    rows.extend(unit_rows)
                self._all = rows
            else:
                self._all = list(self.perms_by_unit.get(str(req_unit).strip().lower(), []))

    def fetchone(self):
        return self._one

    def fetchall(self):
        return list(self._all)


class _SynthSQLConn:
    def __init__(self, cursor_factory):
        self._cursor_factory = cursor_factory

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self):
        return self._cursor_factory()


class _SynthMenuCursor:
    """Cursor sintetico de MenuService: verifica que MenuService NO duplique autoridad de unidades."""

    def __init__(self, *, global_roles=None, global_mod_rows=None):
        self.global_roles = (
            list(global_roles)
            if global_roles is not None
            else [{"RolID": 12, "CodigoRol": "GERENCIA", "NombreRol": "Gerencia", "NivelJerarquia": 0}]
        )
        self.global_mod_rows = (
            list(global_mod_rows)
            if global_mod_rows is not None
            else [{"CodigoModulo": "SISTEMA", "Permitido": 1}]
        )
        self.executed_sql = []
        self._rows = []
        self._one = None

    def execute(self, sql, params=()):
        compact = " ".join(sql.split())
        self.executed_sql.append((compact, params))
        self._rows = []
        self._one = None

        # Garantizar que MenuService NO implemente una segunda autoridad sobre Unidades_Negocio
        assert "dbo.Unidades_Negocio" not in compact, (
            "MenuService no debe consultar dbo.Unidades_Negocio directamente; "
            "debe reutilizar RBACContextService."
        )

        if "FROM INFORMATION_SCHEMA.COLUMNS" in compact:
            self._rows = [
                {"COLUMN_NAME": "UsuarioID"},
                {"COLUMN_NAME": "PublicUUID"},
                {"COLUMN_NAME": "Email"},
            ]
        elif "FROM dbo.Usuario_Catalogo" in compact:
            self._one = {"UsuarioID": SYNTH_USER_ID}
        elif "FROM dbo.Usuario_RolesAsignacion ura" in compact and "Usuario_PermisosRolModulo" not in compact:
            self._rows = list(self.global_roles)
        elif "FROM dbo.Usuario_RolesAsignacion ura" in compact and "Usuario_PermisosRolModulo" in compact:
            self._rows = list(self.global_mod_rows)
        elif "FROM dbo.Sistema_Modulos" in compact:
            self._rows = [
                {"ModuloID": 1, "Codigo": "COMERCIAL", "Nombre": "Comercial", "Descripcion": "", "Icono": "TrendingUp", "Orden": 1, "EsPrincipal": 1, "EsSatelite": 0, "EsPortal": 0, "URLExterna": None, "Activo": 1},
                {"ModuloID": 2, "Codigo": "FINANZAS", "Nombre": "Finanzas", "Descripcion": "", "Icono": "DollarSign", "Orden": 2, "EsPrincipal": 1, "EsSatelite": 0, "EsPortal": 0, "URLExterna": None, "Activo": 1},
                {"ModuloID": 3, "Codigo": "SISTEMA", "Nombre": "Sistema", "Descripcion": "", "Icono": "Settings", "Orden": 3, "EsPrincipal": 0, "EsSatelite": 0, "EsPortal": 0, "URLExterna": None, "Activo": 1},
            ]
        elif "FROM dbo.Sistema_ModulosMenus" in compact:
            self._rows = [
                {"MenuID": 10, "ModuloID": 1, "MenuPadreID": None, "Codigo": "comercial", "Nombre": "Comercial", "Descripcion": "", "Icono": "TrendingUp", "Ruta": "/comercial", "Orden": 1, "RequierePermiso": "COMERCIAL", "Activo": 1},
                {"MenuID": 20, "ModuloID": 2, "MenuPadreID": None, "Codigo": "finanzas", "Nombre": "Finanzas", "Descripcion": "", "Icono": "DollarSign", "Ruta": "/finanzas", "Orden": 1, "RequierePermiso": "FINANZAS", "Activo": 1},
                {"MenuID": 30, "ModuloID": 3, "MenuPadreID": None, "Codigo": "sistema.usuarios", "Nombre": "Usuarios", "Descripcion": "", "Icono": "Users", "Ruta": "/usuarios", "Orden": 1, "RequierePermiso": "SISTEMA", "Activo": 1},
            ]

    def fetchone(self):
        return self._one

    def fetchall(self):
        return list(self._rows)


class _SynthMenuConn:
    def __init__(self, cursor_factory):
        self._cursor_factory = cursor_factory

    def cursor(self, as_dict=True):
        return self._cursor_factory()

    def close(self):
        pass


def test_presupuestos_y_control_operativo_invocan_dual_dependency_factory():
    _assert_dual_dependency_invoked(
        presupuestos_routes.router,
        {
            "/comercial/presupuestos/resumen",
            "/comercial/presupuestos/serie-diaria",
            "/comercial/presupuestos/alertas",
            "/comercial/presupuestos/mensual",
        },
    )
    _assert_dual_dependency_invoked(
        control_operativo_routes.router,
        {
            "/operaciones/control-operativo/resumen",
            "/operaciones/control-operativo/eventos",
            "/operaciones/control-operativo/trazabilidad/{numero_ticket}",
            "/operaciones/control-operativo/homologacion-fuentes",
        },
    )


def test_access_context_y_menu_routes_aceptan_autenticacion_dual_cookie_y_bearer():
    _assert_dual_dependency_invoked(
        context_routes.router,
        {
            "/api/auth/access-context",
            "/api/auth/access-context/select-unit",
        },
    )
    _assert_dual_dependency_invoked(
        menu_routes.router,
        {
            "/api/sistema/menus/usuario",
            "/api/sistema/menus/favoritos",
        },
    )


def test_autenticacion_dual_cookie_y_bearer_en_presupuestos_y_rechazo_anonimo(monkeypatch):
    app = FastAPI()
    app.include_router(presupuestos_routes.router, prefix="/api/v2")
    user = _synth_user()

    monkeypatch.setattr("core.security.verify_token_session_active", AsyncMock(return_value=True))
    monkeypatch.setattr("core.security._get_user_sql_only", AsyncMock(return_value=(user, "SQL_USUARIO_CATALOGO")))
    monkeypatch.setattr(
        presupuestos_routes,
        "_construir_payload_presupuestos",
        AsyncMock(
            return_value={
                "fecha_referencia": date(2026, 12, 17).isoformat(),
                "por_unidad": [{"unidad_codigo": c} for c in SYNTH_UNIT_CODES],
                "permisos": {"puede_editar": False, "unidades_autorizadas": list(SYNTH_UNIT_CODES)},
            }
        ),
    )

    client = TestClient(app)
    token = _synth_token()

    # 1. Anonimo -> 401 fail-closed
    assert client.get("/api/v2/comercial/presupuestos/resumen").status_code == 401

    # 2. Cookie HttpOnly valida (sin Bearer) -> 200
    r_cookie = client.get(
        "/api/v2/comercial/presupuestos/resumen",
        cookies={AUTH_COOKIE_NAME: token},
    )
    assert r_cookie.status_code == 200
    assert len(r_cookie.json()["data"]["por_unidad"]) == len(SYNTH_UNIT_CODES)

    # 3. Bearer valido (sin Cookie) -> 200
    r_bearer = client.get(
        "/api/v2/comercial/presupuestos/resumen",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r_bearer.status_code == 200
    assert len(r_bearer.json()["data"]["por_unidad"]) == len(SYNTH_UNIT_CODES)


def test_rbac_context_semantica_null_roles_inactivos_globales_y_rechazo_fuera_de_alcance(monkeypatch):
    # Incluye fila global contextual (UnidadNegocioID=None) + unidad autorizada ALPHA
    # y permisos con Permitido=NULL, Permitido=0, Permitido=1 y rol inactivo (Activo=0/None)
    cursors = []

    def _make_cursor():
        cur = _SynthRBACSQLCursor(
            scope_rows=[
                (None, None, None, None, None, None),
                (SYNTH_UNIT_ALPHA, "UNIDAD_ALFA", None, None, None, None),
            ],
            roles_by_unit={
                SYNTH_UNIT_ALPHA.lower(): [
                    (701, SYNTH_USER_ID, 12, "OPERADOR_ALFA", "Operador Alfa", None, SYNTH_UNIT_ALPHA, None, 1, 1),
                    (702, SYNTH_USER_ID, 99, "ROL_INACTIVO", "Rol Inactivo", None, SYNTH_UNIT_ALPHA, None, 0, 0),
                    (703, SYNTH_USER_ID, 98, "ROL_NULL", "Rol Null", None, SYNTH_UNIT_ALPHA, None, 0, None),
                ],
            },
            perms_by_unit={
                SYNTH_UNIT_ALPHA.lower(): [
                    (12, "OPERADOR_ALFA", "Operador Alfa", None, SYNTH_UNIT_ALPHA, None, 60, "COMERCIAL", "Comercial", 1, "VER", "Ver", 1, 0, 0, 0),
                    (12, "OPERADOR_ALFA", "Operador Alfa", None, SYNTH_UNIT_ALPHA, None, 61, "FINANZAS", "Finanzas", 1, "VER", "Ver", None, 0, 0, 0),
                    (12, "OPERADOR_ALFA", "Operador Alfa", None, SYNTH_UNIT_ALPHA, None, 62, "SISTEMA", "Sistema", 1, "ADMIN", "Admin", 0, 0, 0, 0),
                ],
            },
        )
        cursors.append(cur)
        return cur

    monkeypatch.setattr(cs_mod, "get_sql_connection", lambda: _SynthSQLConn(_make_cursor))
    svc = RBACContextService()

    # 1. Sin unidad solicitada -> elige unidad determinista no-NULL (ALPHA), ignora Permitido=NULL/0 y roles inactivos/NULL
    ctx_default = svc.get_user_context(SYNTH_USER_ID, raise_on_forbidden=True)
    assert ctx_default is not None
    assert ctx_default["unidad_activa"] == SYNTH_UNIT_ALPHA
    assert [r["RolID"] for r in ctx_default["roles_contexto"]] == [12]
    assert [p["CodigoPermiso"] for p in ctx_default["permisos_efectivos"]] == ["COMERCIAL_VER"]

    # Verificar que SQL emitido no usa ISNULL(..., 1) fail-open en Activo ni Permitido
    all_sql = " ".join(sql for sql, _ in cursors[-1].queries)
    for forbidden_pred in ("ISNULL(u.Activo", "ISNULL(r.Activo", "ISNULL(um.Activo", "ISNULL(ua.Activo", "ISNULL(prm.Permitido"):
        assert forbidden_pred not in all_sql

    # 2. UUID en mayusculas dentro de alcance -> resuelve unidad canonica
    ctx_upper = svc.get_user_context(SYNTH_USER_ID, unidad_negocio_id=SYNTH_UNIT_ALPHA.upper(), raise_on_forbidden=True)
    assert ctx_upper["unidad_activa"] == SYNTH_UNIT_ALPHA
    assert [p["CodigoPermiso"] for p in ctx_upper["permisos_efectivos"]] == ["COMERCIAL_VER"]

    # 3. Unidad fuera de alcance -> rechazada explicitamente (PermissionError) SIN fallback a fila global (UnidadNegocioID=None)
    with pytest.raises(PermissionError):
        svc.get_user_context(SYNTH_USER_ID, unidad_negocio_id=SYNTH_UNIT_FORBIDDEN, raise_on_forbidden=True)

    # 4. Usuario con Activo=None o Activo=0 -> fail-closed None
    for inactive_val in (0, None):
        monkeypatch.setattr(
            cs_mod,
            "get_sql_connection",
            lambda v=inactive_val: _SynthSQLConn(lambda: _SynthRBACSQLCursor(user_activo=v)),
        )
        assert svc.get_user_context(SYNTH_USER_ID, raise_on_forbidden=True) is None


def test_menu_service_reutiliza_rbac_context_service_y_rechaza_unidad_fuera_de_alcance_sin_fallback_global(monkeypatch):
    MenuService._usuario_catalogo_columns_cache = None

    def _make_rbac_cursor():
        return _SynthRBACSQLCursor(
            scope_rows=[
                (SYNTH_UNIT_ALPHA, "UNIDAD_ALFA", None, None, None, None),
                (SYNTH_UNIT_BETA, "UNIDAD_BETA", None, None, None, None),
            ],
        )

    monkeypatch.setattr(cs_mod, "get_sql_connection", lambda: _SynthSQLConn(_make_rbac_cursor))
    svc = MenuService()
    menu_cursors = []

    def _make_menu_cursor():
        c = _SynthMenuCursor(global_mod_rows=[{"CodigoModulo": "SISTEMA", "Permitido": 1}])
        menu_cursors.append(c)
        return c

    monkeypatch.setattr(svc, "_get_connection", lambda: _SynthMenuConn(_make_menu_cursor))
    user = _synth_user()

    # 1. Sin unidad -> delega en RBACContextService (DEFAULT_UNIT_CONTEXT = ALPHA), NO cae a SISTEMA global
    res_default = svc.obtener_menus_current_user(user, None)
    assert res_default["resolved_unidad_negocio_id"] == SYNTH_UNIT_ALPHA
    assert res_default["context_resolution_mode"] == "DEFAULT_UNIT_CONTEXT"
    assert [m["codigo"] for m in res_default["menus"]] == ["COMERCIAL"]
    assert "SISTEMA" not in [m["codigo"] for m in res_default["menus"]]

    # 2. Cambio de unidad a BETA (en mayusculas) -> devuelve exclusivamente FINANZAS
    res_beta = svc.obtener_menus_current_user(user, SYNTH_UNIT_BETA.upper())
    assert res_beta["resolved_unidad_negocio_id"] == SYNTH_UNIT_BETA
    assert res_beta["context_resolution_mode"] == "UNIT_CONTEXT"
    assert [m["codigo"] for m in res_beta["menus"]] == ["FINANZAS"]

    # 3. Unidad fuera de alcance -> PermissionError explicito, CERO fallback a permisos globales (SISTEMA)
    with pytest.raises(PermissionError):
        svc.obtener_menus_current_user(user, SYNTH_UNIT_FORBIDDEN)

    # 4. Usuario exclusivamente global (sin filas en Usuario_RolesContexto):
    #    - sin unidad solicitada -> usa Usuario_RolesAsignacion estricta (rechazando Permitido=NULL/0)
    #    - con unidad solicitada fuera de alcance -> PermissionError explicito SIN fallback global
    monkeypatch.setattr(
        cs_mod,
        "get_sql_connection",
        lambda: _SynthSQLConn(lambda: _SynthRBACSQLCursor(scope_rows=[], roles_by_unit={}, perms_by_unit={})),
    )
    monkeypatch.setattr(
        svc,
        "_get_connection",
        lambda: _SynthMenuConn(
            lambda: _SynthMenuCursor(
                global_mod_rows=[
                    {"CodigoModulo": "COMERCIAL", "Permitido": 1},
                    {"CodigoModulo": "FINANZAS", "Permitido": None},
                    {"CodigoModulo": "SISTEMA", "Permitido": 0},
                ]
            )
        ),
    )
    res_global = svc.obtener_menus_current_user(user, None)
    assert res_global["context_resolution_mode"] == "ROLE_ASSIGNMENT"
    assert [m["codigo"] for m in res_global["menus"]] == ["COMERCIAL"]

    with pytest.raises(PermissionError):
        svc.obtener_menus_current_user(user, SYNTH_UNIT_FORBIDDEN)


def test_cambio_unidad_cookie_bearer_renovacion_sesion_y_recuperacion_errores_temporales(monkeypatch):
    app = FastAPI()
    app.include_router(context_routes.router)
    app.include_router(menu_routes.router)
    user = _synth_user()

    active_sessions = {SYNTH_SESSION_1}

    async def _verify_session(payload, expected_user_type=None):
        return payload.get("sid") in active_sessions

    monkeypatch.setattr("core.security.verify_token_session_active", _verify_session)
    monkeypatch.setattr("core.security._get_user_sql_only", AsyncMock(return_value=(user, "SQL_USUARIO_CATALOGO")))
    monkeypatch.setattr(context_routes, "enrich_current_user_with_sql_id", lambda u: u)
    monkeypatch.setattr(cs_mod, "resolve_sql_usuario_id", lambda _u: SYNTH_USER_ID)

    state = {"fail_sql": False}

    def _sql_conn_factory():
        if state["fail_sql"]:
            raise RuntimeError("Transient SQL timeout")
        return _SynthSQLConn(_SynthRBACSQLCursor)

    monkeypatch.setattr(cs_mod, "get_sql_connection", _sql_conn_factory)
    MenuService._usuario_catalogo_columns_cache = None
    svc = MenuService()
    monkeypatch.setattr(svc, "_get_connection", lambda: _SynthMenuConn(_SynthMenuCursor))
    monkeypatch.setattr(menu_routes, "get_menu_service", lambda: svc)

    client = TestClient(app)
    token_s1 = _synth_token(SYNTH_SESSION_1)

    # 1. Cookie HttpOnly en access-context y Bearer en menus (cambio ALPHA -> BETA)
    r_ctx_a = client.post(
        "/api/auth/access-context/select-unit",
        json={"unidad_negocio_id": SYNTH_UNIT_ALPHA},
        cookies={AUTH_COOKIE_NAME: token_s1},
    )
    assert r_ctx_a.status_code == 200
    assert r_ctx_a.json()["unidad_activa"] == SYNTH_UNIT_ALPHA

    r_menu_b = client.get(
        f"/api/sistema/menus/usuario?unidad_negocio_id={SYNTH_UNIT_BETA}",
        headers={"Authorization": f"Bearer {token_s1}"},
    )
    assert r_menu_b.status_code == 200
    assert [m["codigo"] for m in r_menu_b.json()["modulos"]] == ["FINANZAS"]

    # 2. Unidad fuera de alcance -> HTTP 403 explicito en ambos endpoints
    r_ctx_403 = client.get(
        f"/api/auth/access-context?unidad_negocio_id={SYNTH_UNIT_FORBIDDEN}",
        cookies={AUTH_COOKIE_NAME: token_s1},
    )
    assert r_ctx_403.status_code == 403

    r_menu_403 = client.get(
        f"/api/sistema/menus/usuario?unidad_negocio_id={SYNTH_UNIT_FORBIDDEN}",
        cookies={AUTH_COOKIE_NAME: token_s1},
    )
    assert r_menu_403.status_code == 403
    assert r_menu_403.json()["detail"]["error_code"] == "MENU_UNIT_OUT_OF_SCOPE"

    # 3. Falla transitoria SQL -> HTTP 503 (nunca 403 ni [] silencioso), seguida de recuperacion -> HTTP 200
    state["fail_sql"] = True
    r_ctx_503 = client.get("/api/auth/access-context", cookies={AUTH_COOKIE_NAME: token_s1})
    assert r_ctx_503.status_code == 503
    assert r_ctx_503.json()["detail"]["error_code"] == "RBAC_CONTEXT_TRANSIENT_ERROR"

    r_menu_503 = client.get("/api/sistema/menus/usuario", headers={"Authorization": f"Bearer {token_s1}"})
    assert r_menu_503.status_code == 503
    assert r_menu_503.json()["detail"]["error_code"] == "MENU_BACKEND_UNAVAILABLE"

    state["fail_sql"] = False
    r_ctx_recovered = client.get("/api/auth/access-context", cookies={AUTH_COOKIE_NAME: token_s1})
    assert r_ctx_recovered.status_code == 200
    r_menu_recovered = client.get("/api/sistema/menus/usuario", headers={"Authorization": f"Bearer {token_s1}"})
    assert r_menu_recovered.status_code == 200
    assert [m["codigo"] for m in r_menu_recovered.json()["modulos"]] == ["COMERCIAL"]

    # 4. Renovacion de sesion: revocar SYNTH_SESSION_1 y activar SYNTH_SESSION_2
    active_sessions.remove(SYNTH_SESSION_1)
    active_sessions.add(SYNTH_SESSION_2)
    token_s2 = _synth_token(SYNTH_SESSION_2)

    assert client.get("/api/auth/access-context", cookies={AUTH_COOKIE_NAME: token_s1}).status_code == 401
    assert client.get("/api/sistema/menus/usuario", headers={"Authorization": f"Bearer {token_s1}"}).status_code == 401

    assert client.get("/api/auth/access-context", cookies={AUTH_COOKIE_NAME: token_s2}).status_code == 200
    assert client.get("/api/sistema/menus/usuario", headers={"Authorization": f"Bearer {token_s2}"}).status_code == 200


def test_concurrencia_cambio_de_unidad_sin_fuga_de_contexto(monkeypatch):
    app = FastAPI()
    app.include_router(context_routes.router)
    app.include_router(menu_routes.router)
    user = _synth_user()

    monkeypatch.setattr("core.security.verify_token_session_active", AsyncMock(return_value=True))
    monkeypatch.setattr("core.security._get_user_sql_only", AsyncMock(return_value=(user, "SQL_USUARIO_CATALOGO")))
    monkeypatch.setattr(context_routes, "enrich_current_user_with_sql_id", lambda u: u)
    monkeypatch.setattr(cs_mod, "resolve_sql_usuario_id", lambda _u: SYNTH_USER_ID)
    monkeypatch.setattr(cs_mod, "get_sql_connection", lambda: _SynthSQLConn(_SynthRBACSQLCursor))

    MenuService._usuario_catalogo_columns_cache = None
    svc = MenuService()
    monkeypatch.setattr(svc, "_get_connection", lambda: _SynthMenuConn(_SynthMenuCursor))
    monkeypatch.setattr(menu_routes, "get_menu_service", lambda: svc)

    token = _synth_token(SYNTH_SESSION_1)
    client = TestClient(app)

    workload = [
        (SYNTH_UNIT_ALPHA, 200, ["COMERCIAL"]),
        (SYNTH_UNIT_BETA, 200, ["FINANZAS"]),
        (SYNTH_UNIT_FORBIDDEN, 403, None),
    ] * 6

    def _run_one(item):
        unit_id, expected_status, expected_codes = item
        resp = client.get(
            f"/api/sistema/menus/usuario?unidad_negocio_id={unit_id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        return resp.status_code, (
            [m["codigo"] for m in resp.json()["modulos"]] if resp.status_code == 200 else None
        ), expected_status, expected_codes

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_run_one, workload))

    for actual_status, actual_codes, expected_status, expected_codes in results:
        assert actual_status == expected_status
        assert actual_codes == expected_codes
