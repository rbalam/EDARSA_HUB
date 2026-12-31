from pathlib import Path

import pytest

from modules.comercial_analytics.repository_tickets import list_discounts
from modules.ia_assistant import query_bridge

ROOT = Path(__file__).resolve().parents[1]
ROUTES = ROOT / "modules/comercial_analytics/routes.py"
SERVICE = ROOT / "modules/ia_assistant/service.py"


def test_jarvis_preventive_sales_rejects_wrong_scope_and_cutoff(monkeypatch):
    from datetime import date
    from modules.ia_assistant import routes
    unit = {"unidad_negocio_pk": "x", "codigo": "X"}
    cutoff = date(2026, 9, 15)
    monkeypatch.setattr(routes.service, "projected_sales_advisory", lambda **kw: {"ok": True})
    def check(rows, day="2026-09-15"):
        return routes._preventive_sales({"por_unidad": rows, "fecha_referencia": day}, unit, cutoff)
    row = {"unidad_negocio_pk": "x", "unidad_codigo": "X"}
    assert check([row]) == {"ok": True}
    assert check([row, row]) is None
    assert check([row], "2026-09-14") is None
    assert check([{**row, "unidad_codigo": "Y"}]) is None
    assert check([{**row, "unidad_negocio_pk": "y"}]) is None


def test_jarvis_preventive_denies_missing_sql_authority(monkeypatch):
    import asyncio
    from fastapi import HTTPException, Response
    from modules.ia_assistant import routes
    monkeypatch.setattr(routes.access, "build_ai_access_context", lambda user: {"authorized": False})
    with pytest.raises(HTTPException) as exc:
        asyncio.run(routes.alertas_preventivas(Response(), 0, {}))
    assert exc.value.status_code == 403


def test_jarvis_automatic_sales_and_margin_only_for_verified_cut(monkeypatch):
    import asyncio
    from datetime import date
    from fastapi import Response
    from modules.ia_assistant import routes
    from modules.comercial_v2 import presupuestos_routes as budgets
    from modules.costos_margenes import routes_alertas_rentabilidad as margins
    unit = dict(unidad_negocio_pk="abc", codigo="U", nombre="Unidad")
    async def allowed(user):
        return [unit]
    report = dict(sincronizacion_verificada=True, unidad="U")
    async def costs(**kwargs):
        assert kwargs["unidad"] == "U"
        assert kwargs["fecha_fin"] == date(2026, 9, 15)
        return report
    monkeypatch.setattr(routes.access, "build_ai_access_context", lambda u: dict(
        authorized=True, source="RBAC_SQL", source_policy="EDARSAHUB_ONLY"))
    monkeypatch.setattr(budgets, "_resolver_alcance_unidades", allowed)
    monkeypatch.setattr(budgets, "get_fechas_operativas_actuales", lambda codes: {"U": date(2026, 9, 16)})
    from datetime import datetime
    monkeypatch.setattr(budgets, "get_mexico_now", lambda: datetime(2026, 9, 16))
    monkeypatch.setattr(budgets, "_construir_resumen_presupuestos_sync", lambda **kw: dict(
        fecha_referencia="2026-09-15", por_unidad=[dict(unit, unidad_codigo="U")]))
    monkeypatch.setattr(routes.service, "projected_sales_advisory", lambda **kw: dict(mensaje="ventas"))
    monkeypatch.setattr(margins, "obtener_alertas_e_impacto_economico", costs)
    monkeypatch.setattr(routes.query_bridge, "projected_margin_advisories", lambda *args, **kw: [dict(mensaje="margen")])
    def run():
        return asyncio.run(routes.alertas_preventivas(Response(), 0, {}))
    assert [item["tipo"] for item in run()["avisos"]] == ["Ventas", "Rentabilidad"]
    report["sincronizacion_verificada"] = False
    data = run()
    assert data["parcial"] and [item["tipo"] for item in data["avisos"]] == ["Ventas"]


def test_catalog_prioritizes_user_intent_over_current_view():
    catalog = [
        {
            "operation_id": "ventas_actuales",
            "path": "/api/comercial/ventas",
            "summary": "Ventas del periodo",
            "tags": ["Comercial"],
            "parameters": [],
        },
        {
            "operation_id": "commercial_discounts",
            "path": "/api/comercial/analytics/descuentos",
            "summary": "Descuentos aplicados en ventas por ticket y producto",
            "tags": ["Commercial Analytics"],
            "parameters": [],
        },
    ]
    ranked = query_bridge.catalog_for_prompt(
        catalog,
        "dame el detalle de los descuentos aplicados",
        context_text="vista ventas detalle ventas ticket comercial",
        limit=2,
    )
    assert ranked[0]["operation_id"] == "commercial_discounts"


