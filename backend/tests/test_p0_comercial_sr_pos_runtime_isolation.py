"""Regresión P0: Aislamiento de PosRuntimeResolver y catálogo Comercial V2.

Previene la regresión del 2026-12-22 05:06:41 UTC donde el alta de una unidad
API_LOCAL / ENTERPRISE (DOGHAUS_MERIDA) sin credenciales SQL directas provocaba
PosRuntimeMappingError global en list_pos_runtime_contexts(), bloqueando el
sincronizador SoftRestaurant (130MID, CIENFUEGOS, ESTELAR) y pagos_iscam MPRO.
"""

from __future__ import annotations

import pytest

from core.connections import pos_runtime_resolver as resolver
from core.connections.pos_runtime_resolver import (
    PosRuntimeMappingError,
    list_pos_runtime_contexts,
    resolve_pos_runtime_context,
)
from modules.comercial_v2 import repository_comercial_edarsahub as repo_sync
from modules.comercial_v2 import repository_readonly as repo_ro
from modules.comercial_v2 import sync_comercial_edarsahub as sync_mod


class _FakeCursor:
    def __init__(self, rows: list[dict]):
        self._rows = rows
        self.last_sql = ""

    def execute(self, sql: str, *args, **kwargs):
        self.last_sql = sql

    def fetchall(self):
        return list(self._rows)


class _FakeConnection:
    def __init__(self, rows: list[dict]):
        self.cursor_obj = _FakeCursor(rows)
        self.closed = False

    def cursor(self, as_dict: bool = False):
        return self.cursor_obj

    def close(self):
        self.closed = True


def _sample_catalog_rows() -> list[dict]:
    return [
        {
            "unidad_negocio_pk": "19e076fb-c6de-4ea5-84ab-1caa9e86082c",
            "unidad_codigo": "130MID",
            "unidad_nombre": "130° MERIDA",
            "server_id": "a5547321-1139-4d2b-9d53-182ca737b6b6",
            "sucursal_origen_id": None,
            "sucursal_legacy_id": 0,
            "empresa_id": "5",
            "host": "130mid.example.internal",
            "port": 1433,
            "database_name": "softrestaurant10",
            "username": "sr_reader",
            "password_encrypted": "enc-mid",
            "system_type": "SOFTRESTAURANT_PRO",
            "tipo_conexion": "DATA_SOURCE",
        },
        {
            "unidad_negocio_pk": "b06ee652-0370-4267-b0a8-da6fc39b590a",
            "unidad_codigo": "CIENFUEGOS",
            "unidad_nombre": "CIENFUEGOS",
            "server_id": "6d053c22-523e-48c0-b72b-96081e2d781b",
            "sucursal_origen_id": None,
            "sucursal_legacy_id": 0,
            "empresa_id": "3",
            "host": "cienfuegos.example.internal\\SOFTRESTAURANT",
            "port": 6669,
            "database_name": "softrestaurant12",
            "username": "sr_reader",
            "password_encrypted": "enc-cf",
            "system_type": "SOFTRESTAURANT_PRO",
            "tipo_conexion": "DATA_SOURCE",
        },
        {
            "unidad_negocio_pk": "dfb86008-1b81-472a-9e50-8a0821dec4b2",
            "unidad_codigo": "ESTELAR",
            "unidad_nombre": "LA ESTELAR",
            "server_id": "a5ff0e25-f029-43db-b634-d4ac814c904f",
            "sucursal_origen_id": None,
            "sucursal_legacy_id": 0,
            "empresa_id": "4",
            "host": "estelar.example.internal,6969",
            "port": 6969,
            "database_name": "softrestaurant12",
            "username": "sr_reader",
            "password_encrypted": "enc-est",
            "system_type": "SOFTRESTAURANT_PRO",
            "tipo_conexion": "DATA_SOURCE",
        },
        {
            "unidad_negocio_pk": "9bc05ced-6b2b-4a0a-aa90-ce649b78e12c",
            "unidad_codigo": "130QRO",
            "unidad_nombre": "130° QUERETARO",
            "server_id": "1b230a06-ffaf-4c70-bd27-b1be3579dea6",
            "sucursal_origen_id": "0021",
            "sucursal_legacy_id": 21,
            "empresa_id": "2",
            "host": "mpro.example.internal",
            "port": 1433,
            "database_name": "CENTRAL2020",
            "username": "mpro_reader",
            "password_encrypted": "enc-mpro",
            "system_type": "MPRO",
            "tipo_conexion": "DATA_SOURCE",
        },
        {
            "unidad_negocio_pk": "6cf84f45-3b33-4cca-aa92-ccb444c09b9b",
            "unidad_codigo": "DOGHAUS_MERIDA",
            "unidad_nombre": "DOGHAUS MERIDA",
            "server_id": "c834810b-9425-48d1-8304-4dce8da96f98",
            "sucursal_origen_id": None,
            "sucursal_legacy_id": 0,
            "empresa_id": None,
            "host": None,
            "port": None,
            "database_name": None,
            "username": None,
            "password_encrypted": None,
            "system_type": "ENTERPRISE",
            "tipo_conexion": "API_LOCAL",
        },
    ]


