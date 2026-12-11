"""
EDARSAHUB BOS — Frente 3/6: Servidores SQL (Registro, Diagnóstico y Salud)
==========================================================================
Pruebas herméticas de contrato para backend/server.py y backend/core/server_registry.py:
- Registro SQL funcional sin conectividad previa ni homologación (Soft Enterprise,
  ManagementPro y SoftRestaurant).
- Separación entre Guardar configuración y Probar conexión.
- Cero falsos positivos en diagnóstico y ping (raise_on_error=True + resultado vacío).
- Clasificación específica: DNS, timeout, autenticación/credenciales inválidas,
  servidor inalcanzable, base de datos y cooldown.
- Persistencia de salud vía Servidores_ConexionEstado (persist_connection_health).
- Cifrado fail-closed en create_server / update_server sin fuga de secretos.
- RBAC explícito, aislamiento empresa/sucursal/servidor, resolución de ID legado
  y protección CORE.
- Compatibilidad con sincronizaciones autorizadas (include_inactive=False por defecto).
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import secret_manager, server_registry


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw_type", "expected_normalized", "label"),
    [
        ("SOFT_ENTERPRISE", "UNKNOWN", "Soft Enterprise"),
        ("MPRO", "MANAGEMENTPRO", "ManagementPro"),
        ("SOFTRESTAURANT", "SOFTRESTAURANT", "SoftRestaurant"),
        ("SR", "SOFTRESTAURANT", "SoftRestaurant SR"),
    ],
)
async def test_sql_create_supports_soft_enterprise_mpro_and_softrestaurant_offline(
    monkeypatch, raw_type, expected_normalized, label
):
    import core.db as core_db
    import server as srv

    monkeypatch.setenv("SERVER_SECRET_KEY", Fernet.generate_key().decode())
    secret_manager.reset_fernet_cache()

    # Si intentara probar red al guardar con test_before_save=False, debe fallar el test
    monkeypatch.setattr(
        core_db,
        "sql_health_check",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("No debe probar red al guardar")),
    )
    writes = []
    monkeypatch.setattr(server_registry, "_execute_sql_write", lambda q, p: writes.append((q, p)) or True)

    req = srv.ServerCreate(
        name=f"SQL {label} Offline",
        host="10.99.88.77",
        port=1433,
        database="DB_OFFLINE",
        username="edarsa_ro",
        password="OfflineSecret#2026!",
        system_type=raw_type,
    )
    res = await srv.create_server(req, current_user={"email": "sa@synthetic.invalid", "role": "SUPERADMIN"}, _rbac={})

    assert res["system_type"] == raw_type
    assert res["system_type_normalized"] == expected_normalized
    assert res["homologation_status"] == "NOT_ASSESSED"
    assert res["connectivity_tested"] is False
    assert res["config_origin"] == "EDARSAHUB_SQL"
    assert res["sync_status"] == "SQL_ONLY"
    assert len(writes) == 1
    _q, params = writes[0]
    # Password cifrado con enc:v1: y visible_en_operaciones=False por defecto
    assert secret_manager.is_encrypted_secret(params[8])
    assert "OfflineSecret#2026!" not in repr(params)
    assert params[12] is False


@pytest.mark.asyncio
async def test_sql_create_encryption_fail_closed_rejects_plaintext_and_returns_503(monkeypatch):
    import server as srv

    monkeypatch.delenv("SERVER_SECRET_KEY", raising=False)
    secret_manager.reset_fernet_cache()

    sql_called = False

    def fail_if_sql(*_a, **_kw):
        nonlocal sql_called
        sql_called = True
        raise AssertionError("No debe escribir en SQL si falla el cifrado")

    monkeypatch.setattr(server_registry, "_execute_sql_write", fail_if_sql)

    req = srv.ServerCreate(
        name="SQL Sin Fernet",
        host="10.99.88.78",
        port=1433,
        database="DB_NOKEY",
        username="edarsa_ro",
        password="PlainPasswordForbidden#99",
        system_type="SOFT_ENTERPRISE",
    )
    with pytest.raises(HTTPException) as exc_info:
        await srv.create_server(req, current_user={"email": "sa@synthetic.invalid", "role": "SUPERADMIN"}, _rbac={})

    assert exc_info.value.status_code == 503
    assert "PlainPasswordForbidden#99" not in str(exc_info.value.detail)
    assert sql_called is False


@pytest.mark.asyncio
async def test_sql_update_encryption_fail_closed_and_preserves_masked_password(monkeypatch):
    monkeypatch.delenv("SERVER_SECRET_KEY", raising=False)
    secret_manager.reset_fernet_cache()

    existing_id = str(uuid.uuid4())
    writes = []
    monkeypatch.setattr(
        server_registry,
        "_get_server_by_id_from_sql",
        lambda sid, include_inactive=False, raise_on_error=False: {
            "id": existing_id,
            "tipo_conexion": "DATA_SOURCE",
            "es_editable_ui": True,
            "active": True,
        },
    )
    monkeypatch.setattr(server_registry, "_execute_sql_write", lambda q, p: writes.append((q, p)) or True)

    # 1. Rotar password sin SERVER_SECRET_KEY -> falla cerrado sin escribir en SQL
    res_fail = await server_registry.update_server(
        existing_id,
        {"password": "NewPlainSecret#77"},
    )
    assert res_fail["success"] is False
    assert res_fail["sync_status"] == "SECRET_ENCRYPTION_ERROR"
    assert "NewPlainSecret#77" not in repr(res_fail)
    assert writes == []

    # 2. Enviar password enmascarado -> preserva secreto existente sin tocar password_encrypted
    res_masked = await server_registry.update_server(
        existing_id,
        {"name": "Nombre Editado", "password": "********"},
    )
    assert res_masked["success"] is True
    assert len(writes) == 1
    assert "password_encrypted" not in writes[0][0]


@pytest.mark.parametrize(
    ("raw_error", "error_type", "expected_status"),
    [
        ("Name or service not known", None, "dns_error"),
        ("Temporary failure in name resolution", "dns", "dns_error"),
        ("Connection timed out after 15s", None, "timeout"),
        ("Tiempo de espera agotado", "timeout", "timeout"),
        ("Login failed for user 'sa'", None, "auth_error"),
        ("Error 18456: Credenciales inválidas para usuario", "auth", "auth_error"),
        ("Adaptive Server is unavailable", None, "unreachable"),
        ("Connection refused on port 1433", "network", "unreachable"),
        ("Cannot open database 'SOFT_ENT' requested by the login (4060)", None, "database_error"),
        ("Servidor en cooldown - 3.5 min restantes", "cooldown", "cooldown"),
    ],
)
def test_sql_diagnostic_classification_matrix(raw_error, error_type, expected_status):
    import server as srv

    status, message = srv._classify_sql_diagnostic(raw_error, error_type)
    assert status == expected_status
    assert message


@pytest.mark.asyncio
async def test_draft_test_redacts_literal_secret_and_supports_inactive_server(monkeypatch):
    import core.db as core_db
    import server as srv

    srv_uuid = str(uuid.uuid4())
    secret_pwd = "LiteralSecretValue!2026"
    health_calls = []

    monkeypatch.setattr(
        server_registry,
        "get_server_by_id",
        AsyncMock(
            return_value={
                "id": srv_uuid,
                "name": "Inactive SoftEnt",
                "tipo_conexion": "DATA_SOURCE",
                "es_editable_ui": True,
                "active": False,
            }
        ),
    )

    seen_include_inactive = {}

    async def fake_conn_info(server_id, db=None, user=None, include_inactive=False):
        seen_include_inactive["value"] = include_inactive
        if not include_inactive:
            return None
        return {
            "id": srv_uuid,
            "name": "Inactive SoftEnt",
            "host": "10.10.10.10",
            "port": 1433,
            "database": "SOFT_ENT",
            "username": "sa_ro",
            "password": secret_pwd,
        }

    monkeypatch.setattr(server_registry, "get_server_connection_info", fake_conn_info)
    monkeypatch.setattr(srv, "validate_server_access_unified", AsyncMock(return_value=SimpleNamespace(es_admin=True)))
    monkeypatch.setattr(
        core_db,
        "sql_health_check",
        lambda *a, **kw: {
            "healthy": False,
            "error": f"Driver rejected raw secret {secret_pwd} with unknown error",
            "error_type": "unknown",
            "latency_ms": 18.4,
            "recommendations": [f"Check credential {secret_pwd} and host"],
        },
    )
    monkeypatch.setitem(
        sys.modules,
        "modules.integrations_runtime.health",
        SimpleNamespace(persist_connection_health=lambda *a, **kw: health_calls.append((a, kw))),
    )

    resp = await srv.test_sql_server_draft_connection(
        srv.ServerTechnicalTestRequest(
            host="10.10.10.10",
            port=1433,
            database="SOFT_ENT",
            username="sa_ro",
            password=None,
            server_id=srv_uuid,
            system_type="SOFT_ENTERPRISE",
        ),
        current_user={"email": "sa@synthetic.invalid", "role": "SUPERADMIN"},
        _rbac={},
    )

    assert seen_include_inactive["value"] is True
    assert resp["success"] is False
    assert resp["status"] == "error"
    assert resp["homologation_required"] is False
    assert secret_pwd not in repr(resp)
    assert "[PROTEGIDO]" in resp["message"]
    assert "[PROTEGIDO]" in resp["recommendations"][0]
    # Prueba borrador ad-hoc NO contamina Servidores_ConexionEstado
    assert health_calls == []


@pytest.mark.asyncio
async def test_ping_server_rejects_empty_result_false_positive_and_persists_canonical_health(monkeypatch):
    import server as srv

    srv_uuid = str(uuid.uuid4())
    secret_pwd = "PingSecret!9988"
    persisted = []
    status_upserts = []

    monkeypatch.setattr(
        server_registry,
        "get_server_by_id",
        AsyncMock(return_value={"id": srv_uuid, "name": "SR Sucursal 1", "active": True}),
    )
    monkeypatch.setattr(
        server_registry,
        "get_server_connection_info",
        AsyncMock(
            return_value={
                "id": srv_uuid,
                "name": "SR Sucursal 1",
                "host": "10.20.30.50",
                "port": 1433,
                "database": "SR_DB",
                "username": "sr_ro",
                "password": secret_pwd,
                "config_origin": "EDARSAHUB_SQL",
            }
        ),
    )
    monkeypatch.setattr(srv, "validate_server_access_unified", AsyncMock(return_value=SimpleNamespace(es_admin=True)))
    monkeypatch.setattr(srv, "_sql_upsert_servidor_status", lambda sid, ok, ms: status_upserts.append((sid, ok, ms)))
    monkeypatch.setitem(
        sys.modules,
        "modules.integrations_runtime.health",
        SimpleNamespace(persist_connection_health=lambda cid, **kw: persisted.append((cid, kw))),
    )

    # Resultado vacío NO debe reportar "connected" (cero falsos positivos)
    monkeypatch.setattr(srv, "execute_sql_query", lambda *a, **kw: [])
    res_empty = await srv.ping_server(
        srv_uuid,
        current_user={"email": "sa@synthetic.invalid", "role": "SUPERADMIN"},
        _rbac={},
    )
    assert res_empty["status"] == "error"
    assert res_empty["error_code"] == "ERROR"
    assert res_empty["health_persisted"] is True
    assert res_empty["homologation_required"] is False
    assert status_upserts[-1] == (srv_uuid, False, None)
    assert persisted[-1][0] == srv_uuid
    assert persisted[-1][1]["success"] is False

    # Excepción con secreto incrustado -> redactado en respuesta y en Servidores_ConexionEstado
    def raise_with_secret(*_a, **_kw):
        raise RuntimeError(f"Unexpected driver error for {secret_pwd}")

    monkeypatch.setattr(srv, "execute_sql_query", raise_with_secret)
    res_secret = await srv.ping_server(
        srv_uuid,
        current_user={"email": "sa@synthetic.invalid", "role": "SUPERADMIN"},
        _rbac={},
    )
    assert secret_pwd not in repr(res_secret)
    assert secret_pwd not in repr(persisted[-1])
    assert "[PROTEGIDO]" in res_secret["message"]


@pytest.mark.asyncio
async def test_server_connection_info_default_excludes_inactive_and_enforces_canonical_scope(monkeypatch):
    srv_uuid = str(uuid.uuid4())
    seen_calls = []

    async def fake_get_by_id(server_id, db=None, mask_secrets=True, include_inactive=False, **kw):
        seen_calls.append(include_inactive)
        if not include_inactive:
            return None
        return {
            "id": srv_uuid,
            "name": "Scoped Inactive",
            "EmpresaID": 10,
            "host": "10.0.0.2",
            "port": 1433,
            "database": "DB10",
            "username": "u",
            "password": "p",
        }

    monkeypatch.setattr(server_registry, "get_server_by_id", fake_get_by_id)

    # Sincronizaciones existentes (default include_inactive=False) no reciben servidores inactivos
    assert await server_registry.get_server_connection_info(srv_uuid) is None
    assert seen_calls[-1] is False

    # Con include_inactive=True, usuario fuera de empresa 10 es denegado fail-closed
    denied = await server_registry.get_server_connection_info(
        srv_uuid,
        user={"email": "admin20@synthetic.invalid", "role": "Administrador", "empresas_ids": [20]},
        include_inactive=True,
    )
    assert denied is None

    # Usuario con empresa 10 autorizada sí accede
    allowed = await server_registry.get_server_connection_info(
        srv_uuid,
        user={"email": "admin10@synthetic.invalid", "role": "Administrador", "empresas_ids": [10]},
        include_inactive=True,
    )
    assert allowed is not None
    assert allowed["id"] == srv_uuid


@pytest.mark.asyncio
async def test_create_server_with_explicit_test_before_save_returns_specific_diagnostic(monkeypatch):
    import core.db as core_db
    import server as srv

    monkeypatch.setattr(
        core_db,
        "sql_health_check",
        lambda *a, **kw: {
            "healthy": False,
            "error": "Connection timed out",
            "error_type": "timeout",
            "latency_ms": 15000,
            "recommendations": [],
        },
    )

    req = srv.ServerCreate(
        name="SQL Explicit Test",
        host="10.99.88.79",
        port=1433,
        database="DB_TIMEOUT",
        username="edarsa_ro",
        password="TimeoutSecret#2026!",
        system_type="MPRO",
        test_before_save=True,
    )
    with pytest.raises(HTTPException) as exc_info:
        await srv.create_server(req, current_user={"email": "sa@synthetic.invalid", "role": "SUPERADMIN"}, _rbac={})

    assert exc_info.value.status_code == 400
    assert "[TIMEOUT]" in exc_info.value.detail
    assert "TimeoutSecret#2026!" not in exc_info.value.detail


@pytest.mark.asyncio
async def test_sql_superadmin_resolved_from_sql_not_role_label_for_create_and_visibility(monkeypatch):
    import core.auth.sql_user_identity as sql_id
    import core.connections.operational_scope as op_scope
    from core.rbac_sql.service import RBACSQLService
    import server as srv

    monkeypatch.setenv("SERVER_SECRET_KEY", Fernet.generate_key().decode())
    secret_manager.reset_fernet_cache()

    writes = []
    monkeypatch.setattr(server_registry, "_execute_sql_write", lambda q, p: writes.append((q, p)) or True)
    monkeypatch.setattr(
        srv,
        "resolve_user_access_context",
        AsyncMock(return_value=SimpleNamespace(tiene_acceso_global=False, empresas_ids=[], servers_ids=[], sucursales_por_server={}, fuente_acceso="SIN_ACCESO")),
    )

    # 1. Spoof con role="SuperAdministrador" pero SIN identidad SQL -> 403 al crear con empresa_id
    monkeypatch.setattr(sql_id, "resolve_sql_user_identity", lambda u: None)
    req_emp = srv.ServerCreate(
        name="SQL Empresa 10",
        host="10.99.88.80",
        port=1433,
        database="DB_EMP10",
        username="edarsa_ro",
        password="EmpSecret#2026!",
        system_type="MPRO",
        empresa_id=10,
    )
    with pytest.raises(HTTPException) as exc_spoof:
        await srv.create_server(req_emp, current_user={"email": "spoof@synthetic.invalid", "role": "SuperAdministrador"}, _rbac={})
    assert exc_spoof.value.status_code == 403
    assert writes == []

    # 2. Usuario resuelto en SQL con SUPERADMIN activo (sin importar etiqueta role) -> permitido
    monkeypatch.setattr(
        sql_id,
        "resolve_sql_user_identity",
        lambda u: {"usuario_id": 8, "activo": True} if (u or {}).get("email") == "rbalam@synthetic.invalid" else None,
    )
    monkeypatch.setattr(RBACSQLService, "_has_superadmin_role", staticmethod(lambda uid: uid == 8))
    res_ok = await srv.create_server(
        req_emp,
        current_user={"email": "rbalam@synthetic.invalid", "role": "Usuario"},
        _rbac={},
    )
    assert res_ok["homologation_status"] == "NOT_ASSESSED"
    assert res_ok["connectivity_tested"] is False
    assert len(writes) == 1
    assert writes[0][1][16] == 10  # EmpresaID
    assert writes[0][1][12] is False  # visible_en_operaciones default seguro

    # 3. Activar/desactivar visible_en_operaciones en edición sin probar conectividad SQL remota
    created_id = res_ok["id"]
    monkeypatch.setattr(
        server_registry,
        "_get_server_by_id_from_sql",
        lambda sid, include_inactive=False, raise_on_error=False: {
            "id": created_id,
            "tipo_conexion": "DATA_SOURCE",
            "es_editable_ui": True,
            "active": True,
            "EmpresaID": 10,
            "visible_en_operaciones": False,
        },
    )
    monkeypatch.setattr(op_scope, "require_operational_mapping", lambda sid, vis: None)
    upd_on = await server_registry.update_server(created_id, {"visible_en_operaciones": True})
    assert upd_on["success"] is True
    upd_off = await server_registry.update_server(created_id, {"visible_en_operaciones": False})
    assert upd_off["success"] is True

    # 4. Pydantic Server conserva EmpresaID y empresa_id en GET /servers
    model = srv.Server(
        id=created_id,
        name="SQL Empresa 10",
        host="10.99.88.80",
        port=1433,
        database="DB_EMP10",
        username="edarsa_ro",
        system_type="MPRO",
        EmpresaID=10,
        empresa_id="10",
        visible_en_operaciones=False,
    )
    dumped = model.model_dump()
    assert dumped["EmpresaID"] == 10
    assert dumped["empresa_id"] == "10"
    assert dumped["visible_en_operaciones"] is False
