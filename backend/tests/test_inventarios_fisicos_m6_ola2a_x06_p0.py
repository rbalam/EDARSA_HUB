"""Pruebas herméticas M6 Ola 2A — X-06 P0 (MPRO Shared-Server, Config Asignaciones RBAC/ID, POST /workflows scope)."""
import inspect
import pytest
from fastapi import HTTPException

from modules.fase2_operativo import sql_repository
from modules.fase2_operativo.services.orquestador_service import OrquestadorService
from modules.fase2_operativo.routes import workflow_routes
from modules.fase2_operativo.api_schemas import WorkflowCreateRequest
from modules.configuracion.routes import config_asignaciones_routes
from modules.configuracion.repositories.config_asignaciones_repository import ConfigAsignacionesRepository


@pytest.mark.asyncio
async def test_sql_repository_obtener_config_asignacion_strict_unidad_failclosed(monkeypatch):
    captured = {}

    async def fake_exec(query, params=()):
        captured["query"] = query
        captured["params"] = params
        return [{"id": "CFG-1", "usuario_responsable_id": "U-1"}]

    monkeypatch.setattr(sql_repository, "_execute_sql_async", fake_exec)

    res_none = await sql_repository.obtener_config_asignacion(
        "SRV-MPRO", "0001", unidad_negocio_id=None, strict_unidad=True
    )
    assert res_none is None
    assert "query" not in captured

    res_strict = await sql_repository.obtener_config_asignacion(
        "SRV-MPRO", "0001", unidad_negocio_id="UN-130QRO", strict_unidad=True
    )
    assert res_strict["id"] == "CFG-1"
    assert "UnidadNegocioID = %s" in captured["query"]
    assert "UnidadNegocioID IS NULL" not in captured["query"]

    captured.clear()
    await sql_repository.obtener_config_asignacion(
        "SRV-MPRO", "0001", unidad_negocio_id="UN-130QRO", strict_unidad=False
    )
    assert "CASE WHEN UnidadNegocioID = %s THEN 0 ELSE 1 END" in captured["query"]


@pytest.mark.asyncio
async def test_orquestador_shared_server_resolves_unique_unit_and_fails_closed_on_ambiguity(monkeypatch):
    from modules.fase2_operativo.services import orquestador_service as orq_mod

    shared_units = [
        {"unidad_negocio_pk": "PK-ORIGEN", "server_id": "SRV-MPRO", "codigo": "ORIGEN", "nombre": "Origen", "sucursal_origen_id": "01"},
        {"unidad_negocio_pk": "PK-130QRO", "server_id": "SRV-MPRO", "codigo": "130QRO", "nombre": "130 QRO", "sucursal_origen_id": "02"},
    ]
    monkeypatch.setattr(orq_mod.UnidadesService, "get_all", staticmethod(lambda: shared_units))

    calls = []

    async def fake_obtener_cfg(server_id, almacen_id, unidad_negocio_id=None, strict_unidad=False):
        calls.append((server_id, almacen_id, unidad_negocio_id, strict_unidad))
        if strict_unidad and not unidad_negocio_id:
            return None
        return {"id": "CFG-QRO", "usuario_responsable_id": "USR-QRO"}

    async def fake_user(uid):
        return {"id": uid, "name": "Gerente QRO", "email": "qro@edarsa.mx"}

    monkeypatch.setattr(orq_mod, "obtener_config_asignacion", fake_obtener_cfg)
    monkeypatch.setattr(orq_mod, "obtener_usuario_por_id", fake_user)

    svc = OrquestadorService()

    pk, is_shared = svc._resolver_contexto_unidad_canonica("SRV-MPRO", "02", "130 QRO", None)
    assert pk == "PK-130QRO"
    assert is_shared is True

    resp = await svc._obtener_usuario_responsable_sql(
        "SRV-MPRO", "0001", unidad_negocio_id=pk, strict_unidad=is_shared
    )
    assert resp is not None and resp["id"] == "USR-QRO"
    assert calls[-1] == ("SRV-MPRO", "0001", "PK-130QRO", True)

    pk_bad, is_shared_bad = svc._resolver_contexto_unidad_canonica("SRV-MPRO", "99", "DESCONOCIDA", None)
    assert pk_bad is None
    assert is_shared_bad is True
    resp_bad = await svc._obtener_usuario_responsable_sql(
        "SRV-MPRO", "0001", unidad_negocio_id=pk_bad, strict_unidad=is_shared_bad
    )
    assert resp_bad is None


