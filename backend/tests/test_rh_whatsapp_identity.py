from __future__ import annotations

import pytest

from modules.rh import repository as rh_repository
from modules.rh.whatsapp_identity import (
    WhatsAppIdentityResolutionError,
    resolve_rh_whatsapp_identity,
)


SERVER = {"host": "sql.example", "port": 1433, "database": "EDARSAHUB",
          "username": "readonly-user", "password": "not-used-by-test"}
SCOPES = {"allowed_empresa_ids": [2], "allowed_sucursal_ids": [8]}
PHONE = "+5219991234567"


def _row(**overrides):
    result = {
        "colaborador_id": 17,
        "usuario_id": 41,
        "persona_id": 9001,
        "empresa_id": 2,
        "sucursal_id": 8,
    }
    result.update(overrides)
    return result


def test_resolves_one_active_scoped_person_without_authorizing_attendance(monkeypatch):
    captured = {}

    def fake_query(server, query, params):
        captured.update(server=server, query=query, params=params)
        return [_row()]

    monkeypatch.setattr(rh_repository, "execute_hub_query_params", fake_query)
    result = resolve_rh_whatsapp_identity(
        server=SERVER, sender_phone="whatsapp:+5219991234567", **SCOPES
    )

    assert result["colaborador_id"] == 17
    assert result["usuario_id"] == 41
    assert result["persona_id"] == 9001
    assert result["empresa_id"] == 2
    assert result["sucursal_id"] == 8
    assert result["identity_status"] == "PENDING_PHONE_VERIFICATION"
    assert result["attendance_authorized"] is False
    assert result["write_performed"] is False
    assert captured["params"] == (PHONE, PHONE, 8, 2)
    assert "RH_Colaboradores_Expediente" in captured["query"]
    assert "Gobierno_PersonaVinculo" in captured["query"]
    assert "Gobierno_Persona" in captured["query"]
    assert "Usuario_Catalogo" in captured["query"]
    assert "Sistema_Sucursales" in captured["query"]
    assert "TelefonoMovil" in captured["query"]
    assert "Celular" in captured["query"]
    assert "INSERT " not in captured["query"].upper()
    assert "UPDATE " not in captured["query"].upper()
    assert "DELETE " not in captured["query"].upper()


def test_rejects_missing_or_ambiguous_identity(monkeypatch):
    monkeypatch.setattr(rh_repository, "execute_hub_query_params", lambda *a: [])
    with pytest.raises(WhatsAppIdentityResolutionError, match="NOT_FOUND"):
        resolve_rh_whatsapp_identity(server=SERVER, sender_phone=PHONE, **SCOPES)

    monkeypatch.setattr(
        rh_repository, "execute_hub_query_params",
        lambda *a: [_row(), _row(persona_id=9002)],
    )
    with pytest.raises(WhatsAppIdentityResolutionError, match="NOT_UNIQUE"):
        resolve_rh_whatsapp_identity(server=SERVER, sender_phone=PHONE, **SCOPES)


@pytest.mark.parametrize("phone", ["9991234567", "5219991234567", "not-a-phone", "", None])
def test_rejects_non_e164_phone_without_query(monkeypatch, phone):
    calls = []
    monkeypatch.setattr(
        rh_repository, "execute_hub_query_params",
        lambda *a: calls.append(a) or [_row()],
    )
    with pytest.raises(WhatsAppIdentityResolutionError):
        resolve_rh_whatsapp_identity(server=SERVER, sender_phone=phone, **SCOPES)
    assert calls == []


@pytest.mark.parametrize(
    "field,value,error",
    [
        ("empresa_id", 3, "OUT_OF_COMPANY_SCOPE"),
        ("sucursal_id", 9, "OUT_OF_BRANCH_SCOPE"),
        ("persona_id", None, "INCOMPLETE"),
        ("usuario_id", 0, "INCOMPLETE"),
    ],
)
def test_rejects_out_of_scope_or_incomplete_row(monkeypatch, field, value, error):
    monkeypatch.setattr(
        rh_repository, "execute_hub_query_params",
        lambda *a: [_row(**{field: value})],
    )
    with pytest.raises(WhatsAppIdentityResolutionError, match=error):
        resolve_rh_whatsapp_identity(server=SERVER, sender_phone=PHONE, **SCOPES)


@pytest.mark.parametrize(
    "kwargs,error",
    [
        ({"allowed_empresa_ids": []}, "EMPRESA_SCOPE_EMPTY"),
        ({"allowed_sucursal_ids": []}, "SUCURSAL_SCOPE_EMPTY"),
        ({"allowed_empresa_ids": [0]}, "EMPRESA_SCOPE_INVALID"),
        ({"allowed_sucursal_ids": [True]}, "SUCURSAL_SCOPE_INVALID"),
    ],
)
def test_empty_or_invalid_rbac_scope_fails_closed(monkeypatch, kwargs, error):
    calls = []
    monkeypatch.setattr(
        rh_repository, "execute_hub_query_params",
        lambda *a: calls.append(a) or [_row()],
    )
    values = {**SCOPES, **kwargs}
    with pytest.raises(WhatsAppIdentityResolutionError, match=error):
        resolve_rh_whatsapp_identity(server=SERVER, sender_phone=PHONE, **values)
    assert calls == []


def test_query_is_parameterized_and_scopes_multiple_ids(monkeypatch):
    captured = {}
    monkeypatch.setattr(
        rh_repository, "execute_hub_query_params",
        lambda server, query, params: captured.update(query=query, params=params) or [_row()],
    )
    result = resolve_rh_whatsapp_identity(
        server=SERVER, sender_phone=PHONE,
        allowed_empresa_ids=[3, 2], allowed_sucursal_ids=[9, 8],
    )
    assert result["attendance_authorized"] is False
    assert captured["params"] == (PHONE, PHONE, 8, 9, 2, 3)
    assert "c.SucursalID IN (%s, %s)" in captured["query"]
    assert "s.EmpresaID IN (%s, %s)" in captured["query"]


def test_invalid_server_and_invalid_query_result_fail_closed(monkeypatch):
    with pytest.raises(WhatsAppIdentityResolutionError, match="SERVER_CONFIG"):
        resolve_rh_whatsapp_identity(server={}, sender_phone=PHONE, **SCOPES)
    monkeypatch.setattr(rh_repository, "execute_hub_query_params", lambda *a: None)
    with pytest.raises(WhatsAppIdentityResolutionError, match="QUERY_INVALID"):
        resolve_rh_whatsapp_identity(server=SERVER, sender_phone=PHONE, **SCOPES)
