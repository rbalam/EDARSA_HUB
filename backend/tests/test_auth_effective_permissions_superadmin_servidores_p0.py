"""
EDARSAHUB BOS — Incidente P0: SUPERADMIN bloqueado en Servidores Universales
============================================================================
Suite hermética de regresión para:
- Resolución canónica de identidad SQL en _build_effective_permissions_payload()
  reutilizando core.auth.sql_user_identity.resolve_sql_user_identity.
- Coherencia RBAC entre /api/auth/me/effective-permissions,
  /api/auth/me/menu-permissions y autorización de SERVIDORES_VER.
- Perfiles: SUPERADMIN SQL, ADMIN con permiso, ADMIN sin permiso, operador sin
  permiso (incluso con role_legacy='SuperAdministrador'), usuarios de distintas
  empresas (aislamiento cross-company), identidad inactiva/no resuelta (403
  SQL_IDENTITY_UNRESOLVED), backend SQL caído (503 RBAC_BACKEND_UNAVAILABLE) y
  sesión caducada/revocada (401).
- Garantía de cero exposición de contraseñas o credenciales.

100% hermética: CERO conexiones SQL reales, CERO red saliente, CERO cambios
en Producción.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from modules.auth import routes as auth_routes
from core.rbac_sql.service import RBACSQLService

ROOT = Path(__file__).resolve().parents[2]
AUTH_ROUTES_PY = ROOT / "backend" / "modules" / "auth" / "routes.py"
SERVIDORES_UTILS_JS = ROOT / "frontend" / "src" / "pages" / "servidoresUtils.js"
SERVIDORES_PAGE_JS = ROOT / "frontend" / "src" / "pages" / "Servidores.js"


SYNTHETIC_DIRECTORY: Dict[str, Dict[str, Any]] = {
    "superadmin-no-uid@synthetic.invalid": {
        "usuario_id": 1001,
        "public_uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
        "email": "superadmin-no-uid@synthetic.invalid",
        "activo": True,
        "roles": [
            {"CodigoRol": "SUPERADMIN", "NombreRol": "SuperAdministrador", "NivelJerarquia": 100}
        ],
        "permissions": [
            "servidores_VER",
            "servidores_CREAR",
            "servidores_EDITAR",
            "servidores_ELIMINAR",
        ],
        "empresas": [{"EmpresaID": 10}, {"EmpresaID": 20}],
        "servidores": [{"ServidorID": "11111111-1111-4111-8111-111111111110"}],
        "sucursales": [],
        "unidades_negocio": [],
    },
    "superadmin-no-puuid@synthetic.invalid": {
        "usuario_id": 1037,
        "public_uuid": None,
        "email": "superadmin-no-puuid@synthetic.invalid",
        "activo": True,
        "roles": [
            {"CodigoRol": "SUPERADMIN", "NombreRol": "SuperAdministrador", "NivelJerarquia": 100}
        ],
        "permissions": ["servidores_VER", "servidores_CREAR"],
        "empresas": [],
        "servidores": [],
        "sucursales": [],
        "unidades_negocio": [],
    },
    "admin-emp10-auth@synthetic.invalid": {
        "usuario_id": 1002,
        "public_uuid": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2",
        "email": "admin-emp10-auth@synthetic.invalid",
        "activo": True,
        "roles": [
            {"CodigoRol": "ADMIN", "NombreRol": "Administrador", "NivelJerarquia": 90}
        ],
        "permissions": ["servidores_VER", "servidores_EDITAR"],
        "empresas": [{"EmpresaID": 10}],
        "servidores": [{"ServidorID": "11111111-1111-4111-8111-111111111110"}],
        "sucursales": [{"ServidorID": "11111111-1111-4111-8111-111111111110", "SucursalCodigo": "0021"}],
        "unidades_negocio": [{"UnidadNegocioID": "u-emp10"}],
    },
    "admin-emp20-no-serv@synthetic.invalid": {
        "usuario_id": 1003,
        "public_uuid": "cccccccc-cccc-4ccc-8ccc-ccccccccccc3",
        "email": "admin-emp20-no-serv@synthetic.invalid",
        "activo": True,
        "roles": [
            {"CodigoRol": "ADMIN", "NombreRol": "Administrador", "NivelJerarquia": 90}
        ],
        "permissions": ["COMERCIAL_VER"],
        "empresas": [{"EmpresaID": 20}],
        "servidores": [{"ServidorID": "22222222-2222-4222-8222-222222222220"}],
        "sucursales": [],
        "unidades_negocio": [{"UnidadNegocioID": "u-emp20"}],
    },
    "operador-spoof-text@synthetic.invalid": {
        "usuario_id": 1004,
        "public_uuid": "dddddddd-dddd-4ddd-8ddd-ddddddddddd4",
        "email": "operador-spoof-text@synthetic.invalid",
        "activo": True,
        "roles": [
            {"CodigoRol": "OPERADOR", "NombreRol": "Operador", "NivelJerarquia": 20}
        ],
        "permissions": ["COMERCIAL_VER"],
        "empresas": [{"EmpresaID": 10}],
        "servidores": [],
        "sucursales": [],
        "unidades_negocio": [],
    },
    "inactivo-superadmin@synthetic.invalid": {
        "usuario_id": 1005,
        "public_uuid": "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee5",
        "email": "inactivo-superadmin@synthetic.invalid",
        "activo": False,
        "roles": [
            {"CodigoRol": "SUPERADMIN", "NombreRol": "SuperAdministrador", "NivelJerarquia": 100}
        ],
        "permissions": ["servidores_VER"],
        "empresas": [],
        "servidores": [],
        "sucursales": [],
        "unidades_negocio": [],
    },
}


def _record_by_uid(uid: int) -> Dict[str, Any] | None:
    for item in SYNTHETIC_DIRECTORY.values():
        if item["usuario_id"] == uid:
            return item
    return None


def _install_hermetic_sql_rbac(monkeypatch, *, raise_sql_error: bool = False):
    def fake_resolve_identity(current_user: Dict[str, Any]):
        email = str((current_user or {}).get("email") or "").strip().lower()
        puuid = str(
            (current_user or {}).get("public_uuid")
            or (current_user or {}).get("PublicUUID")
            or (current_user or {}).get("id")
            or ""
        ).strip().lower()
        for rec in SYNTHETIC_DIRECTORY.values():
            if (email and rec["email"].lower() == email) or (
                puuid and rec["public_uuid"] and rec["public_uuid"].lower() == puuid
            ):
                if not rec["activo"]:
                    return None
                return {
                    "usuario_id": rec["usuario_id"],
                    "public_uuid": rec["public_uuid"],
                    "email": rec["email"],
                    "activo": True,
                }
        return None

    def fake_build_context(uid: int):
        if raise_sql_error:
            raise RuntimeError("SQL_CONNECTION_TIMEOUT_SIMULATED")
        rec = _record_by_uid(uid) or {}
        return {
            "roles": list(rec.get("roles") or []),
            "empresas": list(rec.get("empresas") or []),
            "sucursales": list(rec.get("sucursales") or []),
            "servidores": list(rec.get("servidores") or []),
            "unidades_negocio": list(rec.get("unidades_negocio") or []),
            "source": "SQL_CANONICO_SYS_USUARIOS_USUARIO_ROLES",
        }

    def fake_get_effective_permissions(uid: int):
        if raise_sql_error:
            raise RuntimeError("SQL_CONNECTION_TIMEOUT_SIMULATED")
        rec = _record_by_uid(uid) or {}
        return list(rec.get("permissions") or [])

    class _FakeContextService:
        def get_user_context(self, _current_user):
            return {"roles_contexto": [], "permisos_efectivos": []}

    monkeypatch.setattr(auth_routes, "resolve_sql_user_identity", fake_resolve_identity)
    monkeypatch.setattr(RBACSQLService, "build_context", staticmethod(fake_build_context))
    monkeypatch.setattr(
        RBACSQLService,
        "get_effective_permissions",
        staticmethod(fake_get_effective_permissions),
    )
    import modules.rbac_context_sql.context_service as rcs_mod
    monkeypatch.setattr(rcs_mod, "RBACContextService", _FakeContextService)


def _build_auth_app(current_user_dep) -> FastAPI:
    app = FastAPI()
    app.include_router(auth_routes.router, prefix="/api")
    app.dependency_overrides[auth_routes.get_user_dual] = current_user_dep
    return app


@pytest.mark.asyncio
async def test_superadmin_without_direct_usuario_id_resolves_canonically_and_gets_servidores_ver(monkeypatch):
    _install_hermetic_sql_rbac(monkeypatch)
    # Simula dict de sesión sin usuario_id ni UsuarioID directos, con campo sensible que no debe filtrarse
    async def _dep():
        return {
            "id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
            "email": "superadmin-no-uid@synthetic.invalid",
            "role": "SUPERADMIN",
            "password_hash": "SECRET_BCRYPT_DO_NOT_LEAK",
        }

    app = _build_auth_app(_dep)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        eff_resp = await client.get("/api/auth/me/effective-permissions")
        menu_resp = await client.get("/api/auth/me/menu-permissions")

    assert eff_resp.status_code == 200
    assert menu_resp.status_code == 200

    eff = eff_resp.json()
    menu = menu_resp.json()

    assert eff["identity_resolved"] is True
    assert eff["usuario_id"] == 1001
    assert eff["source"] == "RBAC_SQL_CANONICAL"
    assert "SERVIDORES_VER" in eff["permissions_flat"]
    assert any(r["codigo"] == "SUPERADMIN" and r["nivel_jerarquia"] == 100 for r in eff["roles"])
    assert menu["permisos_modulos"]["servidores"] is True
    assert "SERVIDORES_VER" in menu["permisos_funcionales"]
    # Ninguna credencial o password expuesta
    assert "SECRET_BCRYPT_DO_NOT_LEAK" not in eff_resp.text
    assert "SECRET_BCRYPT_DO_NOT_LEAK" not in menu_resp.text


@pytest.mark.asyncio
async def test_superadmin_without_public_uuid_still_resolves_and_accesses_servidores(monkeypatch):
    _install_hermetic_sql_rbac(monkeypatch)

    async def _dep():
        return {
            "id": "1037",
            "email": "superadmin-no-puuid@synthetic.invalid",
            "role": "SuperAdministrador",
        }

    app = _build_auth_app(_dep)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        eff_resp = await client.get("/api/auth/me/effective-permissions")
        menu_resp = await client.get("/api/auth/me/menu-permissions")

    assert eff_resp.status_code == 200
    assert eff_resp.json()["usuario_id"] == 1037
    assert "SERVIDORES_VER" in eff_resp.json()["permissions_flat"]
    assert menu_resp.status_code == 200
    assert menu_resp.json()["permisos_modulos"]["servidores"] is True


@pytest.mark.asyncio
async def test_admin_authorized_vs_admin_without_permission_and_cross_company_isolation(monkeypatch):
    _install_hermetic_sql_rbac(monkeypatch)

    # 1. ADMIN Empresa 10 CON SERVIDORES_VER
    async def _admin_emp10():
        return {"email": "admin-emp10-auth@synthetic.invalid", "role": "Administrador"}

    app_10 = _build_auth_app(_admin_emp10)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_10), base_url="http://test") as client:
        eff10 = (await client.get("/api/auth/me/effective-permissions")).json()
        menu10 = (await client.get("/api/auth/me/menu-permissions")).json()

    assert "SERVIDORES_VER" in eff10["permissions_flat"]
    assert menu10["permisos_modulos"]["servidores"] is True
    assert eff10["scope"]["empresas_ids"] == ["10"]
    assert "20" not in eff10["scope"]["empresas_ids"]
    assert eff10["scope"]["tiene_acceso_global"] is False

    # 2. ADMIN Empresa 20 SIN SERVIDORES_VER
    async def _admin_emp20():
        return {"email": "admin-emp20-no-serv@synthetic.invalid", "role": "Administrador"}

    app_20 = _build_auth_app(_admin_emp20)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_20), base_url="http://test") as client:
        eff20 = (await client.get("/api/auth/me/effective-permissions")).json()
        menu20 = (await client.get("/api/auth/me/menu-permissions")).json()

    assert "SERVIDORES_VER" not in eff20["permissions_flat"]
    assert menu20["permisos_modulos"]["servidores"] is False
    assert eff20["scope"]["empresas_ids"] == ["20"]
    assert "10" not in eff20["scope"]["empresas_ids"]


@pytest.mark.asyncio
async def test_operator_with_spoofed_superadministrador_legacy_text_is_blocked(monkeypatch):
    _install_hermetic_sql_rbac(monkeypatch)

    # Incluso si el campo legacy 'role' trae el texto "SuperAdministrador",
    # SQL RBAC solo tiene OPERADOR sin SERVIDORES_VER -> bloqueado.
    async def _spoofed_op():
        return {
            "id": "dddddddd-dddd-4ddd-8ddd-ddddddddddd4",
            "email": "operador-spoof-text@synthetic.invalid",
            "role": "SuperAdministrador",
        }

    app = _build_auth_app(_spoofed_op)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        eff = (await client.get("/api/auth/me/effective-permissions")).json()
        menu = (await client.get("/api/auth/me/menu-permissions")).json()

    assert [r["codigo"] for r in eff["roles"]] == ["OPERADOR"]
    assert "SERVIDORES_VER" not in eff["permissions_flat"]
    assert menu["permisos_modulos"]["servidores"] is False


@pytest.mark.asyncio
async def test_inactive_or_unresolved_sql_identity_fails_closed_403(monkeypatch):
    _install_hermetic_sql_rbac(monkeypatch)

    for email in ("inactivo-superadmin@synthetic.invalid", "desconocido@synthetic.invalid"):
        async def _dep(e=email):
            return {"email": e, "role": "SuperAdministrador"}

        app = _build_auth_app(_dep)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            eff_resp = await client.get("/api/auth/me/effective-permissions")
            menu_resp = await client.get("/api/auth/me/menu-permissions")

        assert eff_resp.status_code == 403
        assert eff_resp.json()["detail"]["error_code"] == "SQL_IDENTITY_UNRESOLVED"
        assert menu_resp.status_code == 403
        assert menu_resp.json()["detail"]["error_code"] == "SQL_IDENTITY_UNRESOLVED"


@pytest.mark.asyncio
async def test_sql_backend_outage_returns_503_not_fake_missing_permission(monkeypatch):
    _install_hermetic_sql_rbac(monkeypatch, raise_sql_error=True)

    async def _dep():
        return {
            "id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1",
            "email": "superadmin-no-uid@synthetic.invalid",
            "role": "SuperAdministrador",
        }

    app = _build_auth_app(_dep)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        eff_resp = await client.get("/api/auth/me/effective-permissions")
        menu_resp = await client.get("/api/auth/me/menu-permissions")

    assert eff_resp.status_code == 503
    assert eff_resp.json()["detail"]["error_code"] == "RBAC_BACKEND_UNAVAILABLE"
    assert menu_resp.status_code == 503
    assert menu_resp.json()["detail"]["error_code"] == "RBAC_BACKEND_UNAVAILABLE"


@pytest.mark.asyncio
async def test_expired_session_returns_401():
    async def _expired():
        raise HTTPException(status_code=401, detail="Sesión revocada o expirada")

    app = _build_auth_app(_expired)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        eff_resp = await client.get("/api/auth/me/effective-permissions")
        menu_resp = await client.get("/api/auth/me/menu-permissions")

    assert eff_resp.status_code == 401
    assert menu_resp.status_code == 401


def test_contract_routes_reuses_canonical_identity_resolver_and_no_legacy_rbac_fallback():
    src = AUTH_ROUTES_PY.read_text(encoding="utf-8")
    assert "from core.auth.sql_user_identity import resolve_sql_user_identity" in src
    assert "resolve_sql_user_identity(current_user)" in src
    assert "get_rbac_user_permissions" not in src
    assert "SQL_IDENTITY_UNRESOLVED" in src
    assert "RBAC_BACKEND_UNAVAILABLE" in src


def test_contract_frontend_servidores_distinguishes_auth_identity_backend_and_permission_states():
    if not SERVIDORES_UTILS_JS.exists():
        pytest.skip("servidoresUtils.js no presente en este árbol")
    utils_src = SERVIDORES_UTILS_JS.read_text(encoding="utf-8")
    page_src = SERVIDORES_PAGE_JS.read_text(encoding="utf-8")
    # No autorizar mediante el texto display "SuperAdministrador"
    assert "SUPERADMINISTRADOR" not in utils_src
    # Clasificación explícita de los 4 estados
    for token in (
        "classifyServidoresPermissionsError",
        "session_expired",
        "identity_unresolved",
        "backend_unavailable",
        "permission_denied",
    ):
        assert token in utils_src
    assert "classifyServidoresPermissionsError" in page_src
    assert "servidores-retry-permissions-btn" in page_src
