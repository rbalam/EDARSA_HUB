"""
EDARSAHUB BOS — P0 Visibilidad Operativa de Servidores
======================================================
Pruebas HTTP herméticas de regresión para:
1. Exclusión fail-closed de servidores con visible_en_operaciones=False (o nulo/omitido)
   en GET /api/dashboard/servers-configured.
2. Preservación de visibilidad administrativa de servidores ocultos en Operaciones
   mediante GET /api/servers y GET /api/servers/{server_id}.
3. Actualización de visibilidad operativa (False <-> True) mediante PUT /api/servers/{server_id}
   sin falsos errores HTTP 404 (incluyendo resolución por ID canónico y legacy),
   preservando guardas RBAC, CORE, homologación operativa y semántica de error SQL 503.

GARANTÍA DE AISLAMIENTO:
- 100% hermética: CERO conexiones SQL reales, CERO MongoDB, CERO red saliente.
- Compatible con tools/mirror_sync/hermetic_pytest_plugin.py (EDARSAHUB_PYTEST_HERMETIC=1).
"""

from __future__ import annotations

import asyncio
import copy
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Set
from unittest.mock import AsyncMock

import httpx
import jwt
import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.append(str(BACKEND))

import core.auth.sql_user_identity as sql_id
from core import security as core_security
from core import server_registry
from core.connections import operational_scope
from core.rbac_sql.service import RBACSQLService
from core.sql_first import db as sql_first_db
import server as srv


SRV_VISIBLE_ID = "11111111-1111-4111-8111-111111111101"
SRV_HIDDEN_ID = "22222222-2222-4222-8222-222222222202"
SRV_HIDDEN_LEGACY = "legacy-hidden-srv-002"
SRV_UNMAPPED_ID = "33333333-3333-4333-8333-333333333303"
SRV_NULL_VIS_ID = "44444444-4444-4444-8444-444444444404"
SRV_UNCONFIG_ID = "55555555-5555-4555-8555-555555555505"
SRV_INACTIVE_ID = "66666666-6666-4666-8666-666666666606"
SRV_CORE_ID = "99999999-9999-4999-8999-999999999909"
SRV_MISSING_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def _make_server_record(
    server_id: str,
    name: str,
    *,
    visible_en_operaciones: Any = False,
    visible_en_listado: bool = True,
    active: bool = True,
    queries_configured: bool = True,
    tipo_conexion: str = "DATA_SOURCE",
    es_editable_ui: bool = True,
    mongodb_id: Optional[str] = None,
    empresa_id: Optional[int] = 10,
) -> Dict[str, Any]:
    return {
        "id": server_id,
        "mongodb_id": mongodb_id,
        "name": name,
        "nombre": name,
        "host": "synthetic-server.invalid",
        "port": 1433,
        "database": "SYNTHETIC_DB",
        "database_name": "SYNTHETIC_DB",
        "username": "synthetic_ro",
        "password": "********",
        "api_url": "",
        "api_key": "",
        "system_type": "MPRO",
        "system_type_normalized": "MPRO",
        "date_calculation_method": "inventory_dates",
        "sucursales": ["0021"],
        "tipos_movimiento": [],
        "categorias": [],
        "departamentos": [],
        "query_inventario": {"sql": "SELECT 1"} if queries_configured else None,
        "query_ventas": {"sql": "SELECT 1"} if queries_configured else None,
        "query_movimientos": {"sql": "SELECT 1"} if queries_configured else None,
        "queries_configured": queries_configured,
        "visible_en_operaciones": visible_en_operaciones,
        "visible_en_listado": visible_en_listado,
        "active": active,
        "activo": active,
        "empresa_id": str(empresa_id) if empresa_id is not None else None,
        "EmpresaID": empresa_id,
        "created_at": datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc),
        "tipo_conexion": tipo_conexion,
        "es_editable_ui": es_editable_ui,
        "es_eliminable_ui": tipo_conexion != "CORE",
        "uso_sistema": "CORE_DB" if tipo_conexion == "CORE" else None,
        "config_origin": "EDARSAHUB_SQL",
        "password_configured": True,
        "api_key_configured": False,
        "warnings": [],
    }


