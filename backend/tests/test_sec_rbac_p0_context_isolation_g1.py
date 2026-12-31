"""
Suite hermética P0-2 / P0-3 / P0-4 para rbac_context_sql y sistema_users_sql.

Valida fail-closed sin BD LIVE:
1. ADMIN con permiso revocado en SQL es rechazado (403) — sin bypass por es_admin().
2. ADMIN intentando asignar RolID=SUPERADMIN en Usuario_RolesContexto -> 403.
3. ADMIN intentando auto-asignarse rol contextual (actor_id == usuario_id) -> 403.
4. ADMIN intentando escribir contexto global (empresa_id=None) -> 403.
5. ADMIN intentando modificar por PUT una asignación contextual de otra empresa -> 403.
6. Actor no-SUPERADMIN sin alcance explícito (empresas/unidades/sucursales vacíos) en GET /sistema/usuarios -> 403.
7. _actor_can_access_target_user retorna False cuando has_actor_scope es False (fail-closed).
8. Falla SQL al resolver alcance en _get_actor_scope -> HTTP 503 (nunca silent pass fail-open).
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException


@pytest.mark.asyncio
async def test_p0_3_admin_with_revoked_sql_permission_is_blocked_on_context_and_sistema_users(monkeypatch):
    from modules.rbac_context_sql import routes as rc_routes
    from modules.sistema_users_sql import routes as su_routes

    monkeypatch.setattr(rc_routes, "enrich_current_user_with_sql_id", lambda u: {**u, "usuario_id": 10})
    monkeypatch.setattr(rc_routes, "_fetch_one", lambda sql, params=(): None)
    monkeypatch.setattr(rc_routes, "_fetch_all", lambda sql, params=(): [])

    with pytest.raises(HTTPException) as exc1:
        await rc_routes.crear_rol_contexto_usuario(
            usuario_id=50,
            body={"rol_id": 4, "empresa_id": 1},
            current_user={"id": "adm-10", "usuario_id": 10, "email": "adm@edarsa.com", "role": "Administrador"},
        )
    assert exc1.value.status_code == 403

    monkeypatch.setattr(su_routes, "enrich_current_user_with_sql_id", lambda u: {**u, "usuario_id": 10})
    monkeypatch.setattr(su_routes, "_fetch_one", lambda sql, params=(): None)
    monkeypatch.setattr(su_routes, "_fetch_all", lambda sql, params=(): [])

    with pytest.raises(HTTPException) as exc2:
        await su_routes.listar_usuarios(
            current_user={"id": "adm-10", "usuario_id": 10, "email": "adm@edarsa.com", "role": "Administrador"},
        )
    assert exc2.value.status_code == 403


@pytest.mark.asyncio
async def test_p0_2_admin_cannot_assign_superadmin_or_self_escalate_in_rbac_context(monkeypatch):
    from modules.rbac_context_sql import routes as rc_routes

    monkeypatch.setattr(rc_routes, "enrich_current_user_with_sql_id", lambda u: {**u, "usuario_id": 10})
    monkeypatch.setattr(
        rc_routes,
        "_fetch_all",
        lambda sql, params=(): [{"EmpresaID": 1, "UnidadNegocioID": "UN_1", "SucursalID": 10}],
    )

    def fake_fetch_one(sql, params=()):
        if "Usuario_PermisosRolModulo" in sql:
            return {"Permitido": 1}
        if "EsSuperAdmin" in sql:
            return None
        if "FROM dbo.Usuario_Roles" in sql:
            return {"RolID": 1, "CodigoRol": "SUPERADMIN", "NombreRol": "SuperAdministrador", "NivelJerarquia": 100, "Activo": 1}
        if "MaxNivel" in sql:
            return {"MaxNivel": 90}
        return {"UsuarioID": 50, "Activo": 1}

    monkeypatch.setattr(rc_routes, "_fetch_one", fake_fetch_one)

    # 1) ADMIN -> SUPERADMIN blocked
    with pytest.raises(HTTPException) as exc_sa:
        await rc_routes.crear_rol_contexto_usuario(
            usuario_id=50,
            body={"rol_id": 1, "empresa_id": 1},
            current_user={"id": "adm-10", "usuario_id": 10, "email": "adm@edarsa.com", "role": "Administrador"},
        )
    assert exc_sa.value.status_code == 403
    assert "SUPERADMIN" in str(exc_sa.value.detail)

    # 2) Self-assignment blocked
    with pytest.raises(HTTPException) as exc_self:
        await rc_routes.crear_rol_contexto_usuario(
            usuario_id=10,
            body={"rol_id": 4, "empresa_id": 1},
            current_user={"id": "adm-10", "usuario_id": 10, "email": "adm@edarsa.com", "role": "Administrador"},
        )
    assert exc_self.value.status_code == 403

    # 3) Global null empresa_id blocked for non-SUPERADMIN
    with pytest.raises(HTTPException) as exc_null_emp:
        await rc_routes.crear_rol_contexto_usuario(
            usuario_id=50,
            body={"rol_id": 4, "empresa_id": None},
            current_user={"id": "adm-10", "usuario_id": 10, "email": "adm@edarsa.com", "role": "Administrador"},
        )
    assert exc_null_emp.value.status_code == 403


@pytest.mark.asyncio
async def test_p0_2_and_p0_4_put_roles_contexto_blocks_cross_company_target(monkeypatch):
    from modules.rbac_context_sql import routes as rc_routes

    monkeypatch.setattr(rc_routes, "enrich_current_user_with_sql_id", lambda u: {**u, "usuario_id": 10})
    monkeypatch.setattr(
        rc_routes,
        "_fetch_all",
        lambda sql, params=(): [{"EmpresaID": 1, "UnidadNegocioID": "UN_1", "SucursalID": 10}],
    )

    def fake_fetch_one(sql, params=()):
        if "Usuario_PermisosRolModulo" in sql:
            return {"Permitido": 1}
        if "EsSuperAdmin" in sql:
            return None
        if "WHERE UsuarioRolContextoID = %s" in sql:
            return {"UsuarioRolContextoID": 99, "UsuarioID": 50, "EmpresaID": 2, "UnidadNegocioID": "UN_2", "SucursalID": 20}
        return None

    monkeypatch.setattr(rc_routes, "_fetch_one", fake_fetch_one)

    with pytest.raises(HTTPException) as exc_put:
        await rc_routes.actualizar_rol_contexto(
            usuario_rol_contexto_id=99,
            body={"rol_id": 4, "empresa_id": 1},
            current_user={"id": "adm-10", "usuario_id": 10, "email": "adm@edarsa.com", "role": "Administrador"},
        )
    assert exc_put.value.status_code == 403


@pytest.mark.asyncio
async def test_p0_4_sistema_users_empty_scope_and_sql_outage_fail_closed(monkeypatch):
    from modules.sistema_users_sql import routes as su_routes

    assert su_routes._actor_can_access_target_user(
        {"is_global": False, "empresas": set(), "unidades": set(), "sucursales": set()},
        {"empresas": {1}, "unidades": set(), "sucursales": set()},
    ) is False

    monkeypatch.setattr(su_routes, "enrich_current_user_with_sql_id", lambda u: {**u, "usuario_id": 20})
    monkeypatch.setattr(
        su_routes,
        "_fetch_one",
        lambda sql, params=(): {"Permitido": 1} if "Usuario_PermisosRolModulo" in sql else None,
    )
    monkeypatch.setattr(su_routes, "_fetch_all", lambda sql, params=(): [])

    with pytest.raises(HTTPException) as exc_empty:
        await su_routes.listar_usuarios(
            current_user={"id": "u-20", "usuario_id": 20, "email": "admin@edarsa.com", "role": "Administrador"},
        )
    assert exc_empty.value.status_code == 403

    def failing_fetch_all(sql, params=()):
        raise RuntimeError("SQL_DOWN")

    monkeypatch.setattr(su_routes, "_fetch_all", failing_fetch_all)
    with pytest.raises(HTTPException) as exc_503:
        await su_routes.listar_usuarios(
            current_user={"id": "u-20", "usuario_id": 20, "email": "admin@edarsa.com", "role": "Administrador"},
        )
    assert exc_503.value.status_code == 503