def test_discount_repository_returns_edarsahub_dataset():
    calls = []

    def fake(sql, params):
        calls.append((sql, params))
        if "COUNT(*) AS total" in sql:
            return [{"total": 1}]
        if "tickets_con_descuento" in sql:
            return [{"descuento_total": 125.5, "tickets_con_descuento": 1}]
        return [{
            "unidad_negocio_id": "CF",
            "unidad": "CIENFUEGOS",
            "sucursal": "001",
            "fecha_operacion": "2026-10-08",
            "fecha_hora": "2026-10-08T13:00:00",
            "numero_ticket": "1001",
            "producto_codigo": "P1",
            "producto": "Producto",
            "familia": "Alimentos",
            "cantidad": 1,
            "precio_unitario": 1000,
            "importe_bruto": 1000,
            "importe_neto": 874.5,
            "descuento": 125.5,
            "descuento_pct": 12.55,
            "tipo_descuento_id": "DESC10",
            "tipo_descuento_descripcion": "Descuento autorizado",
            "tipo_descuento_valor": 10,
            "partida_comentario_descuento": "Autorizado",
            "ticket_comentario_descuento": None,
        }]

    result = list_discounts(
        fecha_inicio="2026-10-01",
        fecha_fin="2026-10-08",
        allowed_unit_codes=["CF"],
        unidad_negocio_id="CF",
        query_executor=fake,
    )
    assert result["resumen"]["descuento_total"] == 125.5
    assert result["items"][0]["tipo_descuento_descripcion"] == "Descuento autorizado"
    assert result["traceability"]["source_policy"] == "EDARSAHUB_ONLY"
    assert result["traceability"]["rbac"] == "UNIDADES_AUTORIZADAS"
    assert len(calls) == 3


def test_discount_repository_rejects_unit_outside_profile_scope():
    with pytest.raises(PermissionError):
        list_discounts(
            fecha_inicio="2026-10-01",
            fecha_fin="2026-10-08",
            allowed_unit_codes=["CF"],
            unidad_negocio_id="ORIGEN",
            query_executor=lambda _sql, _params: [],
        )


@pytest.mark.parametrize("count,verified", [(0, True), (1, True), (2, True), (0, False)])
def test_budget_unit_writer_and_atomicity(monkeypatch, count, verified):
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    import pymssql
    from core.config import edarsahub_config
    from modules.comercial_v2.presupuestos_repository import upsert_presupuesto_mensual_finanzas

    cfg = SimpleNamespace(profile="writer", host="invalid", port=1, database="test",
                          user="test", password="")
    config = MagicMock(return_value=cfg)
    monkeypatch.setattr(edarsahub_config, "get_edarsahub_sql_config", config)
    connect = MagicMock()
    monkeypatch.setattr(pymssql, "connect", connect)
    conn = connect.return_value
    cur = conn.cursor.return_value
    cur.fetchall.return_value = [{"PresupuestoID": i + 1} for i in range(count)]
    cur.fetchone.return_value = {"PresupuestoID": 1, "Monto_Presupuestado": 120 if verified else 0}
    args = dict(unidad_negocio_pk="00000000-0000-0000-0000-000000000001",
                anio=2026, mes=12, monto_presupuestado=120, usuario_email="test")
    if count > 1 or not verified:
        with pytest.raises(ValueError if count > 1 else RuntimeError):
            upsert_presupuesto_mensual_finanzas(**args)
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()
    else:
        result = upsert_presupuesto_mensual_finanzas(**args)
        assert result["action"] == ("UPDATED" if count else "CREATED")
        conn.commit.assert_called_once()
    config.assert_called_once_with(profile="writer")
    assert connect.call_args.kwargs["autocommit"] is False
    assert "UPDLOCK, HOLDLOCK" in cur.execute.call_args_list[0].args[0]
    if count:
        assert all("INSERT INTO" not in call.args[0] for call in cur.execute.call_args_list)
    conn.close.assert_called_once()


def test_planner_declares_view_is_not_authorization_boundary():
    source = SERVICE.read_text(encoding="utf-8")
    routes = ROUTES.read_text(encoding="utf-8")
    assert "NO limites la consulta a la tabla," in source
    assert "columnas visibles" in source
    assert "La intención explícita del mensaje tiene prioridad" in source
    assert 'No respondas "no autorizado" solo porque' in source
    assert '"/descuentos"' in routes
    assert "list_discounts" in routes
