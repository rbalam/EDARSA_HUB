"""Regression tests for the temporary fail-closed inference boundary."""
import asyncio
import builtins

import pytest

from modules.ia_assistant import service



def test_projected_sales_advisory_is_scoped_and_actionable():
    from datetime import date
    cutoff = date(2026, 9, 20)
    projection = dict(ventas_proyectadas=900, desviacion_proyectada_monto=-100,
                      nivel_confianza="MEDIA", metodo="historico")
    month = dict(fecha_inicio="2026-09-01", fecha_fin="2026-09-30",
                 fecha_corte=cutoff.isoformat(), periodo_cerrado=False,
                 ventas_reales=600, presupuesto_periodo=1000,
                 dias_operativos_restantes=10, meta_diaria_requerida=40,
                 proyeccion=projection)
    def evaluate(unit=7, **updates):
        return service.projected_sales_advisory(
            authorized_unit_row=dict(unidad_negocio_pk=unit, mensual={**month, **updates}),
            expected_cutoff=cutoff)
    result = evaluate()
    assert result["advisory_only"] and not result["side_effect"]
    assert "$100.00" in result["mensaje"] and "$40.00" in result["mensaje"]
    assert evaluate()["dedup_key"] == result["dedup_key"] != evaluate(8)["dedup_key"]
    assert evaluate(None) is None
    for changes in (dict(periodo_cerrado=True), dict(fecha_corte="2026-09-19"),
                    dict(dias_operativos_restantes=0), dict(ventas_reales=None),
                    dict(presupuesto_periodo=0), dict(meta_diaria_requerida=float("nan"))):
        assert evaluate(**changes) is None
    for changes in (dict(nivel_confianza="BAJA"), dict(ventas_proyectadas=0),
                    dict(desviacion_proyectada_monto=-1),
                    dict(ventas_proyectadas=1100, desviacion_proyectada_monto=100)):
        assert evaluate(proyeccion={**projection, **changes}) is None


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
