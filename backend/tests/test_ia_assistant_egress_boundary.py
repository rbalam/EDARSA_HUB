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



@pytest.mark.parametrize("case, expected", [
    ("ok", 200), ("denied", 403), ("ambiguous", 422), ("wrong_unit", 409),
    ("stale", 503), ("wrong_period", 503), ("missing", 503),
])
def test_jarvis_monthly_sales(no_transport, monkeypatch, case, expected):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from modules.ia_assistant import query_bridge as bridge
    from modules.comercial import service as commercial

    catalog = [{"operation_id": "units", "path": "/api/unidades-negocio"},
               {"operation_id": "sales", "path": "/api/comercial/dashboard/{server_id}"}]
    row = dict(nombre="Centro", codigo="CTR", id="u", server_id="s", config_origin="EDARSAHUB_SQL")
    monkeypatch.setattr(commercial, "_resolver_unidad_pks_dashboard",
                        lambda *_: ["x" if case == "wrong_unit" else "u"])

    async def read(app, ops, spec, **kwargs):
        if spec["operation_id"] == "units":
            return dict(ok=True, data=[row, row] if case == "ambiguous" else [row])
        assert spec["path_params"] == {"server_id": "s"}
        assert spec["query_params"]["meses"] == "09"
        assert spec["query_params"]["anios"] == "2026"
        if case == "denied":
            return dict(ok=False, status_code=403)
        return dict(ok=True, data=dict(
            source_status="STALE" if case == "stale" else "SUCCESS",
            source_type="KPIsCanonicosService", fecha_inicio="2026-09-01",
            fecha_fin="2026-09-28" if case == "wrong_period" else "2026-09-30",
            kpis={"ventas_periodo": None if case == "missing" else 1234.56},
        ))

    monkeypatch.setattr(bridge, "execute_catalog_operation", read)
    message = "Consulta en EDARSAHUB las ventas reales sin propina de Centro del 1 al 30 de septiembre de 2026 en MXN. Indica fuente y corte."
    assert bridge._monthly_sales_intent("Dame las ventas del mes de septiembre del 2026 de la sucursal de Centro")[0] == "centro"
    assert bridge._monthly_sales_intent(message.replace("30 de", "15 de")) is None
    assert bridge._monthly_sales_intent("ventas por mesero") is None
    call = bridge.monthly_sales_answer(SimpleNamespace(app=None, headers={}), catalog, message)
    if expected == 200:
        answer, op = asyncio.run(call)
        assert "$1,234.56" in answer and op == "sales"
    else:
        with pytest.raises(HTTPException) as err:
            asyncio.run(call)
        assert err.value.status_code == expected


def test_contextual_planner_fails_closed(no_transport, monkeypatch):
    monkeypatch.setattr(service.contextual, "action_prompt", lambda *args, **kwargs: "private context")
    assert asyncio.run(service.plan_contextual_actions(
        "test-session", "sales", "answer", {"module": "sales"},
    )) == []
