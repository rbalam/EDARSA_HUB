import asyncio
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SERVICE = ROOT / "backend/modules/catalogo_ampliado/canary_delivery.py"
ROUTES = ROOT / "backend/modules/catalogo_ampliado/routes.py"


def _load_canary_module(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "backend"))
    spec = importlib.util.spec_from_file_location("gate8h_canary_h1_test", SERVICE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "environment,error",
    [
        ("DEVELOPMENT", "CATALOGO_CANARY_H2_REQUIRED"),
        ("PREVIEW", "CATALOGO_CANARY_H2_REQUIRED"),
        ("PRODUCTION", "CATALOGO_CANARY_ENVIRONMENT_FORBIDDEN"),
        ("UNKNOWN", "CATALOGO_CANARY_ENVIRONMENT_FORBIDDEN"),
    ],
)
def test_gate8h_b_canary_service_is_bounded_and_fail_closed(monkeypatch, environment, error):
    module = _load_canary_module(monkeypatch)
    monkeypatch.setattr(module, "runtime_environment", lambda: environment)
    with pytest.raises(RuntimeError, match=error):
        asyncio.run(
            module.run_notification_canary(
                email="test@example.invalid",
                whatsapp="+12025550123",
                canary_key="test-only",
            )
        )
    status = module.get_canary_quarantine_status()
    assert status["quarantine_status"] == "QUARANTINED_PENDING_H2"
    assert status["real_send_enabled"] is False
    assert status["production_touched"] is False


def test_gate8h_b_canary_route_preserves_rbac_and_returns_503_when_quarantined():
    routes_text = ROUTES.read_text(encoding="utf-8")
    assert "@router.post('/notifications/canary')" in routes_text
    assert "Depends(_gobierno_admin)" in routes_text
    assert "if not body.confirm_real_send:" in routes_text
    assert "except RuntimeError as exc:" in routes_text
    assert "status_code=503" in routes_text
    assert "except ValueError as exc:" in routes_text
    assert "status_code=409" in routes_text


def test_gate8h_b_canary_has_no_hardcoded_recipient():
    text = SERVICE.read_text(encoding="utf-8")
    assert "rbalam@edarsa.com.mx" not in text
    assert "9999003386" not in text
    assert "NotificationDispatcher" not in text
    assert "initialize_providers(" not in text
    assert "process_queue(" not in text
    assert ".enqueue(" not in text
    assert "._process_item(" not in text
