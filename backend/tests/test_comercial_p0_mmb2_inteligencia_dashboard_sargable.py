from pathlib import Path
from unittest.mock import MagicMock
import pytest

from fastapi import HTTPException


ROOT = Path(__file__).resolve().parents[2]
ROUTES = ROOT / "backend/modules/inteligencia_comercial/routes.py"


def test_mmb2_sargable_predicates_no_isnull_activo_in_detalle_queries():
    src = ROUTES.read_text(encoding="utf-8")
    assert "ISNULL({a}activo,1)=1" not in src
    assert 'where = "ISNULL(activo,1)=1"' not in src
    assert 'where = ["ISNULL(d.activo,1)=1"' not in src
    assert "{a}activo = 1" in src
    assert "{a}fecha_operacion >= %s" in src
    assert "{a}fecha_operacion <= %s" in src
    assert "GROUP BY unidad_negocio_id, fecha_operacion, numero_ticket" in src
    assert "WITH agg AS (" in src
    assert "attrs AS (" in src
    assert "with _shared_read_connection():" in src


def test_mmb2_detalle_where_returns_sargable_sql_and_canonical_params(monkeypatch):
    from modules.inteligencia_comercial import routes as ic

    monkeypatch.setattr(ic, "_resolver_unidad_codigo_runtime", lambda v: "130MID")
    where, params = ic._detalle_where("a5547321-1139-4d2b-9d53-182ca737b6b6", "2026-12-01", "2026-12-22", alias="d")
    assert where == "d.activo = 1 AND d.fecha_operacion >= %s AND d.fecha_operacion <= %s AND d.unidad_negocio_id = %s"
    assert params == ("2026-12-01", "2026-12-22", "130MID")

    where_all, params_all = ic._detalle_where(None, "2026-12-01", "2026-12-22")
    assert where_all == "activo = 1 AND fecha_operacion >= %s AND fecha_operacion <= %s"
    assert params_all == ("2026-12-01", "2026-12-22")


def test_mmb2_top_productos_two_stage_cte_params_and_schema(monkeypatch):
    from modules.inteligencia_comercial import routes as ic

    captured = {}

    def fake_exec(sql, params=None):
        captured["sql"] = sql
        captured["params"] = params
        return [
            {
                "nombre": "RIB EYE OZ",
                "codigo": "0000004723",
                "familia": "CORTES",
                "subfamilia": "RES",
                "casa": "",
                "alcohol": 0.0,
                "cantidad": 10,
                "ventas": 12500.5,
                "propina": 1250.0,
            }
        ]

    monkeypatch.setattr(ic, "execute_query", fake_exec)
    out = ic._real_top_productos(None, "2026-12-01", "2026-12-22", limit=7)
    assert "WITH agg AS" in captured["sql"]
    assert "IN (SELECT nombre FROM agg)" in captured["sql"]
    assert captured["params"] == ("2026-12-01", "2026-12-22", "2026-12-01", "2026-12-22")
    assert len(out) == 1
    assert out[0]["producto"] == "RIB EYE OZ"
    assert out[0]["ventas"] == 12500.5
    assert out[0]["familia"] == "CORTES"


def test_mmb2_shared_read_connection_reuses_and_closes_fail_closed(monkeypatch):
    from modules.inteligencia_comercial import routes as ic

    fake_cursor = MagicMock()
    fake_cursor.fetchall.return_value = [{"t": 100.0}]
    fake_conn = MagicMock()
    fake_conn.cursor.return_value = fake_cursor
    opener = MagicMock(return_value=fake_conn)
    monkeypatch.setattr(ic, "get_connection", opener)

    with ic._shared_read_connection():
        r1 = ic.execute_query("SELECT 1 AS t")
        r2 = ic.execute_query("SELECT 2 AS t")

    assert r1 == [{"t": 100.0}]
    assert r2 == [{"t": 100.0}]
    opener.assert_called_once()
    fake_conn.close.assert_called_once()
    assert getattr(ic._SHARED_READ_CONN, "conn", None) is None


def test_mmb2_shared_read_connection_error_raises_503_and_cleans_up(monkeypatch):
    from modules.inteligencia_comercial import routes as ic

    fake_cursor = MagicMock()
    fake_cursor.execute.side_effect = RuntimeError("SQL timeout")
    fake_conn = MagicMock()
    fake_conn.cursor.return_value = fake_cursor
    monkeypatch.setattr(ic, "get_connection", lambda: fake_conn)

    with pytest.raises(HTTPException) as exc_info:
        with ic._shared_read_connection():
            ic.execute_query("SELECT 1")

    assert exc_info.value.status_code == 503
    assert exc_info.value.detail["code"] == "INTELIGENCIA_SQL_UNAVAILABLE"
    assert getattr(ic._SHARED_READ_CONN, "conn", None) is None
    assert fake_conn.close.call_count >= 1


def test_mmb2_dashboard_sincrono_reuses_single_shared_connection(monkeypatch):
    from contextlib import contextmanager
    from modules.inteligencia_comercial import routes as ic

    entered = {"count": 0}

    @contextmanager
    def fake_shared():
        entered["count"] += 1
        yield object()

    monkeypatch.setattr(ic, "_shared_read_connection", fake_shared)
    monkeypatch.setattr(
        ic,
        "_desglose_periodo_canonico_portal",
        lambda fi, ff, u: {
            "acumulado_cerrado": {"atomos": {"dias": 1, "ventas": 100.0, "pax": 2, "cheques": 1}},
            "dia_actual": {},
            "total_incluyendo_dia": {"atomos": {"ventas": 100.0}},
        },
    )
    monkeypatch.setattr(ic, "_real_detalle_total", lambda *a, **k: 100.0)
    monkeypatch.setattr(ic, "_real_horario", lambda *a, **k: [])
    monkeypatch.setattr(ic, "_real_top_productos", lambda *a, **k: [])
    monkeypatch.setattr(ic, "_real_casas", lambda *a, **k: [])
    monkeypatch.setattr(ic, "_real_familias", lambda *a, **k: [])
    monkeypatch.setattr(ic, "_real_clasificacion_nested", lambda *a, **k: [])

    res = ic._dashboard_sincrono("todas", None, "2026-12-01", "2026-12-21")
    assert entered["count"] == 1
    assert res["_detalle_total"] == 100.0
