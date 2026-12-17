from modules.integrations_center.routes import router
from modules.integrations_center.service import _attach_health, _normalize_connection
from modules.api_connections import api_universal_test_router


def test_api_inventory_operational_scope(monkeypatch):
    from modules.api_connections import assignment_repository as assignments
    from modules.integrations_center import service
    from core.auth import sql_user_identity
    from core.rbac_sql.service import RBACSQLService

    key = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    api = {"id": key, "connection_type": "API_LOCAL", "active": False, "scope": {"empresa_ids": []}}
    sql = {"id": "other", "connection_type": "DATA_SOURCE", "scope": {}}
    calls = []

    def read(query, params):
        calls.append(params)
        assert "es.Activo = 1" in query and key not in query
        return [{"servidor_id": key.upper(), "empresa_id": i, "empresa_nombre": str(i)}
                for i in (7, 7, 9)]

    monkeypatch.setattr(assignments, "fetch_all_dict_readonly", read)
    service._attach_api_assignments([api, sql], {}, True)
    assert calls == [(key,)]
    assert api["scope"] == {"empresa_ids": [7, 9], "operational_company_names": ["7", "9"]}
    assert not sql["scope"]
    monkeypatch.setattr(sql_user_identity, "resolve_sql_user_identity",
                        lambda _: {"activo": True, "usuario_id": 17})
    monkeypatch.setattr(RBACSQLService, "get_empresas", staticmethod(lambda _: [{"EmpresaID": 7}]))
    api["scope"] = {}
    service._attach_api_assignments([api], {}, False)
    assert api["scope"] == {"empresa_ids": [7], "operational_company_names": ["7"]}
    monkeypatch.setattr(assignments, "fetch_all_dict_readonly", lambda *_: [])
    api["scope"] = {}
    service._attach_api_assignments([api], {}, True)
    assert api["scope"]["operational_company_names"] == []
    api["scope"] = {}
    def unavailable(*_):
        raise RuntimeError("offline")
    monkeypatch.setattr(assignments, "fetch_all_dict_readonly", unavailable)
    service._attach_api_assignments([api], {}, True)
    assert "operational_company_names" not in api["scope"]


def test_api_inventory_retirement_contract(monkeypatch):
    from modules.api_connections import repository as repo
    calls = []
    monkeypatch.setattr(repo, "_sql_fetch_all", lambda query, params: calls.append(query) or [])
    repo.list_api_connections_sql(include_inactive=True)
    repo.list_api_connections_sql(include_inactive=False)
    assert "sc.activo = 1 OR NOT EXISTS" in calls[0]
    assert "baja.accion = 'DELETE'" in calls[0]
    assert "baja.servidor_id = sc.id" in calls[0]
    assert "baja.fecha >= sc.updated_at" in calls[0]
    assert "AND sc.activo = 1" in calls[1] and "baja." not in calls[1]


def test_gate5b_router_is_read_only():
    paths = {route.path for route in router.routes}
    assert "/integrations-center/overview" in paths
    assert "/integrations-center/connections" in paths
    assert "/integrations-center/connections/{connection_id}" in paths
    assert "/integrations-center/catalogs" in paths
    assert "/integrations-center/communications" in paths
    gate5b_paths = {
        "/integrations-center/overview",
        "/integrations-center/connections",
        "/integrations-center/connections/{connection_id}",
        "/integrations-center/catalogs",
        "/integrations-center/communications",
    }
    for route in router.routes:
        if route.path in gate5b_paths:
            assert set(route.methods or ()) <= {"GET"}


def test_gate5b_facade_is_mounted_on_existing_root_api_router():
    paths = {route.path for route in api_universal_test_router.routes}
    assert "/integrations-center/overview" in paths
    assert "/integrations-center/connections" in paths
    assert "/integrations-center/catalogs" in paths
    assert "/integrations-center/communications" in paths


def test_gate5b_never_projects_secret_values():
    raw = {
        "id": "11111111-1111-1111-1111-111111111111",
        "nombre": "Prueba",
        "tipo_conexion": "DATA_SOURCE",
        "system_type": "MPRO",
        "activo": True,
        "password": "NO_DEBE_SALIR",
        "password_encrypted": "enc:v1:NO_DEBE_SALIR",
        "api_key": "NO_DEBE_SALIR",
        "api_key_encrypted": "enc:v1:NO_DEBE_SALIR",
        "password_configured": True,
        "api_key_configured": True,
    }
    result = _normalize_connection(raw, "server_registry")
    serialized = repr(result)
    assert "NO_DEBE_SALIR" not in serialized
    assert "password" not in result
    assert "api_key" not in result
    assert result["secret_metadata"] == {
        "password_configured": True,
        "api_key_configured": True,
    }


