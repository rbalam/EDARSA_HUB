import pytest
from pathlib import Path


@pytest.mark.asyncio
async def test_create_server_mpro_allows_activation_without_mandatory_canonical_ids(monkeypatch):
    from core import server_registry as sr

    captured = {}

    def fake_write(query, params=None):
        captured["query"] = query
        captured["params"] = params
        return True

    monkeypatch.setattr(sr, "_execute_sql_write", fake_write)
    monkeypatch.setattr("core.secret_manager.encrypt_secret", lambda v: f"ENC:{v}")

    res = await sr.create_server(
        payload={
            "name": "MPRO_TEST_NUEVO",
            "system_type": "MPRO",
            "host": "127.0.0.1",
            "port": 1433,
            "database": "MPRO_DB",
            "username": "sa",
            "password": "secret-value",
            "active": True,
        }
    )

    assert res["success"] is True
    assert res["system_type"] == "MPRO"
    assert res["system_type_normalized"] == "MANAGEMENTPRO"
    # activo=True persisted, EmpresaID=None allowed (no unjustified mandatory canonical ID)
    assert captured["params"][11] is True
    assert captured["params"][16] is None


def test_validate_server_payload_rejects_missing_host_even_when_nombre_present():
    from core.server_registry import validate_server_payload

    with pytest.raises(ValueError, match="host"):
        validate_server_payload({"nombre": "MPRO_SIN_HOST", "system_type": "MPRO"}, mode="create")

    with pytest.raises(ValueError, match="system_type"):
        validate_server_payload({"nombre": "MPRO_SIN_TIPO", "host": "127.0.0.1"}, mode="create")


@pytest.mark.asyncio
async def test_update_server_allows_activating_inactive_server(monkeypatch):
    from core import server_registry as sr

    captured = {}

    monkeypatch.setattr(
        sr,
        "_get_server_by_id_from_sql",
        lambda server_id, include_inactive=False: {
            "id": server_id,
            "tipo_conexion": "DATA_SOURCE",
            "active": False,
        },
    )

    def fake_write(query, params=None):
        captured["query"] = query
        captured["params"] = params
        return True

    monkeypatch.setattr(sr, "_execute_sql_write", fake_write)

    res = await sr.update_server(
        server_id="11111111-1111-4111-8111-111111111111",
        payload={"active": True},
    )
    assert res["success"] is True
    assert "activo = %s" in captured["query"]
    assert True in captured["params"]


@pytest.mark.asyncio
async def test_api_local_access_resolves_empresa_from_sistema_empresasservidores(monkeypatch):
    from modules.api_connections import universal_test_routes as utr
    from modules.api_connections import assignment_repository as ar

    monkeypatch.setattr(utr, "resolve_sql_usuario_id", lambda user: 8)
    monkeypatch.setattr(utr, "can_access_permission_sql", lambda uid, perm: perm == "SERVIDORES_VER")
    monkeypatch.setattr(utr, "can_access_empresa_sql", lambda uid, eid: eid == 2)
    monkeypatch.setattr(
        ar,
        "list_api_operational_assignments",
        lambda conn_id: [{"empresa_id": 2, "rol_conexion": "VENTAS_DIA_API_LOCAL", "activo": True}],
    )

    allowed = await utr.get_api_connection_access_result(
        {"email": "admin@edarsa.com.mx"},
        {"id": "72f6e9a7-8ea2-4eb2-802e-4ee31753435e", "EmpresaID": None},
    )
    assert allowed["allowed"] is True
    assert allowed["status_code"] == 200

    # Negative: user without access to assigned empresa must be denied 403
    monkeypatch.setattr(utr, "can_access_empresa_sql", lambda uid, eid: False)
    denied = await utr.get_api_connection_access_result(
        {"email": "other@edarsa.com.mx"},
        {"id": "72f6e9a7-8ea2-4eb2-802e-4ee31753435e", "EmpresaID": None},
    )
    assert denied["allowed"] is False
    assert denied["status_code"] == 403
    assert denied["reason"] == "EMPRESA_SCOPE_DENIED"


def test_servidores_ui_contract_edit_without_password_active_switch_and_empresa_ids():
    src = (Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "Servidores.js").read_text(encoding="utf-8")
    assert "(!editingServer && !formData.password)" in src
    assert "server-active-switch" in src
    assert "/sistema/estructura-organizacional" in src
