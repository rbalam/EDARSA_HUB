"""Regression tests for the temporary fail-closed inference boundary."""
import asyncio
import builtins

import pytest

from modules.ia_assistant import service


@pytest.fixture
def no_transport(monkeypatch):
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name.startswith("emergentintegrations"):
            pytest.fail("Provider SDK reached before authorization")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    monkeypatch.setattr(service, "_api_key", lambda: pytest.fail("Credential accessed"))


@pytest.mark.parametrize("text", ["hello", "private payroll", "unknown classification"])
def test_unclassified_payload_cannot_reach_transport(no_transport, text):
    with pytest.raises(service.LLMProviderError, match="IA_INFERENCE_ROUTE_REQUIRED"):
        asyncio.run(service._send_llm("test-session", text))


def test_business_context_cannot_reach_transport_or_save(no_transport, monkeypatch):
    monkeypatch.setattr(service.repository, "session_exists_for_user", lambda *args, **kwargs: True)
    monkeypatch.setattr(service.repository, "save_exchange", lambda **kwargs: pytest.fail("Exchange persisted"))
    with pytest.raises(service.LLMProviderError, match="IA_INFERENCE_ROUTE_REQUIRED"):
        asyncio.run(service.enviar_mensaje(
            "test-session", "test@example.invalid", "sales",
            system_context=[{"ok": True, "data": [{"amount": 123}]}],
            access_context={"authorized": True, "usuario_id": "1"},
        ))


def test_system_planner_cannot_reach_transport(no_transport):
    with pytest.raises(service.LLMProviderError, match="IA_INFERENCE_ROUTE_REQUIRED"):
        asyncio.run(service.plan_system_queries(
            "test-session", "sales", [{"operation_id": "test"}],
            access_context={"authorized": True},
        ))


def test_contextual_planner_fails_closed(no_transport, monkeypatch):
    monkeypatch.setattr(service.contextual, "action_prompt", lambda *args, **kwargs: "private context")
    assert asyncio.run(service.plan_contextual_actions(
        "test-session", "sales", "answer", {"module": "sales"},
    )) == []