def test_active_flag_does_not_invent_connection_health():
    result = _normalize_connection(
        {
            "id": "22222222-2222-2222-2222-222222222222",
            "nombre": "Activo sin evidencia",
            "tipo_conexion": "DATA_SOURCE",
            "activo": True,
        },
        "server_registry",
    )
    assert result["active"] is True
    assert result["health"]["status"] == "UNKNOWN"
    assert result["health"]["has_evidence"] is False


def test_health_is_attached_only_from_canonical_evidence():
    result = _normalize_connection(
        {
            "id": "33333333-3333-3333-3333-333333333333",
            "nombre": "Con evidencia",
            "tipo_conexion": "API_LOCAL",
            "activo": False,
        },
        "api_connections",
    )
    _attach_health(
        result,
        {
            "EstadoConexion": "CONNECTED",
            "UltimaPruebaUTC": "2026-09-09T18:00:00Z",
            "LatenciaMs": 42,
        },
    )
    assert result["active"] is False
    assert result["health"]["status"] == "CONNECTED"
    assert result["health"]["has_evidence"] is True
    assert result["health"]["source"] == "dbo.Servidores_ConexionEstado"



def test_canonical_scope_contract_is_not_hardcoded():
    result = _normalize_connection(
        {
            "id": "44444444-4444-4444-4444-444444444444",
            "nombre": "Chapur Enterprise",
            "tipo_conexion": "DATA_SOURCE",
            "system_type": "SOFTRESTAURANT",
            "activo": True,
        },
        "server_registry",
    )
    assert result["scope"]["unidad_negocio_ids"] == []
    assert result["scope"]["unit_mapping_status"] == "NOT_EXPLICIT_IN_CONNECTION_CONTRACT"
    assert result["scope"]["source"] == "dbo.Servidores_Conexiones"



def test_connection_homologation_is_fail_closed_by_default():
    result = _normalize_connection(
        {
            "id": "55555555-5555-5555-5555-555555555555",
            "nombre": "SoftRestaurant Enterprise",
            "tipo_conexion": "DATA_SOURCE",
            "system_type": "SOFTRESTAURANT",
            "activo": True,
        },
        "server_registry",
    )

    assert result["homologation"]["status"] == "NOT_ASSESSED"
    assert result["homologation"]["profile_id"] is None
    assert result["homologation"]["certification_source"] is None


def test_gate5b_projects_persisted_inventory_filters_from_server_registry():
    # La fachada no debe esconder los conceptos guardados ni inventar vacios
    # que posteriormente se interpretan como una seleccion del usuario.
    source = {
        "id": "66666666-6666-6666-6666-666666666666",
        "nombre": "ManagementPro",
        "tipo_conexion": "DATA_SOURCE",
        "system_type": "MPRO",
        "tipos_movimiento": ["050", "106", "108", "109", "112", "506", "508", "509", "510", "512"],
        "categorias": ["C01"],
        "departamentos": ["D01"],
        "activo": True,
        "password": "NO_DEBE_SALIR",
    }
    projected = _normalize_connection(source, "server_registry")
    for key in ("tipos_movimiento", "categorias", "departamentos"):
        assert projected[key] == source[key]
    assert projected["tipos_movimiento"][1] == "106"
    assert "NO_DEBE_SALIR" not in repr(projected)


def test_gate5b_unconfigured_api_connection_keeps_empty_catalog_defaults():
    source = {"id": "77777777-7777-7777-7777-777777777777", "tipo_conexion": "API_LOCAL"}
    projected = _normalize_connection(source, "api_connections")
    assert projected["tipos_movimiento"] == []
    assert projected["categorias"] == []
    assert projected["departamentos"] == []

