"""
EDARSAHUB BOS — SEC_RBAC M4 / CONEXIONES_COMUNICACIONES Core Scope Hardening
============================================================================
Pruebas herméticas para el endurecimiento RBAC y alcance en backend/server.py
y backend/core/server_registry.py (ping, delete, draft test, empresa/sucursal,
homologación de identificadores históricos y protección CORE).
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from typing import Any, List

from core import server_registry

ROOT = Path(__file__).resolve().parents[2]
SERVER_PY = ROOT / "backend" / "server.py"

SRV_EMP10_UUID = "11111111-1111-4111-8111-111111111110"
SRV_EMP10_LEGACY = "legacy-mongo-emp10-001"
SRV_EMP20_UUID = "22222222-2222-4222-8222-222222222220"
SRV_EMP20_LEGACY = "legacy-mongo-emp20-002"
CORE_UUID = "99999999-9999-4999-8999-999999999999"


def test_server_py_hardening_contracts_ping_delete_draft_and_legacy_id():
    source = SERVER_PY.read_text(encoding="utf-8")
    tree = ast.parse(source)

    def _seg(name: str) -> str:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
                seg = ast.get_source_segment(source, node)
                assert seg is not None
                return seg
        raise AssertionError(name)

    ping = _seg("ping_server")
    assert 'require_explicit_permission("SERVIDORES_EJECUTAR")' in ping
    assert "Depends(get_current_user)" in ping
    assert "await validate_server_access_unified(current_user, canonical_server_id)" in ping
    assert ping.index("validate_server_access_unified(") < ping.index("get_server_connection_info(")

    delete = _seg("delete_server")
    assert 'require_explicit_permission("SERVIDORES_ELIMINAR")' in delete
    assert "include_inactive=True" in delete
    assert "await validate_server_access_unified(current_user, canonical_server_id)" in delete
    assert "server_id=canonical_server_id" in delete

    val_unified = _seg("validate_server_access_unified")
    assert "_resolve_registry_server" in val_unified
    assert "include_inactive=True" in val_unified
    assert "canonical_id" in val_unified

    assert "has_empresa_access(" in _seg("create_server")
    assert "has_empresa_access(" in _seg("update_server")

    # Si el endpoint draft existe en el árbol, debe validar scope y bloquear CORE antes de secretos
    if "def test_sql_server_draft_connection(" in source:
        draft = _seg("test_sql_server_draft_connection")
        assert 'require_explicit_permission("SERVIDORES_EJECUTAR")' in draft
        assert "await validate_server_access_unified(current_user, canonical_srv_id)" in draft
        assert draft.index("validate_server_access_unified(") < draft.index("get_server_connection_info(")
        assert 'existing_meta.get("tipo_conexion") == "CORE"' in draft


def test_branch_and_empresa_scope_filtering_in_server_registry(monkeypatch):
    import core.auth.sql_user_identity as sql_id
    from core.rbac_sql.service import RBACSQLService

    srv_a = {"id": SRV_EMP10_UUID, "mongodb_id": SRV_EMP10_LEGACY, "EmpresaID": 10, "sucursales": ["0021"]}
    srv_b = {"id": SRV_EMP20_UUID, "mongodb_id": SRV_EMP20_LEGACY, "EmpresaID": 20, "sucursales": ["0023"]}
    srv_a_other_branch = {"id": "44444444-4444-4444-8444-444444444444", "EmpresaID": 10, "sucursales": ["0099"]}

    # 1. Etiquetas de rol en texto SIN identidad SQL verificada NUNCA autorizan (fail-closed)
    monkeypatch.setattr(sql_id, "resolve_sql_user_identity", lambda u: None)
    for spoof_role in ("SUPERADMIN", "SuperAdministrador", "Administrador", "ADMIN"):
        spoofed = server_registry.filter_servers_by_user_permissions(
            [srv_a, srv_b, srv_a_other_branch],
            {"email": "spoof@synthetic.invalid", "role": spoof_role},
        )
        assert spoofed == [], f"Etiqueta de rol {spoof_role} no debe autorizar sin identidad SQL"

    # 2. SUPERADMIN verificado en SQL RBAC canónico (resolve_sql_user_identity + RBACSQLService)
    monkeypatch.setattr(
        sql_id,
        "resolve_sql_user_identity",
        lambda u: {"usuario_id": 8, "activo": True} if (u or {}).get("email") == "sa@synthetic.invalid" else None,
    )
    monkeypatch.setattr(RBACSQLService, "_has_superadmin_role", staticmethod(lambda uid: uid == 8))
    sa_list = server_registry.filter_servers_by_user_permissions(
        [srv_a, srv_b, srv_a_other_branch],
        {"email": "sa@synthetic.invalid", "role": "Usuario"},  # etiqueta irrelevante; manda SQL
    )
    assert len(sa_list) == 3

    # 3. Alcance explícito por empresa y sucursal (homologación de mongodb_id histórico)
    admin_scoped = server_registry.filter_servers_by_user_permissions(
        [srv_a, srv_b],
        {"email": "admin10@synthetic.invalid", "role": "Administrador", "empresas_ids": [10]},
    )
    assert [s["id"] for s in admin_scoped] == [SRV_EMP10_UUID]

    op_branch = server_registry.filter_servers_by_user_permissions(
        [srv_a, srv_b, srv_a_other_branch],
        {
            "email": "op@synthetic.invalid",
            "role": "Operador",
            "sucursales_por_server": {
                SRV_EMP10_LEGACY.upper(): ["0021"],
                srv_a_other_branch["id"]: ["0021"],
            },
        },
    )
    assert [s["id"] for s in op_branch] == [SRV_EMP10_UUID]

    no_scope = server_registry.filter_servers_by_user_permissions(
        [srv_a, srv_b],
        {"email": "empty@synthetic.invalid", "role": "Operador", "allowed_servers": []},
    )
    assert no_scope == []


def test_sql_row_to_server_dict_preserves_canonical_empresa_id_and_safe_visibility():
    row = {
        "id": SRV_EMP10_UUID,
        "nombre": "SQL Empresa 10",
        "system_type": "MPRO",
        "tipo_conexion": "DATA_SOURCE",
        "host": "10.10.10.10",
        "port": 1433,
        "database_name": "MPRO10",
        "username": "ro_user",
        "activo": 1,
        "visible_en_operaciones": 0,
        "visible_en_listado": 1,
        "EmpresaID": 10,
        "empresa_id": None,
    }
    parsed = server_registry._sql_row_to_server_dict(row)
    assert parsed["EmpresaID"] == 10
    assert parsed["empresa_id"] == "10"
    assert parsed["visible_en_operaciones"] is False
    assert parsed["visible_en_listado"] is True


def test_server_registry_delete_idempotent_legacy_id_and_core_protection(monkeypatch):
    writes: List[Any] = []
    monkeypatch.setattr(server_registry, "_execute_sql_write", lambda q, p: writes.append((q, p)) or True)

    monkeypatch.setattr(
        server_registry,
        "_get_server_by_id_from_sql",
        lambda sid, include_inactive=False: {
            "id": SRV_EMP10_UUID,
            "mongodb_id": SRV_EMP10_LEGACY,
            "tipo_conexion": "DATA_SOURCE",
            "active": False,
        }
        if include_inactive
        else None,
    )
    res_inactive = asyncio.run(server_registry.delete_server(SRV_EMP10_LEGACY, soft_delete=True))
    assert res_inactive["success"] is True
    assert res_inactive["id"] == SRV_EMP10_UUID
    assert res_inactive.get("already_inactive") is True
    assert writes == []

    monkeypatch.setattr(
        server_registry,
        "_get_server_by_id_from_sql",
        lambda sid, include_inactive=False: {
            "id": CORE_UUID,
            "tipo_conexion": "CORE",
            "es_eliminable_ui": False,
            "active": True,
        },
    )
    res_core = asyncio.run(server_registry.delete_server(CORE_UUID, soft_delete=True))
    assert res_core["success"] is False
    assert res_core["sync_status"] == "PROTECTED"
    assert writes == []


def test_server_endpoints_superadmin_sql_canonical_and_spoof_fail_closed(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import pytest
    from fastapi import HTTPException
    import core.auth.sql_user_identity as sql_id
    from core.rbac_sql.service import RBACSQLService
    import server as srv

    # Verificar contrato AST en los 7 guards restantes de backend/server.py
    source = SERVER_PY.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for fn_name in (
        "get_sucursales",
        "get_almacenes",
        "get_almacenes_softrestaurant",
        "get_inventarios_list",
        "get_insumos_pendientes",
        "export_comparativo_inventarios",
        "validate_server_access_by_empresa",
    ):
        seg = None
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == fn_name:
                seg = ast.get_source_segment(source, node)
                break
        assert seg is not None, fn_name
        assert "_is_verified_sql_superadmin(" in seg, f"{fn_name} debe verificar SUPERADMIN SQL canónico"
        assert "has_server_access(context, server_id)" in seg

    # Runtime hermético de get_sucursales:
    monkeypatch.setattr(
        server_registry,
        "get_server_connection_info",
        AsyncMock(return_value={"id": SRV_EMP10_UUID, "name": "SQL Emp10", "config_origin": "EDARSAHUB_SQL"}),
    )
    monkeypatch.setattr(
        srv,
        "_derive_sucursales_from_sync",
        lambda sid: [{"id": "0021", "codigo": "0021", "nombre": "Sucursal 21"}],
    )
    monkeypatch.setattr(
        srv,
        "resolve_user_access_context",
        AsyncMock(
            return_value=SimpleNamespace(
                tiene_acceso_global=False,
                fuente_acceso="SIN_ACCESO",
                servers_ids=[],
                empresas_ids=[],
                sucursales_por_server={},
            )
        ),
    )

    # 1. Etiqueta falsa role="SuperAdministrador" SIN identidad SQL -> 403 fail-closed
    monkeypatch.setattr(sql_id, "resolve_sql_user_identity", lambda u: None)
    with pytest.raises(HTTPException) as exc_spoof:
        asyncio.run(
            srv.get_sucursales(
                SRV_EMP10_UUID,
                include_hidden=True,
                current_user={"email": "spoof@synthetic.invalid", "role": "SuperAdministrador"},
            )
        )
    assert exc_spoof.value.status_code == 403
    assert exc_spoof.value.detail == "No tiene acceso a este servidor"

    # 2. SUPERADMIN resuelto en SQL RBAC canónico -> 200 con sucursales (sin depender de etiqueta role)
    monkeypatch.setattr(
        sql_id,
        "resolve_sql_user_identity",
        lambda u: {"usuario_id": 8, "activo": True} if (u or {}).get("email") == "rbalam@synthetic.invalid" else None,
    )
    monkeypatch.setattr(RBACSQLService, "_has_superadmin_role", staticmethod(lambda uid: uid == 8))
    sucursales = asyncio.run(
        srv.get_sucursales(
            SRV_EMP10_UUID,
            include_hidden=True,
            current_user={"email": "rbalam@synthetic.invalid", "role": "Usuario"},
        )
    )
    assert isinstance(sucursales, list) and len(sucursales) == 1
    assert sucursales[0]["codigo"] == "0021"
