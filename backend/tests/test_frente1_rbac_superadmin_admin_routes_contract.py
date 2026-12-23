import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials


def test_superadmin_supremum_grants_active_admin_permissions_unless_explicitly_denied(monkeypatch):
    from core.rbac_sql import service as svc_mod
    from core.rbac_sql.service import RBACSQLService

    # Case 1: SUPERADMIN missing direct row, but ADMIN_COMERCIAL has it and no active explicit deny -> ALLOWED
    def fake_fetch_one_allow(sql, params):
        if "COUNT_BIG(*)" in sql:
            return {"permitido": 0, "restriccion_sucursal": 0}
        if "CodigoRol))) = 'SUPERADMIN'" in sql and "NOT EXISTS" not in sql:
            return {"permitido": 1}
        if "NOT EXISTS" in sql:
            return {"permitido": 1}
        return None

    monkeypatch.setattr(svc_mod, "fetch_one_dict", fake_fetch_one_allow)
    res = RBACSQLService.get_permission_scope_by_code(8, "INTELIGENCIA_COMERCIAL_CONFIGURAR")
    assert res is not None
    assert res["permitido"] is True

    # Case 2: SUPERADMIN has an active explicit denial (NOT EXISTS returns empty) -> DENIED (fail-closed!)
    def fake_fetch_one_explicit_deny(sql, params):
        if "COUNT_BIG(*)" in sql:
            return {"permitido": 0, "restriccion_sucursal": 0}
        if "CodigoRol))) = 'SUPERADMIN'" in sql and "NOT EXISTS" not in sql:
            return {"permitido": 1}
        if "NOT EXISTS" in sql:
            return None
        return None

    monkeypatch.setattr(svc_mod, "fetch_one_dict", fake_fetch_one_explicit_deny)
    res_denied = RBACSQLService.get_permission_scope_by_code(8, "PERMISO_RESTRINGIDO_EXPLICITO")
    assert res_denied is None


def test_effective_permissions_merges_supremum_for_sql_superadmin(monkeypatch):
    from core.rbac_sql import service as svc_mod
    from core.rbac_sql.service import RBACSQLService

    monkeypatch.setattr(
        svc_mod,
        "fetch_one_dict",
        lambda sql, params: {"permitido": 1} if "SUPERADMIN" in sql else None,
    )

    def fake_fetch_all(sql, params):
        if "NOT EXISTS" in sql:
            return [{"PermissionCode": "INTELIGENCIA_COMERCIAL_CONFIGURAR"}, {"PermissionCode": "SERVIDORES_VER"}]
        return [{"PermissionCode": "SERVIDORES_VER"}]

    monkeypatch.setattr(svc_mod, "fetch_all_dict", fake_fetch_all)
    perms = RBACSQLService.get_effective_permissions(8)
    assert "SERVIDORES_VER" in perms
    assert "INTELIGENCIA_COMERCIAL_CONFIGURAR" in perms


@pytest.mark.asyncio
async def test_auth_roles_modulos_allows_canonical_superadmin_and_rejects_visor():
    from modules.auth.routes import get_modulos_disponibles

    res = await get_modulos_disponibles(current_user={"email": "sa@edarsa.com", "role": "SUPERADMIN"})
    assert isinstance(res, list) and len(res) > 0

    with pytest.raises(HTTPException) as exc:
        await get_modulos_disponibles(current_user={"email": "visor@edarsa.com", "role": "VISOR"})
    assert exc.value.status_code == 403


def test_admin_config_operativa_and_corporate_filters_reject_non_admin():
    from api.configuracion_operativa_unidades import _require_admin_config_operativa
    from modules.corporate_filters.router import _require_corporate_filters_admin

    assert _require_admin_config_operativa({"email": "sa@edarsa.com", "role": "SUPERADMIN"})["role"] == "SUPERADMIN"
    assert _require_corporate_filters_admin({"email": "adm@edarsa.com", "role": "ADMIN"})["role"] == "ADMIN"

    with pytest.raises(HTTPException) as exc1:
        _require_admin_config_operativa({"email": "op@edarsa.com", "role": "OPERADOR"})
    assert exc1.value.status_code == 403

    with pytest.raises(HTTPException) as exc2:
        _require_corporate_filters_admin({"email": "visor@edarsa.com", "role": "VISOR"})
    assert exc2.value.status_code == 403


def test_scheduler_resync_retry_route_attached_to_protected_handler():
    from api.admin_scheduler_resync import router

    retry_routes = [r for r in router.routes if getattr(r, "path", "").endswith("/resync/retry/{log_id}")]
    assert len(retry_routes) == 1
    assert retry_routes[0].endpoint.__name__ == "reintentar_resync_fallido"