class _SyntheticVisibilityStore:
    """Almacén SQL en memoria para pruebas HTTP herméticas de visibilidad operativa."""

    def __init__(self) -> None:
        self.servers: Dict[str, Dict[str, Any]] = {}
        self.mapped_server_ids: Set[str] = {SRV_VISIBLE_ID.lower(), SRV_HIDDEN_ID.lower()}
        self.user_permissions: Dict[str, Set[str]] = {
            "admin@synthetic.invalid": {"SERVIDORES_VER", "SERVIDORES_EDITAR"},
            "viewer@synthetic.invalid": {"SERVIDORES_VER"},
            "noperms@synthetic.invalid": set(),
        }
        self.users: Dict[str, Dict[str, Any]] = {
            "admin@synthetic.invalid": {
                "id": "u-admin-1",
                "usuario_id": 8,
                "UsuarioID": 8,
                "public_uuid": "00000000-0000-4000-8000-000000000008",
                "email": "admin@synthetic.invalid",
                "name": "Admin Synthetic",
                "role": "SuperAdministrador",
                "active": True,
                "superadmin": True,
            },
            "viewer@synthetic.invalid": {
                "id": "u-viewer-2",
                "usuario_id": 21,
                "UsuarioID": 21,
                "public_uuid": "00000000-0000-4000-8000-000000000021",
                "email": "viewer@synthetic.invalid",
                "name": "Viewer Synthetic",
                "role": "Operador",
                "active": True,
                "superadmin": False,
            },
            "noperms@synthetic.invalid": {
                "id": "u-noperms-3",
                "usuario_id": 22,
                "UsuarioID": 22,
                "public_uuid": "00000000-0000-4000-8000-000000000022",
                "email": "noperms@synthetic.invalid",
                "name": "NoPerms Synthetic",
                "role": "Usuario",
                "active": True,
                "superadmin": False,
            },
        }
        self.fail_next_preread_sql = False
        self.seed_defaults()

    def seed_defaults(self) -> None:
        records = [
            _make_server_record(
                SRV_VISIBLE_ID,
                "POS Visible Operativo",
                visible_en_operaciones=True,
                visible_en_listado=True,
                active=True,
                queries_configured=True,
            ),
            _make_server_record(
                SRV_HIDDEN_ID,
                "POS Oculto en Operaciones",
                visible_en_operaciones=False,
                visible_en_listado=True,
                active=True,
                queries_configured=True,
                mongodb_id=SRV_HIDDEN_LEGACY,
            ),
            _make_server_record(
                SRV_UNMAPPED_ID,
                "POS Oculto Sin Unidad",
                visible_en_operaciones=False,
                visible_en_listado=True,
                active=True,
                queries_configured=True,
            ),
            _make_server_record(
                SRV_UNCONFIG_ID,
                "POS Sin Queries",
                visible_en_operaciones=True,
                visible_en_listado=True,
                active=True,
                queries_configured=False,
            ),
            _make_server_record(
                SRV_INACTIVE_ID,
                "POS Inactivo",
                visible_en_operaciones=True,
                visible_en_listado=True,
                active=False,
                queries_configured=True,
            ),
            _make_server_record(
                SRV_CORE_ID,
                "EDARSAHUB CORE",
                visible_en_operaciones=False,
                visible_en_listado=False,
                active=True,
                queries_configured=False,
                tipo_conexion="CORE",
                es_editable_ui=False,
            ),
        ]
        for rec in records:
            self.servers[rec["id"].lower()] = rec

    def find_by_id(self, server_id: str, include_inactive: bool = False) -> Optional[Dict[str, Any]]:
        if self.fail_next_preread_sql:
            self.fail_next_preread_sql = False
            raise server_registry.ServerRegistrySQLError("SIMULATED_SQL_UNAVAILABLE")
        key = str(server_id or "").strip().lower()
        for rec in self.servers.values():
            if rec["id"].lower() == key or str(rec.get("mongodb_id") or "").lower() == key:
                if not include_inactive and not rec.get("active", False):
                    return None
                return copy.deepcopy(rec)
        return None

    def list_rows(
        self,
        *,
        filter_active: bool = True,
        filter_visible_listado: bool = True,
        exclude_core: bool = True,
    ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for rec in self.servers.values():
            if filter_active and not rec.get("active", False):
                continue
            if filter_visible_listado and not rec.get("visible_en_listado", True):
                continue
            if exclude_core and rec.get("tipo_conexion") == "CORE":
                continue
            out.append(copy.deepcopy(rec))
        return out

    def apply_update_sql(self, query: str, params: tuple) -> bool:
        upper = " ".join(query.split()).upper()
        if "UPDATE SERVIDORES_CONEXIONES" not in upper:
            return False
        target_id = str(params[-2]).strip().lower()
        target_legacy = str(params[-1]).strip().lower()
        record = None
        for rec in self.servers.values():
            if rec["id"].lower() == target_id or str(rec.get("mongodb_id") or "").lower() == target_legacy:
                record = rec
                break
        if record is None:
            return False

        set_clause = query.split("SET", 1)[1].split("WHERE", 1)[0]
        assignments = [seg.strip() for seg in set_clause.split(",") if "=" in seg]
        for idx, assignment in enumerate(assignments):
            col = assignment.split("=", 1)[0].strip().lower()
            val = params[idx]
            if col == "visible_en_operaciones":
                record["visible_en_operaciones"] = bool(val)
            elif col == "visible_en_listado":
                record["visible_en_listado"] = bool(val)
            elif col == "nombre":
                record["name"] = val
                record["nombre"] = val
            elif col == "activo":
                record["active"] = bool(val)
                record["activo"] = bool(val)
        return True


class _SyntheticRbacCursor:
    def __init__(self, store: _SyntheticVisibilityStore) -> None:
        self._store = store
        self._row = None

    def execute(self, _sql: str, params: tuple = ()) -> None:
        email = str(params[0]).strip().lower() if len(params) >= 1 else ""
        permiso = str(params[1]).strip().upper() if len(params) >= 2 else ""
        allowed = self._store.user_permissions.get(email, set())
        self._row = (1,) if permiso in allowed else None

    def fetchone(self):
        return self._row


class _SyntheticRbacConn:
    def __init__(self, store: _SyntheticVisibilityStore) -> None:
        self._store = store

    def cursor(self, *_args, **_kwargs):
        return _SyntheticRbacCursor(self._store)

    def close(self) -> None:
        return None


def _issue_bearer(user: Dict[str, Any]) -> Dict[str, str]:
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": user["id"],
            "user_id": user["id"],
            "usuario_id": user["usuario_id"],
            "public_uuid": user["public_uuid"],
            "email": user["email"],
            "role": user["role"],
            "type": "internal",
            "sid": "synthetic-session-001",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(hours=1)).timestamp()),
        },
        core_security.JWT_SECRET,
        algorithm=core_security.JWT_ALGORITHM,
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def hermetic_visibility_env(monkeypatch):
    store = _SyntheticVisibilityStore()

    monkeypatch.setattr(core_security, "verify_token_session_active", AsyncMock(return_value=True))

    async def _fake_get_user_sql_only(email: Optional[str], _uid: Optional[str]):
        rec = store.users.get(str(email or "").strip().lower())
        return (copy.deepcopy(rec), "SQL_SYNTHETIC") if rec else (None, None)

    monkeypatch.setattr(core_security, "_get_user_sql_only", _fake_get_user_sql_only)
    monkeypatch.setattr(sql_first_db, "get_sql_connection", lambda: _SyntheticRbacConn(store))

    def _fake_resolve_identity(user: Optional[Dict[str, Any]]):
        email = str((user or {}).get("email") or "").strip().lower()
        rec = store.users.get(email)
        if not rec:
            return None
        return {"usuario_id": rec["usuario_id"], "email": rec["email"], "activo": True}

    monkeypatch.setattr(sql_id, "resolve_sql_user_identity", _fake_resolve_identity)
    monkeypatch.setattr(
        RBACSQLService,
        "_has_superadmin_role",
        staticmethod(lambda uid: int(uid) == 8),
    )

    monkeypatch.setattr(server_registry, "USE_SQL_FOR_SERVERS", True)
    monkeypatch.setattr(
        server_registry,
        "_get_servers_from_sql",
        lambda filter_active=True, filter_visible_listado=True, exclude_core=True: store.list_rows(
            filter_active=filter_active,
            filter_visible_listado=filter_visible_listado,
            exclude_core=exclude_core,
        ),
    )
    monkeypatch.setattr(
        server_registry,
        "_get_server_by_id_from_sql",
        lambda sid, include_inactive=False, raise_on_error=False: store.find_by_id(
            sid, include_inactive=include_inactive
        ),
    )
    monkeypatch.setattr(server_registry, "_execute_sql_write", store.apply_update_sql)

    def _fake_require_mapping(server_id: str, visible_en_operaciones: bool) -> None:
        if visible_en_operaciones and str(server_id or "").strip().lower() not in store.mapped_server_ids:
            raise ValueError(
                "No se puede habilitar visible_en_operaciones sin una Unidad de Negocio activa vinculada."
            )

    monkeypatch.setattr(operational_scope, "require_operational_mapping", _fake_require_mapping)

    async def _fake_resolve_user_access_context(user: Dict[str, Any]):
        email = str((user or {}).get("email") or "").strip().lower()
        if email == "admin@synthetic.invalid":
            return SimpleNamespace(
                tiene_acceso_global=True,
                fuente_acceso="SUPERADMIN_SYNTHETIC",
                servers_ids=[],
                empresas_ids=[10],
                sucursales_por_server={},
            )
        if email == "viewer@synthetic.invalid":
            return SimpleNamespace(
                tiene_acceso_global=False,
                fuente_acceso="EMPRESA_SYNTHETIC",
                servers_ids=[SRV_VISIBLE_ID, SRV_HIDDEN_ID],
                empresas_ids=[10],
                sucursales_por_server={},
            )
        return SimpleNamespace(
            tiene_acceso_global=False,
            fuente_acceso="SIN_ACCESO",
            servers_ids=[],
            empresas_ids=[],
            sucursales_por_server={},
        )

    monkeypatch.setattr(srv, "resolve_user_access_context", _fake_resolve_user_access_context)

    return store