def test_config_asignaciones_routes_explicit_rbac_and_preserves_validar_alcance_usuario():
    src = inspect.getsource(config_asignaciones_routes)
    assert "Depends(get_current_user)" not in src
    assert 'require_explicit_permission("CONFIG_VER")' in src
    assert 'require_explicit_permission("CONFIG_EDITAR")' in src
    assert callable(config_asignaciones_routes.validar_alcance_usuario)


@pytest.mark.asyncio
async def test_config_asignaciones_resolver_responsable_aliases_lowercase_id_and_unit_scope(monkeypatch):
    from modules.configuracion.repositories import config_asignaciones_repository as repo_mod

    captured = {}

    async def fake_exec(query, params=()):
        captured["query"] = query
        captured["params"] = params
        return [{"id": "USR-99", "ID": "USR-99", "nombre": "Resp 99", "email": "r99@edarsa.mx", "config_id": "CFG-99"}]

    monkeypatch.setattr(repo_mod, "_execute_sql_async", fake_exec)
    repo = ConfigAsignacionesRepository(None)

    assert await repo.resolver_responsable("SRV-MPRO", "0001", unidad_negocio_pk=None, strict_unidad=True) is None

    row = await repo.resolver_responsable("SRV-MPRO", "0001", unidad_negocio_pk="PK-130QRO", strict_unidad=True)
    assert row["id"] == "USR-99"
    assert row["ID"] == "USR-99"
    assert "UsuarioResponsableID as id" in captured["query"]
    assert "UnidadNegocioID = %s" in captured["query"]


@pytest.mark.asyncio
async def test_config_asignaciones_resolver_test_handles_uppercase_id_and_passes_unit(monkeypatch):
    shared_units = [
        {"unidad_negocio_pk": "PK-ORIGEN", "server_id": "SRV-MPRO"},
        {"unidad_negocio_pk": "PK-130QRO", "server_id": "SRV-MPRO"},
    ]
    monkeypatch.setattr(config_asignaciones_routes.UnidadesService, "get_all", staticmethod(lambda: shared_units))

    async def fake_validar(user, pk):
        return True

    async def fake_ctx(user, pk):
        return {"server_id": "SRV-MPRO"}

    recorded = {}

    class FakeRepo:
        async def resolver_responsable(self, server_id, almacen_id, unidad_negocio_pk=None, strict_unidad=False):
            recorded["args"] = (server_id, almacen_id, unidad_negocio_pk, strict_unidad)
            return {"ID": "USR-UPPER", "nombre": "Responsable Upper", "config_id": "CFG-U"}

    monkeypatch.setattr(config_asignaciones_routes, "validar_alcance_usuario", fake_validar)
    monkeypatch.setattr("core.context_resolver.resolve_unidad_context", fake_ctx)
    monkeypatch.setattr(config_asignaciones_routes, "get_config_asignaciones_repository", lambda db: FakeRepo())

    res = await config_asignaciones_routes.resolver_responsable_test(
        unidad_negocio_pk="PK-130QRO",
        almacen_id="0001",
        current_user={"id": "U-1", "email": "u1@edarsa.mx"},
    )
    assert res["data"]["responsable_encontrado"] is True
    assert res["data"]["usuario_responsable_id"] == "USR-UPPER"
    assert recorded["args"] == ("SRV-MPRO", "0001", "PK-130QRO", True)


@pytest.mark.asyncio
async def test_workflow_routes_crear_workflow_enforces_procesado_id_scope_failclosed(monkeypatch):
    monkeypatch.setattr(workflow_routes, "get_allowed_unidad_pks", lambda user, perms: ["PK-ORIGEN"])

    async def fake_resolve_missing(procesado_id):
        return None

    monkeypatch.setattr(workflow_routes, "_resolve_procesado_scope_record", fake_resolve_missing)

    req = WorkflowCreateRequest(procesado_id="PROC-AJENO", diferencias=[])
    with pytest.raises(HTTPException) as exc:
        await workflow_routes.crear_workflow(req, current_user={"id": "USR-1", "email": "u1@edarsa.mx"})
    assert exc.value.status_code == 403
