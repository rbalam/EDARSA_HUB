import asyncio
from pathlib import Path

import pytest
from core.scheduler.jobs import sync_comercial_abiertas_v2_job as job
from modules.comercial_v2 import sync_comercial_edarsahub as sync
from modules.comercial_v2.pos_sales_source import select_pos_sales_source

POS = "c834810b-9425-48d1-8304-4dce8da96f98"
BACK = "f70e4c12-00ef-452f-8e00-af79bbfcf112"


def _row(server_id, system_type, visible=True, rol="VENTAS_DIA_API_LOCAL", empresa=6, activo=True, tipo="API_LOCAL"):
    return {"empresa_id": empresa, "server_id": server_id, "system_type": system_type, "tipo_conexion": tipo,
            "rol_conexion": rol, "activo": activo, "visible_en_operaciones": visible}


def test_backoffice_is_excluded_and_pos_resolved_by_role():
    rows = [_row(POS, "SOFTRESTAURANT_PRO"), _row(BACK, "ENTERPRISE", visible=False)]
    assert select_pos_sales_source(POS, rows) == {"server_id": POS, "sistema": "SoftRestaurant", "transporte": "API_LOCAL"}


@pytest.mark.parametrize("rows, error", [
    ([_row(POS, "SOFTRESTAURANT_PRO"), _row(BACK, "SOFTRESTAURANT_PRO")], "POS_ORIGEN_NO_UNICO"),
    ([_row(POS, "SOFTRESTAURANT_PRO", visible=False)], "POS_ORIGEN_NO_UNICO"),
    ([_row(POS, "SOFTRESTAURANT_PRO", activo=False)], "POS_ORIGEN_NO_UNICO"),
    ([_row(POS, "SOFTRESTAURANT_PRO", rol="OTRO")], "POS_ORIGEN_NO_UNICO"),
    ([_row(POS, "ENTERPRISE"), _row(BACK, "SOFTRESTAURANT_PRO")], "POS_ORIGEN_DISTINTO_A_UNIDAD"),
    ([_row(POS, "SOFTRESTAURANT_PRO"), _row(POS, "SOFTRESTAURANT_PRO", empresa=7)], "POS_EMPRESA_AMBIGUA"),
    ([], "POS_EMPRESA_AMBIGUA"),
    ([_row(POS, "MPRO")], "POS_SIN_ADAPTADOR_UNIVERSAL"),
])
def test_fails_closed_when_source_is_not_unique_or_unsupported(rows, error):
    with pytest.raises(ValueError, match=error):
        select_pos_sales_source(POS, rows)


def _units(monkeypatch, rows, resolver):
    import core.unidades_service as us
    import modules.comercial_v2.pos_sales_source as pss
    monkeypatch.setattr(us.UnidadesService, "get_all", classmethod(lambda cls, force_refresh=False: rows))
    monkeypatch.setattr(pss, "resolve_pos_sales_source", resolver)
    return job._get_unidades_from_edarsahub()


def _unit(code, system_type, server="s-" + "x"):
    return {"unidad_negocio_pk": "pk-" + code, "codigo": code, "nombre": code, "server_id": server, "system_type": system_type}


def test_current_units_keep_their_path_and_never_call_resolver(monkeypatch):
    def boom(_):
        raise AssertionError("no debe resolverse")
    sr, mpro = _units(monkeypatch, [_unit("A", "SoftRestaurant"), _unit("B", "MPRO")], boom)
    assert [u["unidad_negocio_id"] for u in sr] == ["A"] and "transporte" not in sr[0]
    assert [u["unidad_negocio_id"] for u in mpro] == ["B"]


def test_multisystem_unit_joins_sr_with_api_transport_and_failure_is_isolated(monkeypatch):
    def resolver(server_id):
        if server_id == POS:
            return {"server_id": POS, "sistema": "SoftRestaurant", "transporte": "API_LOCAL"}
        raise ValueError("POS_ORIGEN_NO_UNICO")
    rows = [_unit("A", "SoftRestaurant"), _unit("D", "ENTERPRISE", POS), _unit("E", "ENTERPRISE", BACK)]
    sr, mpro = _units(monkeypatch, rows, resolver)
    assert [(u["unidad_negocio_id"], u.get("transporte")) for u in sr] == [("A", None), ("D", "API_LOCAL")]
    assert mpro == []


def test_sql_units_still_use_sql_adapter(monkeypatch):
    calls = []
    monkeypatch.setattr(sync, "execute_query_on_server", lambda cfg, q, context="web": calls.append(context) or ([{"x": 1}], sync.ConnectionStatus.ONLINE))
    assert job._execute_sr_query({"host": "h"}, "SELECT 1") == ([{"x": 1}], sync.ConnectionStatus.ONLINE)
    assert calls == ["jobs"]


def test_api_local_adapter_is_readonly_and_offline_never_becomes_zero(monkeypatch):
    import modules.integrations_runtime.api_local_sync as api
    real = api.execute_api_local_readonly
    monkeypatch.setattr(api, "execute_api_local_readonly", lambda cfg, q: [{"ventas_abiertas": 10}])
    assert job._execute_sr_query({"api_local": object()}, "SELECT 1") == ([{"ventas_abiertas": 10}], sync.ConnectionStatus.ONLINE)

    def down(cfg, q):
        raise api.ApiLocalSyncError("API_LOCAL_OFFLINE")
    monkeypatch.setattr(api, "execute_api_local_readonly", down)
    rows, status = job._execute_sr_query({"api_local": object()}, "SELECT 1")
    assert rows == [] and status != sync.ConnectionStatus.ONLINE

    cfg = api.ApiLocalSyncConfig(server_id=POS, server_name="x", api_url="http://x", api_key="k")
    with pytest.raises(ValueError, match="ONLY_SELECT_OR_WITH_ALLOWED|DML_DDL_OR_CONTROL_FORBIDDEN"):
        asyncio.run(asyncio.to_thread(real, cfg, "DELETE FROM cheques", request_get=lambda *a, **k: None))


def test_no_hardcoded_units_in_new_source_and_no_new_scheduler():
    text = Path(job.__file__).with_name("sync_comercial_abiertas_v2_job.py").read_text()
    source = Path(__file__).resolve().parents[1].joinpath("modules/comercial_v2/pos_sales_source.py").read_text()
    for literal in ("DOGHAUS", "8017", "8018", POS, BACK):
        assert literal not in source
        assert literal not in text.split("def _execute_sr_query")[1].split("def _merge_mpro_summary_detail_rows")[0]
    assert "add_job" not in source
