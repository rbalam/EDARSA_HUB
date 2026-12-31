from datetime import date, datetime
from decimal import Decimal

import modules.integrations_runtime.api_local_connection as alc
import modules.integrations_runtime.api_local_sync as api
import pytest

CFG = api.ApiLocalSyncConfig(server_id="s", server_name="n", api_url="http://pos/sql", api_key="k")


class _Resp:
    def __init__(self, payload, status=200):
        self._payload, self.status_code, self.text = payload, status, ""

    def json(self):
        return self._payload


def _get(payload, seen):
    def request_get(url, params=None, headers=None, timeout=None):
        seen.append(params["sql"])
        return _Resp(payload)
    return request_get


def test_bind_params_quotes_and_uses_iso_dates():
    sql = alc.bind_params("SELECT a FROM t WHERE f >= %s AND n = %s AND x = %s AND d = %s",
                          ("2026-12-27 09:00:00", "O'Hara", None, date(2026, 9, 1)))
    assert "'2026-12-27T09:00:00'" in sql and "N'O''Hara'" in sql and "x = NULL" in sql and "'2026-09-01T00:00:00'" in sql
    assert alc.bind_params("SELECT 1 AS k FROM t WHERE a >= '2026-09-01'") == "SELECT 1 AS k FROM t WHERE a >= '2026-09-01T00:00:00'"
    with pytest.raises(ValueError, match="API_LOCAL_PARAMS_MISMATCH"):
        alc.bind_params("SELECT %s", ())


def test_inline_ctes_produces_select_only_equivalent():
    sql = "WITH h AS (SELECT folio FROM cheques WITH (NOLOCK) WHERE n = 'a)b'), l AS (SELECT h.folio FROM h LEFT JOIN d ON d.f = h.folio) SELECT l.folio FROM l ORDER BY l.folio"
    out = alc.inline_ctes(sql)
    assert out.upper().startswith("SELECT")
    assert "FROM (SELECT h.folio FROM (SELECT folio FROM cheques WITH (NOLOCK) WHERE n = 'a)b') h LEFT JOIN d" in out
    assert out.endswith(") l ORDER BY l.folio")
    assert alc.inline_ctes("SELECT 1 AS a") == "SELECT 1 AS a"


def test_cursor_converts_types_scalar_columns_and_keeps_readonly(monkeypatch):
    seen = []
    real = api.execute_api_local_readonly
    monkeypatch.setattr(alc, "execute_api_local_readonly",
                        lambda cfg, q, **kw: real(cfg, q, request_get=_get({"data": ["folio", "fecha"]}, seen), **kw))
    cur = alc.ApiLocalReadonlyConnection(CFG).cursor(as_dict=True)
    cur.execute("SELECT c.name FROM sys.columns c WHERE c.object_id = OBJECT_ID(%s)", ("cheques",))
    assert [r["name"] for r in cur.fetchall()] == ["folio", "fecha"]

    monkeypatch.setattr(alc, "execute_api_local_readonly",
                        lambda cfg, q, **kw: real(cfg, q, request_get=_get({"data": [{"f": "2026-12-27T09:52:30", "v": 1.1, "n": 3}]}, seen), **kw))
    cur.execute("SELECT f, v, n FROM t")
    assert cur.fetchone() == {"f": datetime(2026, 12, 27, 9, 52, 30), "v": Decimal("1.1"), "n": 3}
    tup = alc.ApiLocalReadonlyConnection(CFG).cursor(as_dict=False)
    tup.execute("SELECT f, v, n FROM t")
    assert tup.fetchall() == [(datetime(2026, 12, 27, 9, 52, 30), Decimal("1.1"), 3)] and tup.description[0][0] == "f"
    with pytest.raises(ValueError):
        cur.execute("UPDATE cheques SET total = 0")


def test_executor_without_scalar_column_still_rejects_scalars():
    with pytest.raises(api.ApiLocalSyncError, match="ROWS_MUST_BE_OBJECTS"):
        api.execute_api_local_readonly(CFG, "SELECT a FROM t", request_get=_get({"data": [1, 2]}, []))


def test_detail_and_payments_route_api_local_units_through_readonly_connection(monkeypatch):
    import core.scheduler.jobs.inteligencia_comercial_enrich as enrich
    import modules.comercial_v2.pos_sales_source as pss
    import scripts.poblar_ventas_detalle_producto_canonico as poblar
    cfg = {"unidad_codigo": "U1", "unidad_pk": "pk", "system_type": "SOFTRESTAURANT", "api_local": CFG}
    assert isinstance(poblar.get_pos_connection(cfg), alc.ApiLocalReadonlyConnection)
    assert isinstance(enrich._connect_pos(cfg), alc.ApiLocalReadonlyConnection)
    monkeypatch.setattr(pss, "list_api_local_pos_configs", lambda unidades=None: [cfg])
    monkeypatch.setattr(enrich, "resolve_pos_runtime_context", lambda *a, **k: pytest.fail("SQL directo no debe usarse"))
    monkeypatch.setattr(enrich, "_extract_softrestaurant", lambda c, fi, ff: ([], [{"folio": 1}]) if c is not cfg and c["api_local"] is CFG else pytest.fail())
    out = enrich.resync_pagos_unidad("U1", "2026-12-27", "2026-12-28", dry_run=True)
    assert out["pagos_extraidos"] == 1 and out["sistema"] == "SoftRestaurant" and out["dry_run"] is True


def test_backfill_merges_api_local_units_without_sql_lookup(monkeypatch):
    import modules.comercial_v2.pos_sales_source as pss
    import scripts.backfill_detalle_producto_pendientes as bf
    cfg = {"unidad_codigo": "U1", "unidad_pk": "pk", "unidad_nombre": "Uno", "system_type": "SOFTRESTAURANT", "api_local": CFG}
    monkeypatch.setattr(pss, "list_api_local_pos_configs", lambda unidades=None: [cfg])
    def sql_units(u=None):
        if u == ["U1"]:
            raise RuntimeError("Ninguna unidad configurada coincide con: U1")
        return [{"unidad_codigo": "S1"}]
    monkeypatch.setattr(bf, "get_unidades_negocio_pos", sql_units)
    monkeypatch.setattr(bf, "get_pos_config_for_unidad", lambda row: {"unidad_codigo": row["unidad_codigo"]})
    monkeypatch.setattr(bf, "_load_runtime_rows", lambda *a: [])
    monkeypatch.setattr(bf, "_runtime_for", lambda rows, cfg, dia: None)
    monkeypatch.setattr(bf, "_detalle_existente", lambda *a: {})
    code, res = bf.ejecutar_backfill(date(2026, 9, 1), date(2026, 9, 2), unidades=["U1"], commit=False)
    assert code == 0 and res["unidades"][0]["unidad"] == "U1" and res["unidades"][0]["dias"][0]["status"] == "SIN_RUNTIME"

    monkeypatch.setattr(pss, "list_api_local_pos_configs", lambda unidades=None: pytest.fail("unidad SQL no consulta API_LOCAL"))
    _, res = bf.ejecutar_backfill(date(2026, 9, 1), date(2026, 9, 2), unidades=["S1"], commit=False)
    assert [u["unidad"] for u in res["unidades"]] == ["S1"]