def test_health_sync_timestamps_are_timezone_explicit_without_database_writes():
    import pytest
    from datetime import datetime, timedelta, timezone
    from modules.integrations_runtime.sync_ledger import _utc_naive, mark_sync_finished
    from modules.integrations_runtime.health import persist_connection_health

    with pytest.raises(ValueError, match="timezone-aware"):
        _utc_naive(datetime(2026, 12, 9, 1, 0))
    mexico = timezone(timedelta(hours=-6))
    assert _utc_naive(datetime(2026, 12, 9, 1, 0, tzinfo=mexico)) == datetime(2026, 12, 9, 7, 0)
    with pytest.raises(ValueError, match="nonnegative"):
        persist_connection_health("00000000-0000-0000-0000-000000000001", success=True, latency_ms=-1)
    with pytest.raises(ValueError, match="boolean"):
        persist_connection_health("00000000-0000-0000-0000-000000000001", success=1)
    class NoSqlCursor:
        def execute(self, *_a, **_kw):
            raise AssertionError("No SQL for invalid timestamp")
    with pytest.raises(ValueError, match="timezone-aware"):
        mark_sync_finished(NoSqlCursor(), "synthetic", finished_at_utc=datetime(2026, 12, 9))

def test_gate5b_coverage_by_type_is_scoped_and_fail_closed(monkeypatch):
    import asyncio
    from modules.integrations_center import service

    sql_without_evidence = _normalize_connection(
        {"id": "a", "tipo_conexion": "DATA_SOURCE", "activo": True},
        "server_registry",
    )
    sql_with_error_evidence = _normalize_connection(
        {"id": "b", "tipo_conexion": "DATA_SOURCE", "activo": False},
        "server_registry",
    )
    _attach_health(sql_with_error_evidence, {"EstadoConexion": "ERROR"})

    api_without_evidence = _normalize_connection(
        {"id": "c", "tipo_conexion": "API_LOCAL", "activo": False},
        "api_connections",
    )
    api_without_evidence["health"]["status"] = "CONNECTED"
    api_without_evidence["health"]["has_evidence"] = "true"
    allowed_connections = [sql_without_evidence, sql_with_error_evidence, api_without_evidence]

    async def authorized_list(_user, *, include_inactive=True):
        assert include_inactive is True
        return allowed_connections

    monkeypatch.setattr(service, "list_connections", authorized_list)
    monkeypatch.setattr(service.repository, "get_sync_summary", lambda: {})
    monkeypatch.setattr(service.repository, "get_universal_infra_summary", lambda: {})
    overview = asyncio.run(service.get_overview({"id": "synthetic"}))
    evidence = overview["connections"]["by_type_evidence"]

    assert evidence["DATA_SOURCE"] == {
        "total": 2, "with_health_evidence": 1, "without_health_evidence": 1,
    }
    assert evidence["API_LOCAL"] == {
        "total": 1, "with_health_evidence": 0, "without_health_evidence": 1,
    }
    assert sum(v["total"] for v in evidence.values()) == overview["connections"]["total"]
    assert sum(v["with_health_evidence"] for v in evidence.values()) == overview["connections"]["with_health_evidence"]
    assert overview["connections"]["active"] == 1

def test_sync_overview_utc_dates_do_not_conflate_legacy_local(monkeypatch):
    from modules.integrations_center import repository

    captured = []
    def fake_rows(sql, params=()):
        assert not params
        captured.append(sql)
        return [{
            "total_runs": 5, "running_runs": 2, "contextualized_runs": 1,
            "idempotent_runs": 3, "finished_utc_runs": 1,
            "finished_legacy_local_only_runs": 2,
            "last_finished_at": "2026-12-10T06:00:00.000Z",
        }]

    monkeypatch.setattr(repository, "_rows", fake_rows)
    result = repository.get_sync_summary()
    sql = captured[0]
    assert "MAX(FinishedAtUTC)" in sql
    assert "FinishedAtMexico AS datetime2" not in sql
    assert "Status IN ('IN_PROGRESS', 'RUNNING')" in sql
    assert "FinishedAtUTC IS NULL AND FinishedAtMexico IS NOT NULL" in sql
    assert result["last_finished_at"].endswith("Z")
    assert result["running_runs"] == 2
    assert result["contextualized_runs"] == 1
    assert result["finished_utc_runs"] == 1
    assert result["finished_legacy_local_only_runs"] == 2


def test_sync_overview_no_utc_evidence_is_unknown_not_guessed(monkeypatch):
    from modules.integrations_center import repository

    monkeypatch.setattr(repository, "_rows", lambda *_args, **_kwargs: [{
        "total_runs": 25, "finished_utc_runs": 0,
        "finished_legacy_local_only_runs": 25, "last_finished_at": None,
    }])
    result = repository.get_sync_summary()
    assert result["total_runs"] == 25
    assert result["last_finished_at"] is None
    assert result["finished_utc_runs"] == 0
    assert result["finished_legacy_local_only_runs"] == 25
