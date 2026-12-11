"""Hermetic contract for permission-filtered Agent Harness discovery."""

import asyncio

import pytest
from fastapi import HTTPException

from modules.agent_harness.transversal_capability_registry import list_domain_capabilities
from modules.ia_assistant import harness_catalog, routes


def _context(permissions=(), **overrides):
    result = {
        "authorized": True,
        "source": "RBAC_SQL",
        "source_policy": "EDARSAHUB_ONLY",
        "usuario_id": "7",
        "permission_codes": list(permissions),
    }
    result.update(overrides)
    return result


def _call(monkeypatch, context, user=None):
    monkeypatch.setattr(
        harness_catalog.access, "build_ai_access_context", lambda _user: context
    )
    return asyncio.run(routes.listar_capacidades(
        user if user is not None else {"email": "user@example.com"}
    ))


@pytest.mark.parametrize("permission", [
    "COMERCIAL_VER",
    "COMPRAS_INVENTARIOS_VER",
    "RECURSOS_HUMANOS_VER",
    "TES_CUADRES_Z_VER",
])
def test_returns_only_registry_entries_visible_by_sql_permission(monkeypatch, permission):
    result = _call(monkeypatch, _context([permission]))
    expected = [
        spec.code for spec in list_domain_capabilities()
        if permission in spec.accepted_permissions
        and not spec.side_effect and not spec.approval_required
    ]
    assert expected
    assert result["success"] is True
    assert result["source"] == "AGENT_HARNESS"
    assert result["visibility_only"] is True
    assert result["execution_ready"] is False
    assert [item["code"] for item in result["capabilities"]] == expected
    for item in result["capabilities"]:
        assert item["status"] == "REGISTERED_NOT_ACTIVATED"
        assert item["execution_ready"] is False
        registered = next(spec for spec in list_domain_capabilities() if spec.code == item["code"])
        assert item["display_name"] == registered.display_name_es
        assert item["display_name"].strip() and item["display_name"] != item["code"]
        assert set(item) == {
            "code", "display_name", "domain", "procedure", "risk",
            "data_classification", "status", "execution_ready",
        }


def test_permission_not_inferred_from_role_or_request_body(monkeypatch):
    result = _call(monkeypatch, _context(), {
        "email": "user@example.com",
        "role": "SUPERADMIN",
        "permission_codes": ["COMERCIAL_VER", "RH_VER"],
    })
    assert result["capabilities"] == []


@pytest.mark.parametrize("overrides", [
    {"authorized": False},
    {"authorized": "true"},
    {"source": "OTHER"},
    {"source_policy": "OTHER"},
    {"usuario_id": ""},
    {"permission_codes": None},
    {"permission_codes": "COMERCIAL_VER"},
    {"permission_codes": [1]},
])
def test_incomplete_or_untrusted_context_fails_closed(monkeypatch, overrides):
    with pytest.raises(HTTPException) as exc:
        _call(monkeypatch, _context(["COMERCIAL_VER"], **overrides))
    assert exc.value.status_code == 403


def test_identity_required_before_catalog_discovery(monkeypatch):
    monkeypatch.setattr(
        harness_catalog.access, "build_ai_access_context",
        lambda *_args: pytest.fail("identity must be checked before discovery"),
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(routes.listar_capacidades({}))
    assert exc.value.status_code == 403


def test_future_mutation_and_approval_capabilities_are_not_exposed(monkeypatch):
    from dataclasses import replace

    base = next(spec for spec in list_domain_capabilities() if spec.required_permission == "COMERCIAL_VER")
    monkeypatch.setattr(harness_catalog, "list_domain_capabilities", lambda: (
        base,
        replace(base, code="TEST_APPROVAL", approval_required=True),
        replace(base, code="TEST_MUTATION", side_effect=True, approval_required=True),
    ))
    result = _call(monkeypatch, _context(["COMERCIAL_VER"]))
    assert [item["code"] for item in result["capabilities"]] == [base.code]