def _patch_resolver(monkeypatch, rows: list[dict]) -> _FakeConnection:
    conn = _FakeConnection(rows)
    monkeypatch.setattr(
        resolver,
        "get_edarsahub_pymssql_connection",
        lambda **kwargs: conn,
    )
    monkeypatch.setattr(
        resolver,
        "decrypt_secret",
        lambda val: f"plain-{val}" if val else "",
    )
    return conn


def test_list_pos_runtime_contexts_isolates_doghaus_api_local_and_enterprise(monkeypatch):
    conn = _patch_resolver(monkeypatch, _sample_catalog_rows())

    contexts = list_pos_runtime_contexts(system_types=("SOFTRESTAURANT", "MPRO"))
    codes = [c.unidad_codigo for c in contexts]

    assert codes == ["130MID", "CIENFUEGOS", "ESTELAR", "130QRO"]
    assert "API_LOCAL" in conn.cursor_obj.last_sql
    assert conn.closed is True


def test_list_pos_runtime_contexts_unfiltered_skips_api_local_and_unknown_system(monkeypatch):
    rows = _sample_catalog_rows() + [
        {
            "unidad_negocio_pk": "00000000-0000-0000-0000-000000000099",
            "unidad_codigo": "OTRO_ENT",
            "unidad_nombre": "OTRO ENTERPRISE",
            "server_id": "00000000-0000-0000-0000-000000000199",
            "sucursal_origen_id": None,
            "sucursal_legacy_id": 0,
            "empresa_id": None,
            "host": "ent.example.internal",
            "port": 1433,
            "database_name": "ent_db",
            "username": "ent_u",
            "password_encrypted": "enc-ent",
            "system_type": "ENTERPRISE",
            "tipo_conexion": "DATA_SOURCE",
        }
    ]
    _patch_resolver(monkeypatch, rows)

    contexts = list_pos_runtime_contexts()
    assert [c.unidad_codigo for c in contexts] == ["130MID", "CIENFUEGOS", "ESTELAR", "130QRO"]


def test_resolve_pos_runtime_context_succeeds_for_sr_and_fails_closed_for_doghaus(monkeypatch):
    _patch_resolver(monkeypatch, _sample_catalog_rows())

    ctx_mid = resolve_pos_runtime_context("130MID", expected_system_types=("SOFTRESTAURANT",))
    assert ctx_mid.unidad_codigo == "130MID"
    assert ctx_mid.database == "softrestaurant10"

    with pytest.raises(PosRuntimeMappingError):
        resolve_pos_runtime_context("DOGHAUS_MERIDA")


