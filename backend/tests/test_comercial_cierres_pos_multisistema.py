import asyncio
from datetime import date

import pytest

from core.scheduler.jobs import sync_comercial_v2_job as job
from modules.comercial_v2 import sync_comercial_edarsahub as sync

POS = "c834810b-9425-48d1-8304-4dce8da96f98"


def test_closed_sales_query_uses_language_neutral_datetime():
    query = sync.build_softrestaurant_ventas_cerradas_query({}, date(2026, 12, 28), date(2026, 12, 28))
    assert "CONVERT(datetime, '20261228', 112) AS fecha_hora" in query
    assert "12:00:00 AM" not in query
    assert "CONVERT(date, '2026-12-28') AS fecha_operacion" in query


def test_api_local_config_routes_query_through_readonly_contract(monkeypatch):
    import modules.integrations_runtime.api_local_sync as api
    seen = []
    monkeypatch.setattr(api, "execute_api_local_readonly", lambda cfg, q: seen.append(q) or [{"num_cheques": 1}])
    rows, status = sync.execute_query_on_server({"api_local": object()}, "SELECT 1")
    assert rows == [{"num_cheques": 1}] and status == sync.ConnectionStatus.ONLINE and seen == ["SELECT 1"]

    def down(cfg, q):
        raise api.ApiLocalSyncError("API_LOCAL_OFFLINE")
    monkeypatch.setattr(api, "execute_api_local_readonly", down)
    assert sync.execute_query_on_server({"api_local": object()}, "SELECT 1") == ([], sync.ConnectionStatus.OFFLINE)


def test_sql_units_never_resolve_api_local(monkeypatch):
    import modules.comercial_v2.pos_sales_source as pss
    monkeypatch.setattr(pss, "resolve_pos_sales_source", lambda sid: {"server_id": sid, "sistema": "SoftRestaurant", "transporte": "DATA_SOURCE"})
    assert sync._resolve_api_local_pos_config(POS) is None


def _load(monkeypatch, rows, resolver):
    import core.unidades_service as us
    import modules.comercial_v2.pos_sales_source as pss
    monkeypatch.setattr(us.UnidadesService, "get_all", classmethod(lambda cls, force_refresh=False: rows))
    monkeypatch.setattr(pss, "resolve_pos_sales_source", resolver)
    return job._get_unidades_from_edarsahub()


def _unit(code, system_type, server="s"):
    return {"unidad_negocio_pk": "pk-" + code, "codigo": code, "nombre": code, "server_id": server, "system_type": system_type}


def test_loader_keeps_current_units_and_adds_multisystem_with_transport(monkeypatch):
    def resolver(sid):
        if sid == POS:
            return {"server_id": POS, "sistema": "SoftRestaurant", "transporte": "API_LOCAL"}
        raise ValueError("POS_ORIGEN_NO_UNICO")
    rows = [_unit("A", "SOFTRESTAURANT_PRO"), _unit("B", "MPRO"), _unit("D", "ENTERPRISE", POS), _unit("E", "ENTERPRISE")]
    sr, mpro = _load(monkeypatch, rows, resolver)
    assert [(u["unidad_negocio_id"], u.get("transporte")) for u in sr] == [("A", None), ("D", "API_LOCAL")]
    assert [u["unidad_negocio_id"] for u in mpro] == ["B"]


def test_api_local_unit_queues_iscam_detail_and_payments(monkeypatch):
    rows = [_unit("A", "SOFTRESTAURANT_PRO"), _unit("D", "ENTERPRISE", POS)]
    import core.unidades_service as us
    import modules.comercial_v2.pos_sales_source as pss
    monkeypatch.setattr(us.UnidadesService, "get_all", classmethod(lambda cls, force_refresh=False: rows))
    monkeypatch.setattr(pss, "resolve_pos_sales_source", lambda sid: {"server_id": POS, "sistema": "SoftRestaurant", "transporte": "API_LOCAL"})
    monkeypatch.setattr(job, "get_fecha_operacion", lambda pk: date(2026, 12, 28))
    ok = sync.SyncResult(success=True, run_id="r", unidad_negocio_pk="pk")
    monkeypatch.setattr(sync, "sync_softrestaurant_ventas_cerradas", lambda **kw: ok)
    import core.scheduler.jobs.inteligencia_comercial_enrich as enrich
    import scripts.backfill_detalle_producto_pendientes as bf
    calls = []
    monkeypatch.setattr(bf, "ejecutar_backfill", lambda **kw: calls.append(kw["unidades"]) or (None, {"unidades": [{"dias": [{"status": "YA_CONCILIADO"}]}]}))
    monkeypatch.setattr(enrich, "resync_pagos_unidad", lambda u, *a, **k: calls.append([u]) or {"pagos_extraidos": 0})
    res = asyncio.run(job.execute_sync_comercial_v2(detail_commit=False))
    assert {tuple(c) for c in calls} == {("A",), ("D",)}
    doghaus = next(d for d in res["detalles_unidades"] if d["unidad_negocio_id"] == "D")
    assert doghaus["detalle_producto_status"] == "YA_CONCILIADO"
    assert job._resolve_estatus_general(res) == "COMPLETADO"


@pytest.mark.parametrize("literal", ["DOGHAUS", "8017", "8018", POS])
def test_no_hardcoded_units(literal):
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    for rel in ("core/scheduler/jobs/sync_comercial_v2_job.py", "modules/comercial_v2/sync_comercial_edarsahub.py",
                "scripts/sync_comercial_v2_header_worker.py", "modules/comercial_v2/pos_sales_source.py",
                "modules/integrations_runtime/api_local_connection.py", "scripts/backfill_detalle_producto_pendientes.py",
                "core/scheduler/jobs/inteligencia_comercial_enrich.py"):
        assert literal not in (root / rel).read_text()


def test_range_worker_run_id_fits_sql_columns_for_long_unit_codes():
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "scripts/resync_comercial_range_worker.py").read_text()
    line = next(x for x in text.splitlines() if "run_id = f\"RANGE-" in x)
    fi = ff = date(2026, 9, 1)
    unit = "X" * 40
    run_id = eval(line.split("=", 1)[1].strip(), {"fi": fi, "ff": ff, "unit": unit, "uuid": __import__("uuid")})
    assert len(run_id) <= 50 and run_id.startswith("RANGE-260901-260901-")
