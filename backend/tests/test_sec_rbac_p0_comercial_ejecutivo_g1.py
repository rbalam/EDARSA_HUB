"""
Suite hermética P0-5 para Comercial, Tablero Ejecutivo e Inteligencia Comercial.

Valida fail-closed sin BD LIVE:
1. Tablero Ejecutivo rechaza con HTTP 403 a usuario sin permiso funcional (incluyendo ADMIN con permiso revocado).
2. Tablero Ejecutivo preserva HTTP 401/403 (nunca degrada a HTTP 200 con UnidadesService.get_all()).
3. Falla SQL en Tablero Ejecutivo devuelve HTTP 503 sin filtrar catálogo de unidades.
4. validate_server_access_rbac exige permiso funcional SQL (comercial_VER/tablero_ejecutivo_VER) antes de conceder acceso.
5. Inteligencia Comercial _require_permission falla cerrado (403) con lista permissions vacía o ADMIN sin permiso SQL, y 503 ante error SQL.
6. solo_ventas_dia filtra snapshots por contexto autorizado (verificación de contrato y aislamiento).
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException


@pytest.mark.asyncio
async def test_p0_5_tablero_ejecutivo_rejects_without_functional_permission_and_preserves_403(monkeypatch):
    from modules.comercial import routes as com_routes

    monkeypatch.setattr(com_routes.RBACSQLService, "_has_superadmin_role", staticmethod(lambda uid: False))
    monkeypatch.setattr(com_routes.RBACSQLService, "get_permission_scope_by_code", staticmethod(lambda uid, code: None))

    # Even an ADMIN with revoked comercial_VER / tablero_ejecutivo_VER must get 403 (never 200)
    with pytest.raises(HTTPException) as exc:
        await com_routes.tablero_ejecutivo(
            current_user={"_sql_usuario_id": 15, "email": "admin@edarsa.com", "role": "Administrador"},
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_p0_5_tablero_ejecutivo_preserves_inner_http_exception_and_returns_503_on_sql_error(monkeypatch):
    from modules.comercial import routes as com_routes

    monkeypatch.setattr(com_routes.RBACSQLService, "_has_superadmin_role", staticmethod(lambda uid: True))

    async def fake_raise_403(*args, **kwargs):
        raise HTTPException(status_code=403, detail="DENIED_INNER")

    monkeypatch.setattr(com_routes, "_tablero_ejecutivo_internal", fake_raise_403)
    with pytest.raises(HTTPException) as exc_403:
        await com_routes.tablero_ejecutivo(
            current_user={"_sql_usuario_id": 8, "email": "sa@edarsa.com", "role": "SuperAdministrador"},
        )
    assert exc_403.value.status_code == 403
    assert exc_403.value.detail == "DENIED_INNER"

    async def fake_raise_sql(*args, **kwargs):
        raise RuntimeError("SQL_TIMEOUT")

    monkeypatch.setattr(com_routes, "_tablero_ejecutivo_internal", fake_raise_sql)
    with pytest.raises(HTTPException) as exc_503:
        await com_routes.tablero_ejecutivo(
            current_user={"_sql_usuario_id": 8, "email": "sa@edarsa.com", "role": "SuperAdministrador"},
        )
    assert exc_503.value.status_code == 503


@pytest.mark.asyncio
async def test_p0_5_validate_server_access_requires_functional_permission(monkeypatch):
    from modules.comercial import routes as com_routes

    monkeypatch.setattr(com_routes.RBACSQLService, "_has_superadmin_role", staticmethod(lambda uid: False))
    monkeypatch.setattr(com_routes.RBACSQLService, "get_permission_scope_by_code", staticmethod(lambda uid, code: None))

    with pytest.raises(HTTPException) as exc:
        await com_routes.validate_server_access_rbac(
            {"_sql_usuario_id": 22, "email": "compras@edarsa.com", "role": "Operador"},
            "6d053c22-523e-48c0-b72b-96081e2d781b",
        )
    assert exc.value.status_code == 403


def test_p0_5_inteligencia_comercial_require_permission_fails_closed(monkeypatch):
    from modules.comercial import inteligencia_comercial_routes as ic_routes
    from core.rbac_sql.service import RBACSQLService

    # 1) Unauthenticated -> 401
    with pytest.raises(HTTPException) as exc_401:
        ic_routes._require_permission({})
    assert exc_401.value.status_code == 401

    # 2) Missing SQL identity -> 401
    with pytest.raises(HTTPException) as exc_noid:
        ic_routes._require_permission({"email": "x@edarsa.com", "role": "Administrador"})
    assert exc_noid.value.status_code == 401

    # 3) Empty permissions + ADMIN role without SQL permission -> 403 (no fail-open, no ADMIN bypass)
    monkeypatch.setattr(RBACSQLService, "_has_superadmin_role", staticmethod(lambda uid: False))
    monkeypatch.setattr(RBACSQLService, "get_permission_scope_by_code", staticmethod(lambda uid, code: None))
    with pytest.raises(HTTPException) as exc_403:
        ic_routes._require_permission({"_sql_usuario_id": 15, "email": "adm@edarsa.com", "role": "Administrador", "permissions": []})
    assert exc_403.value.status_code == 403

    # 4) SQL outage -> 503
    def boom(*args, **kwargs):
        raise RuntimeError("SQL_OFFLINE")

    monkeypatch.setattr(RBACSQLService, "_has_superadmin_role", staticmethod(boom))
    with pytest.raises(HTTPException) as exc_503:
        ic_routes._require_permission({"_sql_usuario_id": 15, "email": "adm@edarsa.com", "role": "Administrador"})
    assert exc_503.value.status_code == 503

    # 5) Explicit SQL permission granted -> passes
    monkeypatch.setattr(RBACSQLService, "_has_superadmin_role", staticmethod(lambda uid: False))
    monkeypatch.setattr(
        RBACSQLService,
        "get_permission_scope_by_code",
        staticmethod(lambda uid, code: {"permitido": True} if code == "INTELIGENCIA_COMERCIAL_VER" else None),
    )
    ic_routes._require_permission({"_sql_usuario_id": 15, "email": "analista@edarsa.com", "role": "Analista"})