def test_corrupted_single_sql_unit_fails_closed_without_breaking_siblings(monkeypatch):
    rows = _sample_catalog_rows()
    rows[1]["password_encrypted"] = None  # Corromper solo CIENFUEGOS
    _patch_resolver(monkeypatch, rows)

    contexts = list_pos_runtime_contexts(system_types=("SOFTRESTAURANT",))
    assert [c.unidad_codigo for c in contexts] == ["130MID", "ESTELAR"]

    with pytest.raises(PosRuntimeMappingError):
        resolve_pos_runtime_context("CIENFUEGOS", expected_system_types=("SOFTRESTAURANT",))


def test_edarsahub_as_pos_origin_remains_fail_closed(monkeypatch):
    rows = _sample_catalog_rows()
    rows[0]["database_name"] = "EDARSAHUB"
    _patch_resolver(monkeypatch, rows)

    contexts = list_pos_runtime_contexts(system_types=("SOFTRESTAURANT",))
    assert [c.unidad_codigo for c in contexts] == ["CIENFUEGOS", "ESTELAR"]

    with pytest.raises(PosRuntimeMappingError):
        resolve_pos_runtime_context("130MID", expected_system_types=("SOFTRESTAURANT",))


def test_get_server_connection_config_resolves_all_three_sr_units_with_doghaus_present(monkeypatch):
    _patch_resolver(monkeypatch, _sample_catalog_rows())

    for server_id, expected_code in (
        ("a5547321-1139-4d2b-9d53-182ca737b6b6", "130MID"),
        ("6d053c22-523e-48c0-b72b-96081e2d781b", "CIENFUEGOS"),
        ("a5ff0e25-f029-43db-b634-d4ac814c904f", "ESTELAR"),
    ):
        cfg = sync_mod.get_server_connection_config(server_id)
        assert cfg is not None
        assert cfg["unidad_codigo"] == expected_code

    assert sync_mod.get_server_connection_config("c834810b-9425-48d1-8304-4dce8da96f98") is None


def test_get_unidades_negocio_config_skips_enterprise_and_preserves_sr_mpro(monkeypatch):
    from core import server_registry

    monkeypatch.setattr(
        server_registry,
        "list_unidades_negocio",
        lambda active_only=True: [
            {
                "id": "19e076fb-c6de-4ea5-84ab-1caa9e86082c",
                "codigo": "130MID",
                "nombre": "130° MERIDA",
                "server_id": "a5547321-1139-4d2b-9d53-182ca737b6b6",
                "sucursal_origen_id": None,
                "system_type": "SoftRestaurant",
            },
            {
                "id": "9bc05ced-6b2b-4a0a-aa90-ce649b78e12c",
                "codigo": "130QRO",
                "nombre": "130° QUERETARO",
                "server_id": "1b230a06-ffaf-4c70-bd27-b1be3579dea6",
                "sucursal_origen_id": "0021",
                "system_type": "MPRO",
            },
            {
                "id": "6cf84f45-3b33-4cca-aa92-ccb444c09b9b",
                "codigo": "DOGHAUS_MERIDA",
                "nombre": "DOGHAUS MERIDA",
                "server_id": "c834810b-9425-48d1-8304-4dce8da96f98",
                "sucursal_origen_id": None,
                "system_type": "ENTERPRISE",
            },
        ],
    )

    configs = repo_sync.get_unidades_negocio_config()
    assert [c.unidad_negocio_nombre for c in configs] == ["130° MERIDA", "130° QUERETARO"]


def test_get_unidades_disponibles_unfiltered_builds_valid_where_clause(monkeypatch):
    captured = {}

    def fake_exec(sql: str):
        captured["sql"] = sql
        return [{"unidad_negocio_pk": "19e076fb-c6de-4ea5-84ab-1caa9e86082c"}]

    monkeypatch.setattr(repo_ro, "_execute_readonly_query", fake_exec)

    res = repo_ro.get_unidades_disponibles(None)
    assert len(res) == 1
    assert "WHERE 1=1" in captured["sql"]
    assert "WHERE  " not in captured["sql"]