async def _http_request(method: str, path: str, *, headers: Optional[Dict[str, str]] = None, json_body: Any = None):
    transport = httpx.ASGITransport(app=srv.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.request(method, path, headers=headers, json=json_body)


def test_dashboard_servers_configured_excludes_hidden_and_fail_closed_visibility(hermetic_visibility_env):
    store = hermetic_visibility_env
    # Inyectar caso defensivo donde visible_en_operaciones llega nulo/ausente (fail-closed)
    store.servers[SRV_NULL_VIS_ID.lower()] = _make_server_record(
        SRV_NULL_VIS_ID,
        "POS Visibilidad Nula",
        visible_en_operaciones=None,
        visible_en_listado=True,
        active=True,
        queries_configured=True,
    )
    admin_headers = _issue_bearer(store.users["admin@synthetic.invalid"])

    # 1. Sin autenticación -> fail-closed (401/403)
    unauth = asyncio.run(_http_request("GET", "/api/dashboard/servers-configured"))
    assert unauth.status_code in (401, 403)

    # 2. Autenticado -> solo activos + queries_configured=True + visible_en_operaciones=True
    resp = asyncio.run(_http_request("GET", "/api/dashboard/servers-configured", headers=admin_headers))
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, list)

    returned_ids = [item["id"] for item in data]
    assert returned_ids == [SRV_VISIBLE_ID]
    assert SRV_HIDDEN_ID not in returned_ids
    assert SRV_UNMAPPED_ID not in returned_ids
    assert SRV_NULL_VIS_ID not in returned_ids
    assert SRV_UNCONFIG_ID not in returned_ids
    assert SRV_INACTIVE_ID not in returned_ids
    assert data[0]["visible_en_operaciones"] is True


