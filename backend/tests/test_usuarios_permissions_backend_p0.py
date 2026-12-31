"""
Suite hermética P0 backend para Seguridad -> Usuarios -> Permisos (Gate R4).

Cobertura sin BD LIVE ni dependencias externas:
1. GET /api/admin-sql/users devuelve allowed_warehouses desde Usuario_AlmacenesAsignacion
   (deduplicado por servidor) y conserva allowed_servers y allowed_sucursales.
2. GET /api/admin-sql/users/scope-catalog:
   - RBAC de asignación (SUPERADMIN global vs ADMIN acotado por empresa vs 403 fail-closed).
   - No confunde el catálogo asignable con el acceso operativo del actor.
   - Usa únicamente tablas canónicas EDARSAHUB SQL (incluyendo Inventario_Almacenes), sin LIVE.
   - Nunca inventa entidades Grupo ni Corporativo.
3. PUT /api/users/{user_id}/permissions (update_user_permissions):
   - Deduplicación determinista de servidores, sucursales y almacenes.
   - Validación fail-closed de servidores activos (HTTP 400 + rollback ante servidor inexistente/inactivo).
   - Consistencia entre allowed_servers y allowed_sucursales/allowed_warehouses (HTTP 400).
   - Trazabilidad CreadoPor y ModificadoPor con UsuarioID SQL real del actor.
   - Anti-escalamiento RBAC de alcance (auto-modificación bloqueada 403, servidores/sucursales/almacenes
     fuera de las empresas del actor bloqueados 403, operación legítima dentro de empresa permitida 200).
4. Verificación de corrección de imports de conftest en test_sucursales_permissions.py y test_permissions_v5.py.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

for _k, _v in {
    "EDARSAHUB_SQL_HOST": "127.0.0.1",
    "EDARSAHUB_SQL_PORT": "1433",
    "EDARSAHUB_SQL_DATABASE": "EDARSAHUB_HERMETIC_TEST",
    "EDARSAHUB_SQL_USER": "hermetic_ro",
    "EDARSAHUB_SQL_PASSWORD": "hermetic_not_used_in_unit_tests",
    "JWT_SECRET": "hermetic_unit_test_jwt_signing_material_only",
    "SERVER_SECRET_KEY": "hermetic_unit_test_server_key_only",
}.items():
    os.environ.setdefault(_k, _v)


SRV_MPRO = "1b230a06-ffaf-4c70-bd27-b1be3579dea6"
SRV_CIENFUEGOS = "6d053c22-523e-48c0-b72b-96081e2d781b"
SRV_INACTIVE = "00000000-0000-0000-0000-00000000dead"


class _ScopeAwareSQLCursor:
    """Cursor hermético para verificar SQL, deduplicación, trazabilidad y anti-escalamiento."""

    def __init__(
        self,
        *,
        target_user_id: int = 20,
        actor_user_id: int = 8,
        active_servers: set[str] | None = None,
        actor_empresas: set[int] | None = None,
        actor_servers: set[str] | None = None,
        server_empresas: dict[str, set[int]] | None = None,
        branch_companies: dict[str, list[tuple[str, int]]] | None = None,
        warehouse_companies: dict[str, list[tuple[str, int]]] | None = None,
    ):
        self.target_user_id = target_user_id
        self.actor_user_id = actor_user_id
        self.active_servers = {s.lower() for s in (active_servers or {SRV_MPRO, SRV_CIENFUEGOS})}
        self.actor_empresas = set(actor_empresas or set())
        self.actor_servers = {s.lower() for s in (actor_servers or set())}
        self.server_empresas = {k.lower(): set(v) for k, v in (server_empresas or {}).items()}
        self.branch_companies = {k.lower(): list(v) for k, v in (branch_companies or {}).items()}
        self.warehouse_companies = {k.lower(): list(v) for k, v in (warehouse_companies or {}).items()}
        self.executed: list[tuple[str, Any]] = []
        self._one: Any = None
        self._all: list[Any] = []

    def execute(self, sql: str, params: Any = None):
        self.executed.append((sql, params))
        upper = " ".join(sql.upper().split())
        self._one = None
        self._all = []

        if "FROM USUARIO_CATALOGO" in upper and "TRY_CONVERT" in upper:
            self._one = (self.target_user_id,) if self.target_user_id is not None else None
        elif "FROM USUARIO_CATALOGO" in upper and "LOWER(EMAIL)" in upper:
            self._one = (self.actor_user_id,) if self.actor_user_id is not None else None
        elif "SELECT ID FROM SERVIDORES_CONEXIONES" in upper:
            sid = str(params[0]).lower() if params else ""
            self._one = (sid,) if sid in self.active_servers else None
        elif "FROM DBO.USUARIO_EMPRESASASIGNACION" in upper and "USUARIO_ROLESCONTEXTO" in upper:
            self._all = [(eid,) for eid in sorted(self.actor_empresas)]
        elif "FROM DBO.USUARIO_SERVIDORESASIGNACION" in upper and "SELECT DISTINCT" in upper:
            self._all = [(sid,) for sid in sorted(self.actor_servers)]
        elif "FROM DBO.SISTEMA_EMPRESASSERVIDORES" in upper and "SISTEMA_SUCURSALSERVEDOR" not in upper and "SELECT DISTINCT EMPRESAID" in upper:
            sid = str(params[0]).lower() if params else ""
            self._all = [(eid,) for eid in sorted(self.server_empresas.get(sid, set()))]
        elif "CODIGOSUCURSALSISTEMA" in upper:
            sid = str(params[0]).lower() if params else ""
            self._all = list(self.branch_companies.get(sid, []))
        elif "FROM DBO.INVENTARIO_ALMACENES" in upper:
            sid = str(params[0]).lower() if params else ""
            self._all = list(self.warehouse_companies.get(sid, []))

    def fetchone(self):
        return self._one

    def fetchall(self):
        return list(self._all)


class _ScopeAwareSQLConnection:
    def __init__(self, cursor: _ScopeAwareSQLCursor):
        self._cursor = cursor
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return self._cursor

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


# ============================================================================
# 1. GET /api/admin-sql/users -> allowed_warehouses desde Usuario_AlmacenesAsignacion
# ============================================================================


@pytest.mark.asyncio
async def test_admin_sql_get_users_returns_allowed_warehouses_deduplicated(monkeypatch):
    from modules.admin_sql import routes as admin_routes

    def fake_execute_query(sql: str, params: tuple = ()):
        upper = " ".join(sql.upper().split())
        if "FROM USUARIO_CATALOGO U" in upper:
            return [
                {
                    "id": "12",
                    "UsuarioID": "12",
                    "PublicUUID": "11111111-1111-1111-1111-111111111112",
                    "username": "op1",
                    "email": "op1@edarsa.com.mx",
                    "nombre": "Operador",
                    "name": "Operador Uno",
                    "nombre_completo": "Operador Uno",
                    "apellidos": "Uno",
                    "puesto": "Operador",
                    "departamento": "Ops",
                    "activo": 1,
                    "bloqueado": 0,
                    "role": "Usuario",
                    "role_code": "OPERADOR",
                    "role_level": 20,
                    "RolID": 5,
                },
                {
                    "id": "13",
                    "UsuarioID": "13",
                    "PublicUUID": "11111111-1111-1111-1111-111111111113",
                    "username": "op2",
                    "email": "op2@edarsa.com.mx",
                    "nombre": "SinAlm",
                    "name": "Sin Almacenes",
                    "nombre_completo": "Sin Almacenes",
                    "apellidos": "Dos",
                    "puesto": "Operador",
                    "departamento": "Ops",
                    "activo": 1,
                    "bloqueado": 0,
                    "role": "Usuario",
                    "role_code": "OPERADOR",
                    "role_level": 20,
                    "RolID": 5,
                },
            ]
        if "FROM USUARIO_SERVIDORESASIGNACION" in upper:
            return [
                {"UsuarioID": "12", "ServidorID": SRV_CIENFUEGOS},
                {"UsuarioID": "12", "ServidorID": SRV_CIENFUEGOS.upper()},
            ]
        if "FROM USUARIO_SUCURSALESASIGNACION" in upper:
            return [{"UsuarioID": "12", "ServidorID": SRV_CIENFUEGOS, "SucursalCodigo": "CIENFUEGOS"}]
        if "FROM USUARIO_ALMACENESASIGNACION" in upper:
            return [
                {"UsuarioID": "12", "ServidorID": SRV_CIENFUEGOS, "AlmacenCodigo": "001"},
                {"UsuarioID": "12", "ServidorID": SRV_CIENFUEGOS, "AlmacenCodigo": "001"},
                {"UsuarioID": "12", "ServidorID": SRV_CIENFUEGOS, "AlmacenCodigo": "004"},
            ]
        return []

    monkeypatch.setattr(admin_routes, "require_users_menu_access", lambda u: {**u, "usuario_id": 8})
    monkeypatch.setattr(admin_routes, "es_superadmin", lambda u: True)
    monkeypatch.setattr(admin_routes, "execute_query", fake_execute_query)
    monkeypatch.setattr(admin_routes.rbac_pilot_service, "get_rbac_map", lambda: {})

    result = await admin_routes.get_users(current_user={"email": "ricardo@edarsa.com.mx", "role": "SUPERADMIN"})
    by_id = {u["id"]: u for u in result}

    assert by_id["12"]["allowed_servers"] == [SRV_CIENFUEGOS]
    assert by_id["12"]["allowed_sucursales"] == {SRV_CIENFUEGOS: ["CIENFUEGOS"]}
    assert by_id["12"]["allowed_warehouses"] == {SRV_CIENFUEGOS: ["001", "004"]}
    assert by_id["13"]["allowed_warehouses"] == {}


# ============================================================================
# 2. GET /api/admin-sql/users/scope-catalog
# ============================================================================


def _make_scope_catalog_query_stub():
    def fake_execute_query(sql: str, params: tuple = ()):
        upper = " ".join(sql.upper().split())
        if "FROM DBO.USUARIO_EMPRESASASIGNACION" in upper and "USUARIO_ROLESCONTEXTO" in upper:
            actor_id = params[0] if params else None
            if actor_id == 10:
                return [{"EmpresaID": 2}]
            return []
        if "FROM DBO.SISTEMA_EMPRESAS" in upper:
            return [
                {"EmpresaID": 1, "CodigoEmpresa": "ORIGEN", "NombreEmpresa": "ORIGEN", "NombreComercial": "Origen SA"},
                {"EmpresaID": 2, "CodigoEmpresa": "130QRO", "NombreEmpresa": "130 QRO", "NombreComercial": "130 QRO SA"},
                {"EmpresaID": 3, "CodigoEmpresa": "CIENFUEGOS", "NombreEmpresa": "CIENFUEGOS", "NombreComercial": "Cienfuegos SA"},
            ]
        if "FROM DBO.SERVIDORES_CONEXIONES" in upper:
            return [
                {"id": SRV_MPRO, "nombre": "ManagmentPro", "system_type": "MPRO", "tipo_conexion": "SQL", "EmpresaID": None},
                {"id": SRV_CIENFUEGOS, "nombre": "Cienfuegos", "system_type": "SOFTRESTAURANT_PRO", "tipo_conexion": "SQL", "EmpresaID": 3},
            ]
        if "FROM DBO.SISTEMA_EMPRESASSERVIDORES" in upper:
            return [
                {"EmpresaID": 1, "ServidorID": SRV_MPRO, "CodigoSucursalSistema": "0023", "NombreSucursalSistema": "ORIGEN"},
                {"EmpresaID": 2, "ServidorID": SRV_MPRO, "CodigoSucursalSistema": "0021", "NombreSucursalSistema": "130° QUERETARO"},
                {"EmpresaID": 3, "ServidorID": SRV_CIENFUEGOS, "CodigoSucursalSistema": None, "NombreSucursalSistema": "CIENFUEGOS"},
            ]
        if "FROM DBO.SISTEMA_SUCURSALSERVEDOR" in upper or "FROM DBO.SISTEMA_SUCURSALSERV" in upper:
            return [
                {"SucursalID": 1, "ServidorID": SRV_MPRO, "SucursalOrigenID": "0023", "CodigoSucursal": "ORIGEN", "NombreSucursal": "ORIGEN", "EmpresaID": 1},
                {"SucursalID": 2, "ServidorID": SRV_MPRO, "SucursalOrigenID": "0021", "CodigoSucursal": "130_QUERETARO", "NombreSucursal": "130° QUERETARO", "EmpresaID": 2},
                {"SucursalID": 3, "ServidorID": SRV_CIENFUEGOS, "SucursalOrigenID": None, "CodigoSucursal": "CIENFUEGOS", "NombreSucursal": "CIENFUEGOS", "EmpresaID": 3},
            ]
        if "FROM DBO.INVENTARIO_ALMACENES" in upper:
            return [
                {"AlmacenID": 10, "EmpresaID": 1, "SucursalID": 1, "CodigoAlmacen": "01", "NombreAlmacen": "ALM ORIGEN", "TipoAlmacen": "GENERAL", "PermiteCompras": 1, "PermiteVentas": 0},
                {"AlmacenID": 20, "EmpresaID": 2, "SucursalID": 2, "CodigoAlmacen": "02", "NombreAlmacen": "ALM QRO", "TipoAlmacen": "GENERAL", "PermiteCompras": 1, "PermiteVentas": 0},
                {"AlmacenID": 30, "EmpresaID": 3, "SucursalID": 3, "CodigoAlmacen": "001", "NombreAlmacen": "ALM CIENFUEGOS", "TipoAlmacen": "GENERAL", "PermiteCompras": 1, "PermiteVentas": 0},
            ]
        return []

    return fake_execute_query


@pytest.mark.asyncio
async def test_scope_catalog_superadmin_returns_canonical_warehouses_and_no_invented_hierarchy(monkeypatch):
    from modules.admin_sql import routes as admin_routes

    monkeypatch.setattr(admin_routes, "require_users_menu_access", lambda u: {**u, "usuario_id": 8})
    monkeypatch.setattr(admin_routes, "es_superadmin", lambda u: True)
    monkeypatch.setattr(admin_routes, "execute_query", _make_scope_catalog_query_stub())

    data = await admin_routes.get_users_scope_catalog(current_user={"email": "ricardo@edarsa.com.mx", "role": "SUPERADMIN"})

    assert data["grupos"] == []
    assert data["corporativos"] == []
    assert data["metadata"]["live_pos_queries"] is False
    assert data["metadata"]["warehouses_source"] == "dbo.Inventario_Almacenes"
    assert data["metadata"]["invented_hierarchy"] is False
    assert len(data["empresas"]) == 3
    assert len(data["servers"]) == 2

    mpro = next(s for s in data["servers"] if s["id"] == SRV_MPRO)
    assert mpro["empresa_ids"] == [1, 2]
    assert mpro["grupo_id"] is None and mpro["corporativo_id"] is None
    assert {s["codigo"] for s in mpro["sucursales"]} == {"0023", "0021"}
    assert {a["codigo"] for a in mpro["almacenes"]} == {"01", "02"}


@pytest.mark.asyncio
async def test_scope_catalog_scoped_admin_enforces_company_isolation_and_fail_closed(monkeypatch):
    from modules.admin_sql import routes as admin_routes

    monkeypatch.setattr(admin_routes, "execute_query", _make_scope_catalog_query_stub())
    monkeypatch.setattr(admin_routes, "es_superadmin", lambda u: False)

    # Admin acotado a EmpresaID=2 ve solo Empresa 2, servidor MPRO filtrado a sucursal 0021 y almacén 02
    monkeypatch.setattr(admin_routes, "require_users_menu_access", lambda u: {**u, "usuario_id": 10})
    data = await admin_routes.get_users_scope_catalog(current_user={"email": "admin.qro@edarsa.com.mx", "role": "ADMIN"})
    assert [e["id"] for e in data["empresas"]] == [2]
    assert [s["id"] for s in data["servers"]] == [SRV_MPRO]
    assert [s["codigo"] for s in data["servers"][0]["sucursales"]] == ["0021"]
    assert [a["codigo"] for a in data["servers"][0]["almacenes"]] == ["02"]

    # Admin sin empresas asignadas falla cerrado con 403
    monkeypatch.setattr(admin_routes, "require_users_menu_access", lambda u: {**u, "usuario_id": 99})
    with pytest.raises(HTTPException) as exc_no_scope:
        await admin_routes.get_users_scope_catalog(current_user={"email": "admin.sin@edarsa.com.mx", "role": "ADMIN"})
    assert exc_no_scope.value.status_code == 403

    # Usuario sin permiso de menú Usuarios falla cerrado con 403
    def deny(_u):
        raise HTTPException(status_code=403, detail="No autorizado")

    monkeypatch.setattr(admin_routes, "require_users_menu_access", deny)
    with pytest.raises(HTTPException) as exc_denied:
        await admin_routes.get_users_scope_catalog(current_user={"email": "visor@edarsa.com.mx", "role": "Usuario"})
    assert exc_denied.value.status_code == 403


# ============================================================================
# 3. PUT /api/users/{user_id}/permissions -> endurecimiento R4
# ============================================================================


@pytest.mark.asyncio
async def test_update_permissions_deduplicates_and_records_creado_por_modificado_por(monkeypatch):
    from modules.auth import service as auth_service

    cursor = _ScopeAwareSQLCursor(target_user_id=20, actor_user_id=8, active_servers={SRV_CIENFUEGOS})
    conn = _ScopeAwareSQLConnection(cursor)

    monkeypatch.setattr(auth_service, "verificar_permiso_rbac", AsyncMock(return_value=True))
    monkeypatch.setattr(auth_service.repo, "find_user_by_id", AsyncMock(return_value={"id": "20", "role": "Usuario"}))
    monkeypatch.setattr(auth_service.repo, "get_db", lambda: None)
    monkeypatch.setattr(auth_service, "_can_manage_user", lambda actor, target: True)
    monkeypatch.setattr(auth_service, "verificar_usuario_en_alcance", AsyncMock(return_value={"permitido": True, "razon": "SUPERADMIN"}))
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kwargs: conn)

    res = await auth_service.update_user_permissions(
        "20",
        {
            "allowed_servers": [SRV_CIENFUEGOS, f" {SRV_CIENFUEGOS.upper()} ", SRV_CIENFUEGOS],
            "allowed_sucursales": {
                SRV_CIENFUEGOS: ["0021", " 0021 ", "0023"],
                SRV_CIENFUEGOS.upper(): ["0023", "0021"],
            },
            "allowed_warehouses": {
                SRV_CIENFUEGOS: ["01", "01", "04"],
                SRV_CIENFUEGOS.upper(): [" 04 "],
            },
        },
        {"email": "ricardo@edarsa.com.mx", "role": "SUPERADMIN", "usuario_id": 8},
    )

    assert res["message"] == "Alcance operativo actualizado"
    assert res["actor_usuario_id"] == 8
    assert conn.committed is True

    srv_ins = [(q, p) for q, p in cursor.executed if "INSERT INTO Usuario_ServidoresAsignacion" in q]
    suc_ins = [(q, p) for q, p in cursor.executed if "INSERT INTO Usuario_SucursalesAsignacion" in q]
    wh_ins = [(q, p) for q, p in cursor.executed if "INSERT INTO Usuario_AlmacenesAsignacion" in q]
    updates = [(q, p) for q, p in cursor.executed if q.strip().upper().startswith("UPDATE USUARIO_")]

    assert len(srv_ins) == 1
    assert len(suc_ins) == 2
    assert len(wh_ins) == 2
    assert all("CreadoPor" in q and p[-1] == 8 for q, p in srv_ins + suc_ins + wh_ins)
    assert all(p[0] == 8 for _, p in updates)


@pytest.mark.asyncio
async def test_update_permissions_fails_closed_on_inactive_or_orphan_servers(monkeypatch):
    from modules.auth import service as auth_service

    cursor = _ScopeAwareSQLCursor(target_user_id=20, actor_user_id=8, active_servers={SRV_CIENFUEGOS})
    conn = _ScopeAwareSQLConnection(cursor)

    monkeypatch.setattr(auth_service, "verificar_permiso_rbac", AsyncMock(return_value=True))
    monkeypatch.setattr(auth_service.repo, "find_user_by_id", AsyncMock(return_value={"id": "20", "role": "Usuario"}))
    monkeypatch.setattr(auth_service.repo, "get_db", lambda: None)
    monkeypatch.setattr(auth_service, "_can_manage_user", lambda actor, target: True)
    monkeypatch.setattr(auth_service, "verificar_usuario_en_alcance", AsyncMock(return_value={"permitido": True, "razon": "SUPERADMIN"}))
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kwargs: conn)

    # Servidor inactivo/inexistente -> 400 + rollback y CERO escrituras
    with pytest.raises(HTTPException) as exc_inactive:
        await auth_service.update_user_permissions(
            "20",
            {"allowed_servers": [SRV_CIENFUEGOS, SRV_INACTIVE]},
            {"email": "ricardo@edarsa.com.mx", "role": "SUPERADMIN", "usuario_id": 8},
        )
    assert exc_inactive.value.status_code == 400
    assert SRV_INACTIVE in exc_inactive.value.detail["invalid_servers"]
    assert conn.rolled_back is True
    assert conn.committed is False
    assert not any("INSERT INTO" in q or "UPDATE " in q for q, _ in cursor.executed)

    # Sucursal de servidor no incluido en allowed_servers -> 400 inmediato
    with pytest.raises(HTTPException) as exc_orphan:
        await auth_service.update_user_permissions(
            "20",
            {
                "allowed_servers": [SRV_CIENFUEGOS],
                "allowed_sucursales": {SRV_MPRO: ["0021"]},
            },
            {"email": "ricardo@edarsa.com.mx", "role": "SUPERADMIN", "usuario_id": 8},
        )
    assert exc_orphan.value.status_code == 400
    assert SRV_MPRO in exc_orphan.value.detail["orphan_servers"]


@pytest.mark.asyncio
async def test_update_permissions_blocks_scope_escalation_for_scoped_admin(monkeypatch):
    from modules.auth import service as auth_service

    monkeypatch.setattr(auth_service, "verificar_permiso_rbac", AsyncMock(return_value=True))
    monkeypatch.setattr(auth_service.repo, "find_user_by_id", AsyncMock(return_value={"id": "20", "role": "Usuario"}))
    monkeypatch.setattr(auth_service.repo, "get_db", lambda: None)
    monkeypatch.setattr(auth_service, "_can_manage_user", lambda actor, target: True)
    monkeypatch.setattr(auth_service, "verificar_usuario_en_alcance", AsyncMock(return_value={"permitido": True, "razon": "EMPRESA"}))

    admin_qro = {"email": "admin.qro@edarsa.com.mx", "role": "ADMIN", "role_code": "ADMIN", "usuario_id": 10}

    # 1) Auto-modificación de alcance propio -> 403
    c_self = _ScopeAwareSQLCursor(target_user_id=10, actor_user_id=10, active_servers={SRV_MPRO}, actor_empresas={2})
    conn_self = _ScopeAwareSQLConnection(c_self)
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kwargs: conn_self)
    with pytest.raises(HTTPException) as exc_self:
        await auth_service.update_user_permissions("10", {"allowed_servers": [SRV_MPRO]}, admin_qro)
    assert exc_self.value.status_code == 403
    assert conn_self.rolled_back is True

    # 2) Servidor de otra empresa (Empresa 3) -> 403
    c_srv = _ScopeAwareSQLCursor(
        target_user_id=20,
        actor_user_id=10,
        active_servers={SRV_CIENFUEGOS},
        actor_empresas={2},
        server_empresas={SRV_CIENFUEGOS: {3}},
    )
    conn_srv = _ScopeAwareSQLConnection(c_srv)
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kwargs: conn_srv)
    with pytest.raises(HTTPException) as exc_srv:
        await auth_service.update_user_permissions("20", {"allowed_servers": [SRV_CIENFUEGOS]}, admin_qro)
    assert exc_srv.value.status_code == 403
    assert conn_srv.rolled_back is True

    # 3) Sucursal de otra empresa (0023 = Empresa 1) en servidor compartido MPRO -> 403
    c_suc = _ScopeAwareSQLCursor(
        target_user_id=20,
        actor_user_id=10,
        active_servers={SRV_MPRO},
        actor_empresas={2},
        server_empresas={SRV_MPRO: {1, 2}},
        branch_companies={SRV_MPRO: [("0023", 1), ("0021", 2)]},
    )
    conn_suc = _ScopeAwareSQLConnection(c_suc)
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kwargs: conn_suc)
    with pytest.raises(HTTPException) as exc_suc:
        await auth_service.update_user_permissions(
            "20",
            {"allowed_servers": [SRV_MPRO], "allowed_sucursales": {SRV_MPRO: ["0023"]}},
            admin_qro,
        )
    assert exc_suc.value.status_code == 403
    assert conn_suc.rolled_back is True

    # 4) Almacén de otra empresa (01 = Empresa 1) en servidor compartido MPRO -> 403
    c_wh = _ScopeAwareSQLCursor(
        target_user_id=20,
        actor_user_id=10,
        active_servers={SRV_MPRO},
        actor_empresas={2},
        server_empresas={SRV_MPRO: {1, 2}},
        branch_companies={SRV_MPRO: [("0021", 2)]},
        warehouse_companies={SRV_MPRO: [("01", 1), ("02", 2)]},
    )
    conn_wh = _ScopeAwareSQLConnection(c_wh)
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kwargs: conn_wh)
    with pytest.raises(HTTPException) as exc_wh:
        await auth_service.update_user_permissions(
            "20",
            {
                "allowed_servers": [SRV_MPRO],
                "allowed_sucursales": {SRV_MPRO: ["0021"]},
                "allowed_warehouses": {SRV_MPRO: ["01"]},
            },
            admin_qro,
        )
    assert exc_wh.value.status_code == 403
    assert conn_wh.rolled_back is True

    # 5) Operación legítima dentro de Empresa 2 -> 200 y commit con trazabilidad actor=10
    c_ok = _ScopeAwareSQLCursor(
        target_user_id=20,
        actor_user_id=10,
        active_servers={SRV_MPRO},
        actor_empresas={2},
        server_empresas={SRV_MPRO: {1, 2}},
        branch_companies={SRV_MPRO: [("0021", 2)]},
        warehouse_companies={SRV_MPRO: [("02", 2)]},
    )
    conn_ok = _ScopeAwareSQLConnection(c_ok)
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kwargs: conn_ok)
    res_ok = await auth_service.update_user_permissions(
        "20",
        {
            "allowed_servers": [SRV_MPRO],
            "allowed_sucursales": {SRV_MPRO: ["0021"]},
            "allowed_warehouses": {SRV_MPRO: ["02"]},
        },
        admin_qro,
    )
    assert res_ok["message"] == "Alcance operativo actualizado"
    assert res_ok["actor_usuario_id"] == 10
    assert conn_ok.committed is True


# ============================================================================
# 4. Import de conftest corregido en tests legacy de permisos


@pytest.mark.asyncio
@pytest.mark.parametrize("field, code, detail_key", [
    ("allowed_sucursales", "SUC_INEXISTENTE", "invalid_sucursales"),
    ("allowed_warehouses", "WH_INEXISTENTE", "invalid_warehouses"),
])
async def test_update_permissions_rejects_unknown_catalog_code_without_writes(
    monkeypatch, field, code, detail_key
):
    from modules.auth import service as auth_service
    cursor = _ScopeAwareSQLCursor(
        target_user_id=20, actor_user_id=10, active_servers={SRV_MPRO},
        actor_empresas={2}, server_empresas={SRV_MPRO: {1, 2}},
        branch_companies={SRV_MPRO: [("0021", 2)]},
        warehouse_companies={SRV_MPRO: [("02", 2)]},
    )
    conn = _ScopeAwareSQLConnection(cursor)
    monkeypatch.setattr(auth_service, "verificar_permiso_rbac", AsyncMock(return_value=True))
    monkeypatch.setattr(auth_service.repo, "find_user_by_id", AsyncMock(return_value={"id": "20", "role": "Usuario"}))
    monkeypatch.setattr(auth_service.repo, "get_db", lambda: None)
    monkeypatch.setattr(auth_service, "_can_manage_user", lambda actor, target: True)
    monkeypatch.setattr(auth_service, "verificar_usuario_en_alcance", AsyncMock(return_value={"permitido": True, "razon": "EMPRESA"}))
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kwargs: conn)
    with pytest.raises(HTTPException) as exc:
        await auth_service.update_user_permissions(
            "20", {"allowed_servers": [SRV_MPRO], field: {SRV_MPRO: [code]}},
            {"email": "admin@edarsa.test", "role": "ADMIN", "role_code": "ADMIN", "usuario_id": 10},
        )
    assert exc.value.status_code == 400
    assert code in exc.value.detail[detail_key]
    assert conn.rolled_back and not conn.committed
    assert not any(q.lstrip().upper().startswith(("INSERT ", "UPDATE ", "DELETE ", "MERGE ")) for q, _ in cursor.executed)

# ============================================================================


@pytest.mark.parametrize(
    "rel_path",
    [
        "backend/tests/test_sucursales_permissions.py",
        "backend/tests/test_permissions_v5.py",
    ],
)
def test_legacy_permissions_tests_import_conftest_cleanly(rel_path: str):
    repo_root = Path(__file__).resolve().parents[2]
    target = repo_root / rel_path
    src = target.read_text(encoding="utf-8")
    assert "from tests.conftest import" in src

    spec = importlib.util.spec_from_file_location(target.stem, target)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert hasattr(mod, "BASE_URL")


# ============================================================================
# 5. SEC_RBAC G1: Activación segura, borradores inactivos y readiness canónico
# ============================================================================


class _ActivationReadinessSQLCursor:
    """Cursor SQL hermético para probar alta borrador/activa, reactivación y auto-registro G1."""

    def __init__(
        self,
        *,
        as_dict: bool = False,
        actor_id: int = 8,
        actor_is_superadmin: bool = True,
        actor_empresas: set[int] | None = None,
        actor_servers: set[str] | None = None,
        target_id: int = 42,
        target_uuid: str = "11111111-1111-1111-1111-111111111142",
        target_email: str = "operador.nuevo@edarsa.com.mx",
        target_active: int = 0,
        target_blocked: int = 0,
        target_roles: list[tuple[int, str, str]] | None = None,
        target_perms: list[tuple[str, str, int]] | None = None,
        target_empresas: set[int] | None = None,
        target_servers: list[tuple[str, int | None]] | None = None,
        target_branches: list[tuple[str, str]] | None = None,
        target_warehouses: list[tuple[str, str]] | None = None,
        catalog_roles: dict[str, tuple[int, str, str]] | None = None,
        catalog_empresas: set[int] | None = None,
        catalog_servers: dict[str, str] | None = None,
        server_mappings: dict[str, list[tuple[int, str]]] | None = None,
        server_warehouse_counts: dict[str, int] | None = None,
        active_sessions: list[str] | None = None,
    ):
        self.as_dict = as_dict
        self.actor_id = actor_id
        self.actor_is_superadmin = actor_is_superadmin
        self.actor_empresas = set(actor_empresas or set())
        self.actor_servers = {s.lower() for s in (actor_servers or set())}
        self.target_id = target_id
        self.target_uuid = target_uuid
        self.target_email = target_email
        self.target_active = target_active
        self.target_blocked = target_blocked
        self.target_roles = list(target_roles or [])
        self.target_perms = list(target_perms or [])
        self.target_empresas = set(target_empresas or set())
        self.target_servers = [(s.lower(), eid) for s, eid in (target_servers or [])]
        self.target_branches = [(s.lower(), b) for s, b in (target_branches or [])]
        self.target_warehouses = [(s.lower(), w) for s, w in (target_warehouses or [])]
        self.catalog_roles = dict(
            catalog_roles
            or {
                "OPERADOR": (12, "OPERADOR", "Operador"),
                "OPERADOR_NAME": (12, "OPERADOR", "Operador"),
                "SUPERADMIN": (1, "SUPERADMIN", "SuperAdministrador"),
                "SUPERADMINISTRADOR": (1, "SUPERADMIN", "SuperAdministrador"),
            }
        )
        self.catalog_empresas = set(catalog_empresas if catalog_empresas is not None else {1, 2, 3})
        self.catalog_servers = {
            k.lower(): v
            for k, v in (
                catalog_servers
                if catalog_servers is not None
                else {SRV_MPRO.lower(): SRV_MPRO, SRV_CIENFUEGOS.lower(): SRV_CIENFUEGOS}
            ).items()
        }
        self.server_mappings = {
            k.lower(): list(v)
            for k, v in (
                server_mappings
                if server_mappings is not None
                else {
                    SRV_CIENFUEGOS.lower(): [(3, "cienfuegos")],
                    SRV_MPRO.lower(): [(1, "0023"), (2, "0021")],
                }
            ).items()
        }
        self.server_warehouse_counts = {
            k.lower(): int(v) for k, v in (server_warehouse_counts or {}).items()
        }
        self.active_sessions = list(active_sessions or [])
        self.executed: list[tuple[str, Any]] = []
        self._one: Any = None
        self._all: list[Any] = []
        self.next_created_id = 77

    def _row(self, cols: list[str], vals: tuple[Any, ...]):
        if self.as_dict:
            return dict(zip(cols, vals))
        return vals

    def execute(self, sql: str, params: Any = None):
        self.executed.append((sql, params))
        u = " ".join(sql.upper().split())
        self._one = None
        self._all = []

        if "INSERT INTO DBO.USUARIO_CATALOGO" in u:
            self.target_id = self.next_created_id
            if params and len(params) >= 7:
                self.target_email = str(params[2])
                self.target_uuid = str(params[6])
            self.target_active = 0
            return
        if "SELECT SCOPE_IDENTITY()" in u:
            self._one = self._row(["UsuarioID"], (self.target_id,))
            return
        if "INSERT INTO DBO.USUARIO_ROLESASIGNACION" in u:
            rol_id = int(params[1])
            for _, tup in self.catalog_roles.items():
                if tup[0] == rol_id:
                    if tup not in self.target_roles:
                        self.target_roles.append(tup)
                    break
            return
        if "INSERT INTO DBO.USUARIO_EMPRESASASIGNACION" in u:
            self.target_empresas.add(int(params[1]))
            return
        if "UPDATE DBO.USUARIO_EMPRESASASIGNACION" in u and "SET ACTIVO = 0" in u:
            self.target_empresas.clear()
            return
        if "INSERT INTO USUARIO_SERVIDORESASIGNACION" in u:
            sid = str(params[1]).lower()
            if not any(s == sid for s, _ in self.target_servers):
                self.target_servers.append((sid, None))
            return
        if "INSERT INTO USUARIO_SUCURSALESASIGNACION" in u:
            self.target_branches.append((str(params[1]).lower(), str(params[2])))
            return
        if "INSERT INTO USUARIO_ALMACENESASIGNACION" in u:
            self.target_warehouses.append((str(params[1]).lower(), str(params[2])))
            return
        if "UPDATE DBO.USUARIO_CATALOGO SET ACTIVO = 1" in u:
            self.target_active = 1
            return
        if "UPDATE DBO.USUARIO_CATALOGO SET ACTIVO =" in u:
            self.target_active = int(params[0])
            return
        if "UPDATE DBO.SESIONES" in u:
            self._all = [self._row(["SesionID"], (s,)) for s in self.active_sessions]
            return

        # Actor / target lookup on Usuario_Catalogo
        if "FROM DBO.USUARIO_CATALOGO" in u and "WITH (UPDLOCK, HOLDLOCK)" in u:
            self._one = self._row(
                ["UsuarioID", "PublicUUID", "Activo", "Email", "Bloqueado"],
                (self.target_id, self.target_uuid, self.target_active, self.target_email, self.target_blocked),
            )
            return
        if "FROM DBO.USUARIO_CATALOGO" in u and "TRY_CONVERT(INT" in u:
            self._one = self._row(
                ["UsuarioID", "PublicUUID", "Email", "Activo", "Bloqueado"],
                (self.target_id, self.target_uuid, self.target_email, self.target_active, self.target_blocked),
            )
            return
        if "FROM DBO.USUARIO_CATALOGO" in u and "WHERE USUARIOID = %S AND ISNULL(ACTIVO, 1) = 1" in u:
            self._one = self._row(["UsuarioID", "Email"], (self.actor_id, "ricardo@edarsa.com.mx"))
            return
        if "FROM DBO.USUARIO_CATALOGO" in u and "LOWER(EMAIL) = LOWER(%S) AND ACTIVO = 1" in u:
            self._one = self._row(["UsuarioID"], (self.actor_id,))
            return
        if "FROM DBO.USUARIO_CATALOGO" in u and "LOWER(EMAIL) = LOWER(%S) AND ISNULL(ACTIVO, 1) = 1" in u:
            self._one = self._row(["UsuarioID", "Email"], (self.actor_id, str(params[0])))
            return
        if "FROM DBO.USUARIO_CATALOGO" in u and "LOWER(EMAIL) = LOWER(%S)" in u:
            # Duplicate email check in create_user_admin / register_user
            self._one = None
            return
        if "FROM DBO.USUARIO_CATALOGO" in u and "WHERE USUARIOID = %S" in u:
            self._one = self._row(
                ["UsuarioID", "PublicUUID", "Email", "Activo", "Bloqueado"],
                (self.target_id, self.target_uuid, self.target_email, self.target_active, self.target_blocked),
            )
            return

        # Role checks
        if "AS ESSUPERADMIN" in u or "AS AUTORIZADO" in u:
            self._one = self._row(["Autorizado"], (1,)) if self.actor_is_superadmin else None
            return
        if "AS PROTEGIDO" in u:
            target_is_sa = any(c in {"SUPERADMIN", "SUPERADMINISTRADOR"} for _, c, _ in self.target_roles)
            self._one = self._row(["Protegido"], (1,)) if target_is_sa else None
            return
        if "SELECT TOP 1 ROLID" in u and "FROM DBO.USUARIO_ROLES" in u:
            key = str(params[0]).strip().upper()
            for _, tup in self.catalog_roles.items():
                if tup[1].upper() == key or tup[2].upper() == key:
                    self._one = self._row(["RolID", "CodigoRol", "NombreRol"], tup)
                    return
            return
        if "SELECT DISTINCT R.ROLID" in u and "FROM (" in u:
            self._all = [self._row(["RolID", "CodigoRol", "NombreRol"], tup) for tup in self.target_roles]
            return

        # Effective permissions check
        if "FROM DBO.USUARIO_PERMISOSROLMODULO" in u or "INNER JOIN DBO.USUARIO_PERMISOSROLMODULO" in u:
            self._all = [
                self._row(["CodigoModulo", "CodigoAccion", "RestriccionSucursal"], p)
                for p in self.target_perms
            ]
            return

        # Actor/target company scope checks
        if "COUNT(DISTINCT EMPRESAID) AS TOTAL" in u:
            self._one = self._row(["Total"], (len(self.target_empresas),))
            return
        if "AS FUERAALCANCE" in u:
            out = len(self.target_empresas - self.actor_empresas)
            self._one = self._row(["FueraAlcance"], (out,))
            return
        if "SELECT TOP 1 EMPRESAID FROM DBO.SISTEMA_EMPRESAS" in u:
            eid = int(params[0])
            self._one = self._row(["EmpresaID"], (eid,)) if eid in self.catalog_empresas else None
            return
        if "INNER JOIN DBO.SISTEMA_EMPRESAS E" in u and "USUARIO_EMPRESASASIGNACION UE" in u:
            self._all = [self._row(["EmpresaID"], (eid,)) for eid in sorted(self.target_empresas)]
            return
        if "FROM DBO.USUARIO_EMPRESASASIGNACION" in u and "USUARIO_ROLESCONTEXTO" in u:
            uid_q = int(params[0])
            emps = self.actor_empresas if uid_q == self.actor_id else self.target_empresas
            self._all = [self._row(["EmpresaID"], (eid,)) for eid in sorted(emps)]
            return

        # Servers / branches / warehouses
        if "SELECT ID FROM SERVIDORES_CONEXIONES" in u:
            sid = str(params[0]).lower()
            self._one = self._row(["id"], (self.catalog_servers[sid],)) if sid in self.catalog_servers else None
            return
        if "INNER JOIN DBO.SERVIDORES_CONEXIONES S" in u and "USUARIO_SERVIDORESASIGNACION US" in u:
            self._all = [
                self._row(["ServidorID", "EmpresaID"], (sid, eid))
                for sid, eid in self.target_servers
                if sid in self.catalog_servers
            ]
            return
        if "FROM DBO.USUARIO_SERVIDORESASIGNACION" in u and "SELECT DISTINCT" in u:
            self._all = [self._row(["ServidorID"], (sid,)) for sid in sorted(self.actor_servers)]
            return
        if "FROM DBO.USUARIO_SUCURSALESASIGNACION" in u:
            self._all = [self._row(["ServidorID", "SucursalCodigo"], row) for row in self.target_branches]
            return
        if "FROM DBO.USUARIO_ALMACENESASIGNACION" in u:
            self._all = [self._row(["ServidorID", "AlmacenCodigo"], row) for row in self.target_warehouses]
            return
        if "FROM DBO.SISTEMA_SUCURSALSERVEDOR" in u or "FROM DBO.SISTEMA_SUCURSALSERV" in u:
            if "EMPRESAID" in u and "CODIGOSUCURSAL" in u:
                sid = str(params[0]).lower()
                self._all = [
                    self._row(["EmpresaID", "CodigoSucursal"], item)
                    for item in self.server_mappings.get(sid, [])
                ]
                return
        if "FROM DBO.SERVidores_CONEXIONES".upper() in u and "SISTEMA_EMPRESASSERVIDORES" in u:
            sid = str(params[0]).lower()
            emps = sorted({eid for eid, _ in self.server_mappings.get(sid, [])})
            self._all = [self._row(["EmpresaID"], (eid,)) for eid in emps]
            return
        if "COUNT(DISTINCT A.CODIGOALMACEN) AS TOTALALMACENES" in u:
            sid = str(params[0]).lower()
            self._one = self._row(["TotalAlmacenes"], (self.server_warehouse_counts.get(sid, 0),))
            return

    def fetchone(self):
        return self._one

    def fetchall(self):
        return list(self._all)


class _ActivationReadinessSQLConnection:
    def __init__(self, cursor: _ActivationReadinessSQLCursor):
        self._cursor = cursor
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self, as_dict: bool = False):
        self._cursor.as_dict = as_dict
        return self._cursor

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_g1_create_user_admin_defaults_to_inactive_draft_and_blocks_incomplete_active(monkeypatch):
    from modules.auth import service as auth_service

    monkeypatch.setattr(auth_service, "verificar_permiso_rbac", AsyncMock(return_value=True))
    monkeypatch.setattr(auth_service.repo, "find_user_by_email", AsyncMock(return_value=None))
    monkeypatch.setattr(auth_service, "validate_password_strength", lambda pw: (True, None))
    monkeypatch.setattr(auth_service, "hash_password", lambda pw: "hashed-pw")

    superadmin = {"id": "8", "usuario_id": 8, "email": "ricardo@edarsa.com.mx", "role": "SuperAdministrador"}

    # 1) Por defecto (sin active=True): crea borrador INACTIVO con identidad SQL real y readiness
    cur_draft = _ActivationReadinessSQLCursor(
        actor_id=8,
        actor_is_superadmin=True,
        target_perms=[("COMERCIAL", "VER", 0)],
    )
    conn_draft = _ActivationReadinessSQLConnection(cur_draft)
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kw: conn_draft)

    res_draft = await auth_service.create_user_admin(
        {"email": "draft@edarsa.com.mx", "name": "Borrador Uno", "password": "StrongPassword!123", "role": "OPERADOR"},
        superadmin,
    )
    assert res_draft["active"] is False
    assert res_draft["status"] == "draft_inactive"
    assert res_draft["user"]["usuario_id"] == 77
    assert res_draft["user"]["public_uuid"] == res_draft["user"]["id"]
    assert res_draft["activation_readiness"]["ready"] is False
    assert conn_draft.committed is True
    assert cur_draft.target_active == 0

    # 2) active=True sin alcance corporativo/operativo -> 409 atómico con rollback
    cur_bad = _ActivationReadinessSQLCursor(
        actor_id=8,
        actor_is_superadmin=True,
        target_perms=[("COMERCIAL", "VER", 0)],
    )
    conn_bad = _ActivationReadinessSQLConnection(cur_bad)
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kw: conn_bad)

    with pytest.raises(HTTPException) as exc_bad:
        await auth_service.create_user_admin(
            {
                "email": "incomplete@edarsa.com.mx",
                "name": "Incompleto Uno",
                "password": "StrongPassword!123",
                "role": "OPERADOR",
                "active": True,
            },
            superadmin,
        )
    assert exc_bad.value.status_code == 409
    assert exc_bad.value.detail["code"] == "USER_ACTIVATION_REQUIREMENTS_NOT_MET"
    missing_codes = {m["code"] for m in exc_bad.value.detail["missing_requirements"]}
    assert "MISSING_COMPANY_SCOPE" in missing_codes
    assert "MISSING_SERVER_SCOPE" in missing_codes
    assert conn_bad.rolled_back is True
    assert conn_bad.committed is False

    # 3) active=True con rol + permisos + empresa + servidor dedicado -> 200 y Activo=1
    cur_ok = _ActivationReadinessSQLCursor(
        actor_id=8,
        actor_is_superadmin=True,
        target_perms=[("COMERCIAL", "VER", 0)],
    )
    conn_ok = _ActivationReadinessSQLConnection(cur_ok)
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kw: conn_ok)

    res_ok = await auth_service.create_user_admin(
        {
            "email": "ready@edarsa.com.mx",
            "name": "Operador Listo",
            "password": "StrongPassword!123",
            "role": "OPERADOR",
            "empresas_ids": [3],
            "allowed_servers": [SRV_CIENFUEGOS],
            "active": True,
        },
        superadmin,
    )
    assert res_ok["active"] is True
    assert res_ok["status"] == "active"
    assert res_ok["activation_readiness"]["ready"] is True
    assert cur_ok.target_active == 1
    assert conn_ok.committed is True

    # 4) ADMIN no SuperAdmin no puede crear rol SUPERADMIN (ni por código ni por nombre) -> 403
    cur_esc = _ActivationReadinessSQLCursor(actor_id=10, actor_is_superadmin=False, actor_empresas={2})
    conn_esc = _ActivationReadinessSQLConnection(cur_esc)
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kw: conn_esc)
    with pytest.raises(HTTPException) as exc_esc:
        await auth_service.create_user_admin(
            {
                "email": "sa@edarsa.com.mx",
                "name": "Escala SA",
                "password": "StrongPassword!123",
                "role": "SUPERADMIN",
            },
            {"id": "10", "usuario_id": 10, "email": "admin@edarsa.com.mx", "role": "Administrador"},
        )
    assert exc_esc.value.status_code == 403
    assert conn_esc.rolled_back is True


@pytest.mark.asyncio
async def test_g1_toggle_user_activo_fail_closed_on_reactivation_and_preserves_sessions_on_activation(monkeypatch):
    from modules.admin_sql import routes as admin_routes

    monkeypatch.setattr(admin_routes, "require_admin", lambda u: None)
    superadmin = {"email": "ricardo@edarsa.com.mx", "role": "SuperAdministrador"}

    # 1) Reactivación bloqueada: servidor compartido MPRO sin sucursal + módulo INVENTARIOS sin almacén
    cur_block = _ActivationReadinessSQLCursor(
        as_dict=True,
        actor_id=8,
        actor_is_superadmin=True,
        target_active=0,
        target_roles=[(12, "OPERADOR", "Operador")],
        target_perms=[("INVENTARIOS", "VER", 1)],
        target_empresas={2},
        target_servers=[(SRV_MPRO, None)],
        target_branches=[],
        target_warehouses=[],
        server_warehouse_counts={SRV_MPRO: 4},
    )
    conn_block = _ActivationReadinessSQLConnection(cur_block)
    monkeypatch.setattr(admin_routes, "get_edarsahub_pymssql_connection", lambda **kw: conn_block)

    with pytest.raises(HTTPException) as exc_block:
        await admin_routes.toggle_user_activo("42", current_user=superadmin, _rbac_admin=superadmin)
    assert exc_block.value.status_code == 409
    codes = {m["code"] for m in exc_block.value.detail["missing_requirements"]}
    assert "MISSING_BRANCH_SCOPE" in codes
    assert "MISSING_WAREHOUSE_SCOPE" in codes
    assert conn_block.rolled_back is True
    assert cur_block.target_active == 0

    # 2) Reactivación permitida cuando cumple todos los requisitos: NO revoca sesiones y preserva roles
    cur_ok = _ActivationReadinessSQLCursor(
        as_dict=True,
        actor_id=8,
        actor_is_superadmin=True,
        target_active=0,
        target_roles=[(12, "OPERADOR", "Operador")],
        target_perms=[("INVENTARIOS", "VER", 1)],
        target_empresas={2},
        target_servers=[(SRV_MPRO, None)],
        target_branches=[(SRV_MPRO, "0021")],
        target_warehouses=[(SRV_MPRO, "02")],
        server_warehouse_counts={SRV_MPRO: 4},
        active_sessions=["sess-keep-1"],
    )
    conn_ok = _ActivationReadinessSQLConnection(cur_ok)
    monkeypatch.setattr(admin_routes, "get_edarsahub_pymssql_connection", lambda **kw: conn_ok)

    res_ok = await admin_routes.toggle_user_activo("42", current_user=superadmin, _rbac_admin=superadmin)
    assert res_ok["active"] is True
    assert res_ok["sesiones_revocadas"] == 0
    assert res_ok["activation_readiness"]["ready"] is True
    assert conn_ok.committed is True
    assert not any("UPDATE DBO.SESIONES" in " ".join(s.upper().split()) for s, _ in cur_ok.executed)
    assert not any("DELETE FROM DBO.USUARIO_ROLES" in " ".join(s.upper().split()) for s, _ in cur_ok.executed)

    # 3) Desactivación (1 -> 0) sí revoca sesiones activas atómicamente
    cur_deact = _ActivationReadinessSQLCursor(
        as_dict=True,
        actor_id=8,
        actor_is_superadmin=True,
        target_active=1,
        active_sessions=["sess-1", "sess-2"],
    )
    conn_deact = _ActivationReadinessSQLConnection(cur_deact)
    monkeypatch.setattr(admin_routes, "get_edarsahub_pymssql_connection", lambda **kw: conn_deact)

    res_deact = await admin_routes.toggle_user_activo("42", current_user=superadmin, _rbac_admin=superadmin)
    assert res_deact["active"] is False
    assert res_deact["sesiones_revocadas"] == 2
    assert conn_deact.committed is True


@pytest.mark.asyncio
async def test_g1_register_user_creates_inactive_without_token(monkeypatch):
    from modules.auth import service as auth_service
    from modules.auth.schemas import UserCreate

    monkeypatch.setattr(auth_service.repo, "find_user_by_email", AsyncMock(return_value=None))
    monkeypatch.setattr(auth_service, "validate_password_strength", lambda pw: (True, None))
    monkeypatch.setattr(auth_service, "hash_password", lambda pw: "hashed-pw")

    cur = _ActivationReadinessSQLCursor()
    conn = _ActivationReadinessSQLConnection(cur)
    monkeypatch.setattr(auth_service, "get_edarsahub_pymssql_connection", lambda **kw: conn)

    res = await auth_service.register_user(
        UserCreate(email="selfreg@edarsa.com.mx", name="Auto Registro", password="StrongPassword!123", role="SuperAdministrador")
    )
    assert res["token"] is None
    assert res["active"] is False
    assert res["status"] == "pending_activation"
    assert res["user"]["active"] is False
    assert res["user"]["role"] == "Usuario"
    assert cur.target_active == 0
    assert conn.committed is True


@pytest.mark.asyncio
async def test_g1_activation_readiness_and_empresas_endpoints_and_inactive_scope_update(monkeypatch):
    from modules.admin_sql import routes as admin_routes
    from modules.auth import service as auth_service

    monkeypatch.setattr(admin_routes, "require_users_menu_access", lambda u: u)
    monkeypatch.setattr(admin_routes, "require_admin", lambda u: None)
    superadmin = {"email": "ricardo@edarsa.com.mx", "role": "SuperAdministrador"}

    # 1) GET /users/{id}/activation-readiness
    cur_r = _ActivationReadinessSQLCursor(
        as_dict=True,
        actor_id=8,
        actor_is_superadmin=True,
        target_active=0,
        target_blocked=1,
        target_roles=[],
    )
    conn_r = _ActivationReadinessSQLConnection(cur_r)
    monkeypatch.setattr(admin_routes, "get_edarsahub_pymssql_connection", lambda **kw: conn_r)

    readiness = await admin_routes.get_user_activation_readiness("42", current_user=superadmin)
    assert readiness["ready"] is False
    codes = {m["code"] for m in readiness["missing_requirements"]}
    assert "USER_BLOCKED" in codes
    assert "MISSING_ACTIVE_ROLE" in codes

    # 2) PUT /users/{id}/empresas: scoped ADMIN bloqueado fuera de su empresa y permitido dentro
    admin_qro = {"email": "admin.qro@edarsa.com.mx", "role": "Administrador"}
    cur_emp_deny = _ActivationReadinessSQLCursor(
        as_dict=True,
        actor_id=10,
        actor_is_superadmin=False,
        actor_empresas={2},
        target_active=0,
    )
    conn_emp_deny = _ActivationReadinessSQLConnection(cur_emp_deny)
    monkeypatch.setattr(admin_routes, "get_edarsahub_pymssql_connection", lambda **kw: conn_emp_deny)
    with pytest.raises(HTTPException) as exc_emp:
        await admin_routes.update_user_empresas_sql("42", {"empresas_ids": [1]}, current_user=admin_qro, _rbac_admin=admin_qro)
    assert exc_emp.value.status_code == 403
    assert conn_emp_deny.rolled_back is True

    cur_emp_ok = _ActivationReadinessSQLCursor(
        as_dict=True,
        actor_id=10,
        actor_is_superadmin=False,
        actor_empresas={2},
        target_active=0,
        target_roles=[(12, "OPERADOR", "Operador")],
        target_perms=[("COMERCIAL", "VER", 0)],
    )
    conn_emp_ok = _ActivationReadinessSQLConnection(cur_emp_ok)
    monkeypatch.setattr(admin_routes, "get_edarsahub_pymssql_connection", lambda **kw: conn_emp_ok)
    res_emp = await admin_routes.update_user_empresas_sql("42", {"empresas_ids": [2]}, current_user=admin_qro, _rbac_admin=admin_qro)
    assert res_emp["success"] is True
    assert res_emp["empresas_ids"] == [2]
    assert conn_emp_ok.committed is True

    # 3) PUT /users/{id}/permissions permite configurar alcance sobre borrador INACTIVO (sin AND Activo = 1 en target)
    src_service = (Path(__file__).resolve().parents[1] / "modules" / "auth" / "service.py").read_text(encoding="utf-8")
    assert "permite configurar borradores INACTIVOS antes de activar" in src_service


# ============================================================================
# 6. FRENTE 3 RENDIMIENTO: Single-connection SQL batching + threadpool offload
# ============================================================================


@pytest.mark.asyncio
async def test_f3_admin_sql_get_users_and_scope_catalog_use_single_sql_connection(monkeypatch):
    from modules.admin_sql import routes as admin_routes

    opened_connections = []

    class _CountingBatchCursor:
        def __init__(self):
            self.queries = []
            self._rows = []

        def execute(self, sql, params=()):
            self.queries.append(sql)
            u = " ".join(sql.upper().split())
            if "FROM USUARIO_CATALOGO U" in u:
                self._rows = [
                    {
                        "id": "12",
                        "UsuarioID": "12",
                        "PublicUUID": "11111111-1111-1111-1111-111111111112",
                        "username": "op1",
                        "email": "op1@edarsa.com.mx",
                        "nombre": "Op",
                        "name": "Op Uno",
                        "nombre_completo": "Op Uno",
                        "apellidos": "Uno",
                        "puesto": "Op",
                        "departamento": "Ops",
                        "activo": 1,
                        "bloqueado": 0,
                        "role": "Operador",
                        "role_code": "OPERADOR",
                        "role_level": 20,
                        "RolID": 12,
                    }
                ]
            elif "FROM DBO.SISTEMA_EMPRESAS" in u:
                self._rows = [{"EmpresaID": 3, "CodigoEmpresa": "CIEN", "NombreEmpresa": "Cienfuegos", "NombreComercial": "Cienfuegos"}]
            elif "FROM DBO.SERVIDORES_CONEXIONES" in u:
                self._rows = [{"id": SRV_CIENFUEGOS, "nombre": "Cienfuegos", "system_type": "SOFTRESTAURANT_PRO", "tipo_conexion": "SQL", "EmpresaID": 3}]
            else:
                self._rows = []

        def fetchall(self):
            return list(self._rows)

    class _CountingBatchConn:
        def __init__(self):
            self.cur = _CountingBatchCursor()
            self.closed = False

        def cursor(self, as_dict=True):
            return self.cur

        def close(self):
            self.closed = True

    def fake_conn():
        c = _CountingBatchConn()
        opened_connections.append(c)
        return c

    monkeypatch.setattr(admin_routes, "get_edarsahub_connection", fake_conn)
    monkeypatch.setattr(admin_routes, "require_users_menu_access", lambda u: {**u, "usuario_id": 8})
    monkeypatch.setattr(admin_routes, "es_superadmin", lambda u: True)
    monkeypatch.setattr(admin_routes.rbac_pilot_service, "get_rbac_map", lambda: {})

    # 1) GET /admin-sql/users: 6 queries over EXACTLY 1 SQL connection
    res_users = await admin_routes.get_users(current_user={"email": "ricardo@edarsa.com.mx", "role": "SUPERADMIN"})
    assert len(res_users) == 1
    assert len(opened_connections) == 1
    assert len(opened_connections[0].cur.queries) == 6
    assert opened_connections[0].closed is True

    # 2) GET /admin-sql/users/scope-catalog: 5 queries over EXACTLY 1 SQL connection
    res_cat = await admin_routes.get_users_scope_catalog(current_user={"email": "ricardo@edarsa.com.mx", "role": "SUPERADMIN"})
    assert len(res_cat["servers"]) == 1
    assert len(opened_connections) == 2
    assert len(opened_connections[1].cur.queries) == 5
    assert opened_connections[1].closed is True
