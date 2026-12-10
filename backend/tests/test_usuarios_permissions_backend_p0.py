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