def test_hidden_server_remains_administrable_in_servers_endpoints(hermetic_visibility_env):
    store = hermetic_visibility_env
    admin_headers = _issue_bearer(store.users["admin@synthetic.invalid"])
    noperms_headers = _issue_bearer(store.users["noperms@synthetic.invalid"])

    # 1. Sin permiso SERVIDORES_VER -> 403 fail-closed
    denied = asyncio.run(_http_request("GET", "/api/servers", headers=noperms_headers))
    assert denied.status_code == 403

    # 2. GET /api/servers incluye el servidor oculto en Operaciones para administrarlo
    list_resp = asyncio.run(_http_request("GET", "/api/servers", headers=admin_headers))
    assert list_resp.status_code == 200
    listed = {item["id"]: item for item in list_resp.json()}
    assert SRV_VISIBLE_ID in listed
    assert SRV_HIDDEN_ID in listed
    assert listed[SRV_HIDDEN_ID]["visible_en_operaciones"] is False
    assert SRV_CORE_ID not in listed

    # 3. GET /api/servers/{server_id} devuelve 200 (nunca 404) para servidor oculto
    detail_resp = asyncio.run(_http_request("GET", f"/api/servers/{SRV_HIDDEN_ID}", headers=admin_headers))
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["id"] == SRV_HIDDEN_ID
    assert detail["visible_en_operaciones"] is False


