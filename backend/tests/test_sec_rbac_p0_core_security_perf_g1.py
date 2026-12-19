"""
EDARSAHUB BOS — Gate P0-Core Security + RBACSQLService Performance (G1)
=======================================================================
Pruebas herméticas de seguridad negativa y rendimiento de conexiones SQL:
- P0-1: Identidad SQL fail-closed ante caída SQL, fila inexistente y
  contradicciones UsuarioID / PublicUUID / Email.
- P0-3: Eliminación de bypass ADMIN / NivelJerarquia>=90 y fallbacks legacy
  en core.rbac_helper y core.rbac.service (conservando SUPERADMIN canónico).
- P0-4: Aislamiento fail-closed en request_resolver.resolve_unidad_scope y
  RBACSQLService.can_access_unit_metadata cuando faltan asignaciones explícitas.
- F3-Core: Reutilización de una sola conexión SQL viva en build_context y
  get_effective_permissions (CERO caché de permisos; revocación inmediata).
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager

import pytest

from core.auth import sql_user_identity as identity_mod
from core.corporate_filters import request_resolver
from core import rbac_helper
from core.rbac.service import RBACService
from core.rbac_sql import service as rbac_sql_mod
from core.rbac_sql.service import RBACSQLService


class _FakeSQLConn:
    def __init__(self, row_fn):
        self._row_fn = row_fn

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self):
        row_fn = self._row_fn

        class _Cur:
            def __init__(self):
                self._res = None

            def execute(self, sql, params=()):
                self._res = row_fn(sql, params)

            def fetchone(self):
                return self._res

        return _Cur()


# ---------------------------------------------------------------------------
# P0-1: Identidad SQL fail-closed + anti-contradicción
# ---------------------------------------------------------------------------

def test_p0_1_sql_error_fails_closed_even_with_direct_usuario_id(monkeypatch):
    def boom():
        raise RuntimeError("SQL_DOWN")

    monkeypatch.setattr(identity_mod, "get_sql_connection", boom)
    user = {"UsuarioID": 8, "email": "admin@edarsa.com.mx", "active": True}

    assert identity_mod.resolve_sql_user_identity(user) is None
    assert identity_mod.resolve_sql_usuario_id(user) is None

    enriched = identity_mod.enrich_current_user_with_sql_id(dict(user))
    assert "UsuarioID" not in enriched
    assert "usuario_id" not in enriched
    assert "_sql_usuario_id" not in enriched


def test_p0_1_missing_sql_row_fails_closed_even_with_direct_usuario_id(monkeypatch):
    monkeypatch.setattr(
        identity_mod,
        "get_sql_connection",
        lambda: _FakeSQLConn(lambda sql, params: None),
    )
    user = {"usuario_id": 9999, "email": "ghost@edarsa.com.mx", "Activo": True}
    assert identity_mod.resolve_sql_user_identity(user) is None
    assert identity_mod.resolve_sql_usuario_id(user) is None


def test_p0_1_contradicting_public_uuid_or_email_fails_closed(monkeypatch):
    def fake_row(sql, params):
        return (7, "11111111-1111-4111-8111-111111111111", "tesoreria@edarsa.com.mx", 1)

    monkeypatch.setattr(
        identity_mod,
        "get_sql_connection",
        lambda: _FakeSQLConn(fake_row),
    )

    # Contradicción UsuarioID vs Email
    assert identity_mod.resolve_sql_user_identity({
        "UsuarioID": 7,
        "email": "otro@edarsa.com.mx",
    }) is None

    # Contradicción UsuarioID vs PublicUUID
    assert identity_mod.resolve_sql_user_identity({
        "UsuarioID": 7,
        "public_uuid": "22222222-2222-4222-8222-222222222222",
    }) is None

    # Contradicción entre usuario_id y UsuarioID en el mismo dict
    assert identity_mod.resolve_sql_user_identity({
        "usuario_id": 7,
        "UsuarioID": 8,
    }) is None

    # Coherente y activo -> resuelve
    ok = identity_mod.resolve_sql_user_identity({
        "UsuarioID": 7,
        "public_uuid": "11111111-1111-4111-8111-111111111111",
        "email": "tesoreria@edarsa.com.mx",
    })
    assert ok == {
        "usuario_id": 7,
        "public_uuid": "11111111-1111-4111-8111-111111111111",
        "email": "tesoreria@edarsa.com.mx",
        "activo": True,
    }


# ---------------------------------------------------------------------------
# P0-3: Permisos revocados y eliminación de bypass ADMIN / fallback legacy
# ---------------------------------------------------------------------------

def test_p0_3_rbac_helper_removes_admin_bypass_and_keeps_superadmin(monkeypatch):
    assert "ADMIN" not in rbac_helper.BYPASS_ROLES
    assert "ADMINISTRADOR" not in rbac_helper.BYPASS_ROLES
    assert rbac_helper.BYPASS_NIVEL_MINIMO == 100

    monkeypatch.setattr(rbac_helper, "_has_bypass_role_sql", lambda uid: False)
    monkeypatch.setattr(rbac_helper, "_has_permission_sql", lambda uid, mods: False)

    assert asyncio.run(
        rbac_helper.verificar_permiso_rbac({"role": "ADMIN", "UsuarioID": 12}, "COMERCIAL_VER")
    ) is False
    assert asyncio.run(
        rbac_helper.verificar_permiso_rbac({"role": "Administrador", "UsuarioID": 12}, "COMERCIAL_VER")
    ) is False
    assert asyncio.run(
        rbac_helper.verificar_permiso_rbac({"role": "SUPERADMIN", "UsuarioID": 8}, "COMERCIAL_VER")
    ) is True


def test_p0_3_rbac_service_blocks_admin_bypass_and_legacy_fallback():
    class _FakeRepo:
        def __init__(self, perms):
            self._perms = list(perms)
            self.logs = []

        def seed_permisos(self, _):
            return 0

        def seed_roles(self, _):
            return 0

        def get_permisos_usuario(self, user_id):
            return list(self._perms)

        def get_roles_usuario(self, user_id):
            return []

        def get_rol_by_nombre(self, nombre):
            return {"nombre": nombre, "permisos": ["CARGOS_VER", "COMERCIAL_VER"], "nivel_jerarquia": 90}

        def log_verificacion(self, **kwargs):
            self.logs.append(kwargs)

    svc = RBACService(None)
    svc.repo = _FakeRepo(perms=[])
    RBACService._seeded = True

    # ADMIN con permisos revocados NO recibe bypass ni fallback legacy
    admin_user = {"id": "u-admin", "email": "admin@edarsa.com.mx", "role": "Administrador"}
    assert svc.check_permission(admin_user, "COMERCIAL_VER", audit=False) is False
    assert svc.check_any_permission(admin_user, ["COMERCIAL_VER", "CARGOS_VER"], audit=False) is False
    assert svc.check_all_permissions(admin_user, ["CARGOS_VER"], audit=False) is False
    assert svc.get_user_permissions(admin_user)["permisos"] == []
    assert svc._get_permisos_from_legacy_role("Administrador") == []

    # SUPERADMIN conserva autoridad global canónica
    sa_user = {"id": "u-sa", "email": "sa@edarsa.com.mx", "role": "SUPERADMIN"}
    assert svc.check_permission(sa_user, "COMERCIAL_VER", audit=False) is True
    assert svc.check_any_permission(sa_user, ["COMERCIAL_VER"], audit=False) is True
    assert svc.check_all_permissions(sa_user, ["COMERCIAL_VER"], audit=False) is True


# ---------------------------------------------------------------------------
# P0-4: Aislamiento interempresa fail-closed
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_p0_4_resolve_unidad_scope_denies_specific_unit_when_empty_allowed(monkeypatch):
    async def empty_allowed(_user):
        return []

    monkeypatch.setattr(request_resolver, "_get_allowed_server_ids", empty_allowed)
    monkeypatch.setattr(request_resolver, "_is_canonical_superadmin", lambda u: False)
    monkeypatch.setattr(
        request_resolver,
        "_find_unidad",
        lambda val: {
            "codigo": "CIENFUEGOS",
            "nombre": "Cienfuegos",
            "unidad_negocio_pk": "pk-cf",
            "server_id": "srv-cf",
            "sucursal_origen_id": "001",
            "system_type": "NATIONALSOFT",
        },
    )

    scope = await request_resolver.resolve_unidad_scope(
        {"email": "admin-sin-scope@edarsa.com.mx", "role": "ADMIN", "_sql_usuario_id": 15},
        unidad="CIENFUEGOS",
    )
    assert scope.access_denied is True
    assert scope.effective_server_ids == [request_resolver.NO_ACCESS_SENTINEL_SERVER_ID]


def test_p0_4_can_access_unit_metadata_allows_explicit_empresa_when_unrestricted(monkeypatch):
    monkeypatch.setattr(
        RBACSQLService,
        "get_permission_scope_by_code",
        staticmethod(lambda uid, code: {"permitido": True, "restriccion_sucursal": False}),
    )
    monkeypatch.setattr(
        RBACSQLService,
        "get_scope_assignment_state",
        staticmethod(lambda uid: {"server_assignment_count": 0, "branch_assignment_count": 0}),
    )
    monkeypatch.setattr(RBACSQLService, "_has_superadmin_role", staticmethod(lambda uid: False))
    monkeypatch.setattr(
        RBACSQLService,
        "can_access_empresa",
        staticmethod(lambda uid, eid: str(eid) == "3"),
    )

    base_meta = {
        "unidad_negocio_pk": "pk-3",
        "unidad_negocio_codigo": "CIENFUEGOS",
        "server_id": "srv-3",
        "unidad_activo": True,
        "servidor_activo": True,
        "active_units_on_server": 1,
    }
    assert RBACSQLService.can_access_unit_metadata(7, "COMERCIAL_VER", {**base_meta, "empresa_id": 3}) is True
    assert RBACSQLService.can_access_unit_metadata(7, "COMERCIAL_VER", {**base_meta, "empresa_id": 4}) is False
    assert RBACSQLService.can_access_unit_metadata(7, "COMERCIAL_VER", base_meta) is False


# ---------------------------------------------------------------------------
# F3-Core: 1 conexión SQL viva por operación + CERO caché de permisos
# ---------------------------------------------------------------------------

def test_f3_core_build_context_and_effective_permissions_reuse_single_connection_without_cache(monkeypatch):
    conn_opens = 0
    revoked = {"flag": False}

    class _CountingCursor:
        def __init__(self):
            self.description = []
            self._rows = []

        def execute(self, sql, params=None):
            if "FROM dbo.Usuario_RolesAsignacion ura" in sql and "NivelJerarquia" in sql:
                self.description = [("CodigoRol",), ("NombreRol",), ("NivelJerarquia",)]
                self._rows = [("TESORERIA", "Tesorería", 50)]
            elif "EffectiveCompanies" in sql:
                self.description = [("EmpresaID",)]
                self._rows = [(3,)]
            elif "FROM dbo.Usuario_SucursalesAsignacion" in sql:
                self.description = [("UsuarioID",), ("ServidorID",), ("SucursalCodigo",)]
                self._rows = []
            elif "FROM dbo.Usuario_ServidoresAsignacion" in sql:
                self.description = [("ServidorID",)]
                self._rows = [("srv-3",)]
            elif "UnidadNegocioID" in sql:
                self.description = [("UnidadNegocioID",)]
                self._rows = [("unit-3",)]
            elif "AS PermissionCode" in sql and "ura.UsuarioID = %s" in sql:
                self.description = [("PermissionCode",)]
                self._rows = [] if revoked["flag"] else [("TESORERIA_VER",), ("COMERCIAL_VER",)]
            elif "AS permitido" in sql and "SUPERADMIN" in sql:
                self.description = [("permitido",)]
                self._rows = []
            else:
                self.description = [("v",)]
                self._rows = []

        def fetchall(self):
            return list(self._rows)

    class _CountingConn:
        def cursor(self):
            return _CountingCursor()

    @contextmanager
    def fake_sql_connection(profile="default"):
        nonlocal conn_opens
        conn_opens += 1
        yield _CountingConn()

    monkeypatch.setattr(rbac_sql_mod, "sql_connection", fake_sql_connection)

    # 1) build_context: 5 consultas en EXACTAMENTE 1 conexión
    ctx = RBACSQLService.build_context(7)
    assert conn_opens == 1
    assert ctx["roles"] == [{"CodigoRol": "TESORERIA", "NombreRol": "Tesorería", "NivelJerarquia": 50}]
    assert ctx["empresas"] == [{"EmpresaID": 3}]
    assert ctx["servidores"] == [{"ServidorID": "srv-3"}]

    # 2) get_effective_permissions: 2-3 consultas en EXACTAMENTE 1 conexión
    perms_before = RBACSQLService.get_effective_permissions(7)
    assert conn_opens == 2
    assert perms_before == ["TESORERIA_VER", "COMERCIAL_VER"]

    # 3) Sin caché: al revocar en SQL, la siguiente llamada refleja la revocación inmediatamente
    revoked["flag"] = True
    perms_after = RBACSQLService.get_effective_permissions(7)
    assert conn_opens == 3
    assert perms_after == []
