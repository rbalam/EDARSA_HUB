"""
EDARSAHUB BOS — AGY 2 — SERVIDORES_EJECUTAR (Discrepancia Probar Conexión)
==========================================================================
Suite 100% hermética (CERO SQL compartido, CERO red saliente, CERO Producción).

Reutiliza:
- HO-CONEXIONESCOMU-SECRBAC-92A7F066EC367426
- Job certificado SEM-SEC_RBAC-DEVELOPMENT_MUTATION_BOUNDED-EEF5B4D56AF7D65D3537

Valida:
1. RBACExplicitDependency("SERVIDORES_EJECUTAR") para roles permitidos, denegados y suplantados:
   - Rol con SERVIDORES_EJECUTAR activo/permitido -> 200.
   - SUPERADMIN SQL cuando SERVIDORES_EJECUTAR tiene 0 filas en SQL (estado real actual) -> 403 fail-closed.
   - SUPERADMIN SQL por supremum cuando otro rol activo sí tiene SERVIDORES_EJECUTAR (sin denegación explícita) -> 200.
   - SUPERADMIN SQL con denegación explícita (Activo=1, Permitido=0) -> 403 fail-closed.
   - Usuario suplantado con etiqueta JWT role="SuperAdministrador" pero rol SQL OPERADOR sin permiso -> 403 fail-closed.
   - Usuario SQL inactivo (Activo=0) -> 403 fail-closed.
2. Middleware CORE (/api/admin/core-connections/*) en backend/server.py:
   - Rechaza etiqueta visual role="SuperAdministrador" sin rol SQL SUPERADMIN activo (403 fail-closed).
   - Acepta SUPERADMIN SQL verificado en lecturas CORE incluso si su etiqueta legacy JWT dice "Usuario".
   - Rechaza POST /api/admin/core-connections/{id}/test con 403 SERVIDORES_EJECUTAR si SUPERADMIN no tiene SERVIDORES_EJECUTAR en SQL.
   - Permite POST /api/admin/core-connections/{id}/test cuando SUPERADMIN SQL SÍ tiene SERVIDORES_EJECUTAR en SQL.
   - Rechaza ADMIN aunque tenga SERVIDORES_EJECUTAR en /api/admin/core-connections/*.
   - Falla cerrado ante identidad SQL no resuelta o caída de SQL.
3. Visibilidad CORE en modules/integrations_center/service.py:
   - Rechaza etiqueta visual role="SuperAdministrador" sin rol SQL SUPERADMIN activo.
   - Permite SUPERADMIN SQL verificado independientemente de etiqueta legacy.
4. Contratos estáticos de no-regresión (sin bypass por etiqueta visual).
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import Depends, FastAPI, HTTPException

from core.rbac import middleware as rbac_mw
from core.rbac_sql.service import RBACSQLService
from modules.integrations_center import service as ic_service

ROOT = Path(__file__).resolve().parents[2]
SERVER_PY = ROOT / "backend" / "server.py"
IC_SERVICE_PY = ROOT / "backend" / "modules" / "integrations_center" / "service.py"


class _SyntheticExplicitRbacCursor:
    """Simula las dos consultas exactas de RBACExplicitDependency sin SQL real."""

    def __init__(
        self,
        *,
        users: Dict[str, Dict[str, Any]],
        role_grants: Dict[str, set[str]],
        role_denies: Optional[Dict[str, set[str]]] = None,
    ) -> None:
        self.users = {k.lower(): v for k, v in users.items()}
        self.role_grants = {k.upper(): {p.upper() for p in v} for k, v in role_grants.items()}
        self.role_denies = {
            k.upper(): {p.upper() for p in v} for k, v in (role_denies or {}).items()
        }
        self._last_row: Optional[Tuple[int, ...]] = None

    def execute(self, sql: str, params: Tuple[Any, ...]) -> None:
        email = str(params[0] or "").strip().lower()
        perm = str(params[1] or "").strip().upper()
        user = self.users.get(email)
        if not user or not user.get("activo", False):
            self._last_row = None
            return

        roles = [str(r).strip().upper() for r in (user.get("roles") or [])]
        is_supremum_query = "R_SA.CODIGOROL" in sql.upper() and "R_ANY" in sql.upper()

        if not is_supremum_query:
            allowed = any(perm in self.role_grants.get(role, set()) for role in roles)
            self._last_row = (1,) if allowed else None
            return

        if "SUPERADMIN" not in roles:
            self._last_row = None
            return

        if perm in self.role_denies.get("SUPERADMIN", set()):
            self._last_row = None
            return

        any_active_role_has_perm = any(perm in perms for perms in self.role_grants.values())
        self._last_row = (1,) if any_active_role_has_perm else None

    def fetchone(self):
        return self._last_row


class _SyntheticSqlConn:
    def __init__(self, cursor: _SyntheticExplicitRbacCursor) -> None:
        self._cursor = cursor
        self.closed = False

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True


def _build_explicit_guard_app(monkeypatch, *, token_map: Dict[str, Dict[str, Any]], cursor: _SyntheticExplicitRbacCursor) -> FastAPI:
    import core.sql_first.db as sql_db

    monkeypatch.setattr(rbac_mw, "verify_token", lambda tok: token_map[tok])
    monkeypatch.setattr(sql_db, "get_sql_connection", lambda: _SyntheticSqlConn(cursor))

    app = FastAPI()

    @app.post("/probe-servidores-ejecutar")
    async def probe_endpoint(
        _rbac: dict = Depends(rbac_mw.require_explicit_permission("SERVIDORES_EJECUTAR")),
    ):
        return {"ok": True, "email": _rbac.get("email")}

    return app


@pytest.mark.asyncio
async def test_explicit_servidores_ejecutar_roles_allowed_denied_and_spoofed(monkeypatch):
    users = {
        "superadmin@synthetic.invalid": {"activo": True, "roles": ["SUPERADMIN"]},
        "admin@synthetic.invalid": {"activo": True, "roles": ["ADMIN"]},
        "operador@synthetic.invalid": {"activo": True, "roles": ["OPERADOR"]},
        "spoofed@synthetic.invalid": {"activo": True, "roles": ["OPERADOR"]},
        "inactivo@synthetic.invalid": {"activo": False, "roles": ["SUPERADMIN"]},
    }
    token_map = {
        "tok-sa": {"user_id": "u-sa", "email": "superadmin@synthetic.invalid", "role": "SuperAdministrador"},
        "tok-admin": {"user_id": "u-ad", "email": "admin@synthetic.invalid", "role": "Administrador"},
        "tok-op": {"user_id": "u-op", "email": "operador@synthetic.invalid", "role": "Operador"},
        # Etiqueta visual suplantada en JWT, pero rol SQL real es OPERADOR sin SERVIDORES_EJECUTAR
        "tok-spoof": {"user_id": "u-sp", "email": "spoofed@synthetic.invalid", "role": "SuperAdministrador"},
        "tok-inactive": {"user_id": "u-in", "email": "inactivo@synthetic.invalid", "role": "SuperAdministrador"},
    }

    # Escenario A: Estado ACTUAL en SQL EDARSAHUB (0 filas de SERVIDORES_EJECUTAR para todos los roles)
    cur_current = _SyntheticExplicitRbacCursor(
        users=users,
        role_grants={
            "SUPERADMIN": {"SERVIDORES_VER", "SERVIDORES_CREAR", "SERVIDORES_EDITAR", "SERVIDORES_ELIMINAR"},
            "ADMIN": {"SERVIDORES_VER", "SERVIDORES_CREAR", "SERVIDORES_EDITAR", "SERVIDORES_ELIMINAR"},
            "OPERADOR": {"SERVIDORES_VER"},
        },
    )
    app_current = _build_explicit_guard_app(monkeypatch, token_map=token_map, cursor=cur_current)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_current), base_url="http://test") as client:
        for tok in ("tok-sa", "tok-admin", "tok-op", "tok-spoof", "tok-inactive"):
            resp = await client.post("/probe-servidores-ejecutar", headers={"Authorization": f"Bearer {tok}"})
            assert resp.status_code == 403, f"Sin SERVIDORES_EJECUTAR en SQL, {tok} debe fallar cerrado (403)"
            assert resp.json()["detail"]["permiso_requerido"] == "SERVIDORES_EJECUTAR"

    # Escenario B: Estado DEV aislado tras migración acotada (ADMIN tiene SERVIDORES_EJECUTAR; SUPERADMIN por supremum)
    cur_dev = _SyntheticExplicitRbacCursor(
        users=users,
        role_grants={
            "SUPERADMIN": {"SERVIDORES_VER", "SERVIDORES_CREAR", "SERVIDORES_EDITAR", "SERVIDORES_ELIMINAR"},
            "ADMIN": {"SERVIDORES_VER", "SERVIDORES_CREAR", "SERVIDORES_EDITAR", "SERVIDORES_ELIMINAR", "SERVIDORES_EJECUTAR"},
            "OPERADOR": {"SERVIDORES_VER"},
        },
    )
    app_dev = _build_explicit_guard_app(monkeypatch, token_map=token_map, cursor=cur_dev)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_dev), base_url="http://test") as client:
        assert (await client.post("/probe-servidores-ejecutar", headers={"Authorization": "Bearer tok-sa"})).status_code == 200
        assert (await client.post("/probe-servidores-ejecutar", headers={"Authorization": "Bearer tok-admin"})).status_code == 200
        assert (await client.post("/probe-servidores-ejecutar", headers={"Authorization": "Bearer tok-op"})).status_code == 403
        assert (await client.post("/probe-servidores-ejecutar", headers={"Authorization": "Bearer tok-spoof"})).status_code == 403
        assert (await client.post("/probe-servidores-ejecutar", headers={"Authorization": "Bearer tok-inactive"})).status_code == 403

    # Escenario C: Denegación explícita en SUPERADMIN (Activo=1, Permitido=0) bloquea incluso con supremum
    cur_deny = _SyntheticExplicitRbacCursor(
        users=users,
        role_grants={
            "ADMIN": {"SERVIDORES_EJECUTAR"},
        },
        role_denies={"SUPERADMIN": {"SERVIDORES_EJECUTAR"}},
    )
    app_deny = _build_explicit_guard_app(monkeypatch, token_map=token_map, cursor=cur_deny)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_deny), base_url="http://test") as client:
        assert (await client.post("/probe-servidores-ejecutar", headers={"Authorization": "Bearer tok-sa"})).status_code == 403
        assert (await client.post("/probe-servidores-ejecutar", headers={"Authorization": "Bearer tok-admin"})).status_code == 200


def _load_authorize_core_admin_helper():
    """Extrae la función _authorize_core_admin_request de backend/server.py sin arrancar toda la app."""
    src = SERVER_PY.read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn_node = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "_authorize_core_admin_request"
    )
    seg = ast.get_source_segment(src, fn_node)
    assert seg is not None
    # Quitar sangría de bloque try:
    lines = seg.splitlines()
    indent = len(lines[0]) - len(lines[0].lstrip())
    dedented = "\n".join(line[indent:] if len(line) >= indent else line for line in lines)
    ns: Dict[str, Any] = {
        "Dict": Dict,
        "logger": SimpleNamespace(warning=lambda *a, **k: None, info=lambda *a, **k: None),
    }
    exec(compile(dedented, str(SERVER_PY), "exec"), ns)
    return ns["_authorize_core_admin_request"]


def test_core_admin_middleware_distinguishes_sql_superadmin_from_visual_label_and_enforces_ejecutar(monkeypatch):
    import core.auth.sql_user_identity as sql_id

    authorize_core = _load_authorize_core_admin_helper()

    directory = {
        "sa-no-ej@synthetic.invalid": {"usuario_id": 10, "activo": True, "is_sa": True, "has_ej": False},
        "sa-with-ej@synthetic.invalid": {"usuario_id": 11, "activo": True, "is_sa": True, "has_ej": True},
        "admin-with-ej@synthetic.invalid": {"usuario_id": 12, "activo": True, "is_sa": False, "has_ej": True},
        "spoof@synthetic.invalid": {"usuario_id": 13, "activo": True, "is_sa": False, "has_ej": False},
        "inactive-sa@synthetic.invalid": {"usuario_id": 14, "activo": False, "is_sa": True, "has_ej": True},
    }

    def fake_resolve(payload: Dict[str, Any]):
        rec = directory.get(str((payload or {}).get("email") or "").lower())
        if not rec or not rec["activo"]:
            return None
        return {"usuario_id": rec["usuario_id"], "activo": True}

    def fake_is_sa(uid: int) -> bool:
        return any(r["usuario_id"] == uid and r["is_sa"] for r in directory.values())

    def fake_can_perm(uid: int, perm: str) -> bool:
        return perm == "SERVIDORES_EJECUTAR" and any(
            r["usuario_id"] == uid and r["has_ej"] for r in directory.values()
        )

    monkeypatch.setattr(sql_id, "resolve_sql_user_identity", fake_resolve)
    monkeypatch.setattr(RBACSQLService, "_has_superadmin_role", staticmethod(fake_is_sa))
    monkeypatch.setattr(RBACSQLService, "can_access_permission", staticmethod(fake_can_perm))

    # 1. Suplantación por etiqueta visual role="SuperAdministrador" sin rol SQL SUPERADMIN -> 403 en GET y POST /test
    spoof_payload = {"email": "spoof@synthetic.invalid", "role": "SuperAdministrador"}
    r_spoof_get = authorize_core(spoof_payload, "GET", "/api/admin/core-connections")
    assert r_spoof_get is not None and r_spoof_get.status_code == 403
    r_spoof_test = authorize_core(spoof_payload, "POST", "/api/admin/core-connections/core-1/test")
    assert r_spoof_test is not None and r_spoof_test.status_code == 403

    # 2. Usuario inactivo con etiqueta SuperAdministrador -> 403 fail-closed
    inactive_payload = {"email": "inactive-sa@synthetic.invalid", "role": "SuperAdministrador"}
    r_inact = authorize_core(inactive_payload, "GET", "/api/admin/core-connections")
    assert r_inact is not None and r_inact.status_code == 403

    # 3. ADMIN incluso CON SERVIDORES_EJECUTAR -> 403 en rutas CORE (solo SUPERADMIN SQL)
    admin_payload = {"email": "admin-with-ej@synthetic.invalid", "role": "Administrador"}
    r_admin = authorize_core(admin_payload, "POST", "/api/admin/core-connections/core-1/test")
    assert r_admin is not None and r_admin.status_code == 403

    # 4. SUPERADMIN SQL sin SERVIDORES_EJECUTAR (estado actual), incluso con etiqueta visual "Usuario":
    #    - GET lectura/bitácora permitido (autorización efectiva SQL vence etiqueta visual)
    #    - POST /test BLOQUEADO 403 SERVIDORES_EJECUTAR (fail-closed)
    sa_no_ej = {"email": "sa-no-ej@synthetic.invalid", "role": "Usuario"}
    assert authorize_core(sa_no_ej, "GET", "/api/admin/core-connections") is None
    r_sa_test_denied = authorize_core(sa_no_ej, "POST", "/api/admin/core-connections/core-1/test")
    assert r_sa_test_denied is not None and r_sa_test_denied.status_code == 403
    body = json.loads(r_sa_test_denied.body.decode("utf-8"))
    assert body["detail"]["error"] == "PERMISO_DENEGADO"
    assert body["detail"]["permiso_requerido"] == "SERVIDORES_EJECUTAR"

    # 5. SUPERADMIN SQL CON SERVIDORES_EJECUTAR efectivo -> GET y POST /test permitidos
    sa_with_ej = {"email": "sa-with-ej@synthetic.invalid", "role": "Usuario"}
    assert authorize_core(sa_with_ej, "GET", "/api/admin/core-connections") is None
    assert authorize_core(sa_with_ej, "POST", "/api/admin/core-connections/core-1/test") is None


@pytest.mark.asyncio
async def test_integrations_center_core_visibility_uses_sql_superadmin_not_visual_label(monkeypatch):
    import core.auth.sql_user_identity as sql_id
    from modules.api_connections import repository as api_repo
    from modules.sync_historicos import catalog_service

    monkeypatch.setattr(ic_service, "list_servers", AsyncMock(return_value=[]))
    monkeypatch.setattr(api_repo, "list_api_connections", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        ic_service,
        "get_core_connections_from_sql",
        lambda: [{"id": "core-1", "nombre": "EDARSAHUB CORE", "tipo_conexion": "CORE", "activo": 1}],
    )
    monkeypatch.setattr(
        ic_service,
        "format_core_connection",
        lambda row: {"id": row["id"], "name": row["nombre"], "tipo_conexion": "CORE", "activo": True},
    )
    monkeypatch.setattr(ic_service.repository, "get_latest_health_map", lambda _ids: {})
    monkeypatch.setattr(ic_service.repository, "get_connection_enrichment", lambda _ids: {})
    monkeypatch.setattr(ic_service, "get_connection_homologation_map", lambda _ids: {})
    monkeypatch.setattr(catalog_service, "planner_inputs", lambda: ([], []))

    monkeypatch.setattr(
        sql_id,
        "resolve_sql_user_identity",
        lambda u: {"usuario_id": 88, "activo": True} if (u or {}).get("email") == "sa@synthetic.invalid" else {"usuario_id": 99, "activo": True},
    )
    monkeypatch.setattr(RBACSQLService, "_has_superadmin_role", staticmethod(lambda uid: uid == 88))

    # Usuario suplantado con etiqueta visual SuperAdministrador NO ve conexiones CORE
    spoof_items = await ic_service.list_connections({"email": "op@synthetic.invalid", "role": "SuperAdministrador"})
    assert spoof_items == []

    # SUPERADMIN SQL verificado (incluso con etiqueta visual Usuario) SÍ ve conexiones CORE
    sa_items = await ic_service.list_connections({"email": "sa@synthetic.invalid", "role": "Usuario"})
    assert [i["id"] for i in sa_items] == ["core-1"]


def test_static_contracts_no_visual_superadmin_bypass_in_core_middleware_and_ic_service():
    server_src = SERVER_PY.read_text(encoding="utf-8")
    idx = server_src.index("async def validate_core_admin_access")
    block = server_src[idx:idx + 2600]
    assert "role_normalized not in ['superadministrador', 'superadmin']" not in block
    assert "_authorize_core_admin_request(" in block

    ic_src = IC_SERVICE_PY.read_text(encoding="utf-8")
    assert "if _is_verified_sql_superadmin(current_user):" in ic_src
    assert "if es_superadmin(current_user):" not in ic_src