def test_put_visibility_toggle_updates_dashboard_without_404_and_keeps_admin_access(hermetic_visibility_env):
    store = hermetic_visibility_env
    admin_headers = _issue_bearer(store.users["admin@synthetic.invalid"])

    # Estado inicial: SRV_HIDDEN_ID excluido del dashboard operativo
    dash_before = asyncio.run(_http_request("GET", "/api/dashboard/servers-configured", headers=admin_headers))
    assert dash_before.status_code == 200
    assert SRV_HIDDEN_ID not in [item["id"] for item in dash_before.json()]

    # Activar visible_en_operaciones=True -> HTTP 200 (sin 404)
    put_enable = asyncio.run(
        _http_request(
            "PUT",
            f"/api/servers/{SRV_HIDDEN_ID}",
            headers=admin_headers,
            json_body={"visible_en_operaciones": True},
        )
    )
    assert put_enable.status_code == 200, put_enable.text
    assert put_enable.json()["sync_status"] == "SQL_ONLY"

    # Ahora aparece en /api/dashboard/servers-configured
    dash_after_enable = asyncio.run(_http_request("GET", "/api/dashboard/servers-configured", headers=admin_headers))
    assert dash_after_enable.status_code == 200
    enabled_ids = [item["id"] for item in dash_after_enable.json()]
    assert SRV_VISIBLE_ID in enabled_ids
    assert SRV_HIDDEN_ID in enabled_ids

    # Desactivar visible_en_operaciones=False usando ID legacy -> HTTP 200 (sin 404)
    put_disable_legacy = asyncio.run(
        _http_request(
            "PUT",
            f"/api/servers/{SRV_HIDDEN_LEGACY}",
            headers=admin_headers,
            json_body={"visible_en_operaciones": False},
        )
    )
    assert put_disable_legacy.status_code == 200, put_disable_legacy.text
    assert put_disable_legacy.json()["sync_status"] == "SQL_ONLY"

    # Excluido del dashboard operativo nuevamente
    dash_after_disable = asyncio.run(_http_request("GET", "/api/dashboard/servers-configured", headers=admin_headers))
    assert dash_after_disable.status_code == 200
    assert [item["id"] for item in dash_after_disable.json()] == [SRV_VISIBLE_ID]

    # Sigue siendo administrable en /api/servers y /api/servers/{id} (HTTP 200, sin 404)
    detail_after = asyncio.run(_http_request("GET", f"/api/servers/{SRV_HIDDEN_ID}", headers=admin_headers))
    assert detail_after.status_code == 200
    assert detail_after.json()["visible_en_operaciones"] is False


