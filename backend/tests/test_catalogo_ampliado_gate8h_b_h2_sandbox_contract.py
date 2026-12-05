"""Offline H2A checks. No SQL, HTTP or message dispatch."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PATH = ROOT / "backend/modules/catalogo_ampliado/h2_sandbox_contract.py"
CANARY = ROOT / "backend/modules/catalogo_ampliado/canary_delivery.py"


@pytest.fixture()
def contract():
    spec = importlib.util.spec_from_file_location("catalogo_h2a_contract_test", PATH)
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    yield mod
    sys.modules.pop(spec.name, None)


def _data(**overrides):
    payload = dict(
        environment="PREVIEW", tenant_id="empresa-test", event="DOCUMENTO_VENCIMIENTO",
        channel="email", recipient="person@example.invalid",
        allowed_recipients=("person@example.invalid",), sandbox_key="test-only",
        operator_opt_in=True, event_registered=True,
    )
    payload.update(overrides)
    return payload


def test_preview_is_deterministic_and_never_enables_sending(contract):
    a = contract.build_sandbox_preview(**_data())
    b = contract.build_sandbox_preview(**_data())
    assert a == b
    assert len(a.idempotency_sha256) == 64
    assert a.send_enabled is False and a.queue_write_enabled is False
    assert contract.build_sandbox_preview(**_data(tenant_id="other")).idempotency_sha256 != a.idempotency_sha256
    assert contract.build_sandbox_preview(**_data(sandbox_key="different")).idempotency_sha256 != a.idempotency_sha256


@pytest.mark.parametrize("invalid,reason", [
    ({"environment": "PRODUCTION"}, "SANDBOX_ENVIRONMENT_FORBIDDEN"),
    ({"environment": "UNKNOWN"}, "SANDBOX_ENVIRONMENT_FORBIDDEN"),
    ({"operator_opt_in": False}, "SANDBOX_EXPLICIT_OPT_IN_REQUIRED"),
    ({"event_registered": False}, "SANDBOX_CANONICAL_EVENT_NOT_REGISTERED"),
    ({"event": "OTHER"}, "SANDBOX_CANONICAL_EVENT_NOT_REGISTERED"),
    ({"allowed_recipients": ()}, "SANDBOX_ALLOWLIST_REQUIRED"),
    ({"allowed_recipients": ("different@example.invalid",)}, "SANDBOX_RECIPIENT_NOT_AUTHORIZED"),
    ({"channel": "sms"}, "SANDBOX_CHANNEL_UNSUPPORTED"),
    ({"recipient": "not-an-email"}, "SANDBOX_RECIPIENT_INVALID"),
    ({"tenant_id": ""}, "SANDBOX_CONTEXT_REQUIRED"),
])
def test_fails_closed(contract, invalid, reason):
    with pytest.raises(contract.CanarySandboxDenied, match=reason):
        contract.build_sandbox_preview(**_data(**invalid))


def test_whatsapp_is_only_offline(contract):
    result = contract.build_sandbox_preview(**_data(
        channel="whatsapp", recipient="+12025550123",
        allowed_recipients=("+12025550123",)))
    assert result.channel == "whatsapp"
    assert result.send_enabled is False and result.queue_write_enabled is False


def test_h1_remains_quarantined_and_h2a_has_no_io():
    h1 = CANARY.read_text(encoding="utf-8")
    h2 = PATH.read_text(encoding="utf-8")
    assert "CATALOGO_CANARY_H2_REQUIRED" in h1
    assert "raise RuntimeError(QUARANTINE_ERROR_CODE)" in h1
    for banned in ("NotificationDispatcher", "NotificationRepository", "sql_connection", "requests.", "httpx.",
                   "smtplib", "twilio", "enqueue(", "commit(", "connect("):
        assert banned not in h2