def test_put_visibility_negative_guards_rbac_core_mapping_not_found_and_sql_503(hermetic_visibility_env):
    store = hermetic_visibility_env
    admin_headers = _issue_bearer(store.users["admin@synthetic.invalid"])
    viewer_headers = _issue_bearer(store.users["viewer@synthetic.invalid"])

    # 1. Sin permiso SERVIDORES_EDITAR -> 403 fail-closed
    resp_no_edit = asyncio.run(
        _http_request(
            "PUT",
            f"/api/servers/{SRV_HIDDEN_ID}",
            headers=viewer_headers,
            json_body={"visible_en_operaciones": True},
        )
    )
    assert resp_no_edit.status_code == 403

    # 2. Habilitar visible_en_operaciones=True sin Unidad de Negocio vinculada -> 400 (nunca 404 ni 200)
    resp_unmapped = asyncio.run(
        _http_request(
            "PUT",
            f"/api/servers/{SRV_UNMAPPED_ID}",
            headers=admin_headers,
            json_body={"visible_en_operaciones": True},
        )
    )
    assert resp_unmapped.status_code == 400
    assert store.servers[SRV_UNMAPPED_ID.lower()]["visible_en_operaciones"] is False

    # 3. Protección CORE -> 403 fail-closed
    resp_core = asyncio.run(
        _http_request(
            "PUT",
            f"/api/servers/{SRV_CORE_ID}",
            headers=admin_headers,
            json_body={"visible_en_operaciones": True},
        )
    )
    assert resp_core.status_code == 403

    # 4. Servidor genuinamente inexistente -> 404 (control negativo real)
    resp_missing = asyncio.run(
        _http_request(
            "PUT",
            f"/api/servers/{SRV_MISSING_ID}",
            headers=admin_headers,
            json_body={"visible_en_operaciones": False},
        )
    )
    assert resp_missing.status_code == 404

    # 5. Error SQL en pre-lectura -> 503 (nunca enmascarado como falso 404)
    store.fail_next_preread_sql = True
    resp_sql_err = asyncio.run(
        _http_request(
            "PUT",
            f"/api/servers/{SRV_HIDDEN_ID}",
            headers=admin_headers,
            json_body={"visible_en_operaciones": False},
        )
    )
    assert resp_sql_err.status_code == 503


def test_dashboard_servers_configured_enforces_sql_scope_between_companies(hermetic_visibility_env, monkeypatch):
    """P0: selector operativo debe respetar permiso SQL y alcance por empresa, sin red real."""
    store = hermetic_visibility_env
    other_server_id = "77777777-7777-4777-8777-777777777707"
    store.servers[other_server_id.lower()] = _make_server_record(
        other_server_id, "POS Empresa B", empresa_id=20,
        visible_en_operaciones=True, active=True, queries_configured=True,
    )

    other_user = copy.deepcopy(store.users["viewer@synthetic.invalid"])
    other_user.update({
        "id": "u-company-b-23",
        "usuario_id": 23,
        "UsuarioID": 23,
        "public_uuid": "00000000-0000-4000-8000-000000000023",
        "email": "company-b@synthetic.invalid",
        "name": "Viewer Empresa B",
        "superadmin": False,
    })
    store.users[other_user["email"]] = other_user
    store.user_permissions[other_user["email"]] = {"SERVIDORES_VER"}

    def _fake_canonical_sql_scope(user):
        email = str((user or {}).get("email") or "").strip().lower()
        if email == "admin@synthetic.invalid":
            return {"global": True}
        empresa = {
            "viewer@synthetic.invalid": "10",
            "company-b@synthetic.invalid": "20",
        }.get(email)
        return {
            "global": False,
            "allowed_ids": set(),
            "branch_map": {},
            "allowed_empresas": {empresa} if empresa else set(),
        }

    monkeypatch.setattr(
        server_registry, "_resolve_sql_rbac_scope_for_user", _fake_canonical_sql_scope,
    )

    denied = asyncio.run(_http_request(
        "GET", "/api/dashboard/servers-configured",
        headers=_issue_bearer(store.users["noperms@synthetic.invalid"]),
    ))
    assert denied.status_code == 403

    viewer = asyncio.run(_http_request(
        "GET", "/api/dashboard/servers-configured",
        headers=_issue_bearer(store.users["viewer@synthetic.invalid"]),
    ))
    assert viewer.status_code == 200
    assert [rec["id"] for rec in viewer.json()] == [SRV_VISIBLE_ID]

    company_b = asyncio.run(_http_request(
        "GET", "/api/dashboard/servers-configured",
        headers=_issue_bearer(other_user),
    ))
    assert company_b.status_code == 200
    assert [rec["id"] for rec in company_b.json()] == [other_server_id]

    global_admin = asyncio.run(_http_request(
        "GET", "/api/dashboard/servers-configured",
        headers=_issue_bearer(store.users["admin@synthetic.invalid"]),
    ))
    assert global_admin.status_code == 200
    assert {rec["id"] for rec in global_admin.json()} == {SRV_VISIBLE_ID, other_server_id}
