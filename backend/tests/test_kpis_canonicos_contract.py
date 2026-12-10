import os
from unittest.mock import Mock

# TEST-ONLY EDARSAHUB SQL CONFIG BOOTSTRAP
# Los módulos canónicos validan configuración al importarse.
# Estos valores no se utilizan para abrir conexiones.
os.environ.setdefault(
    "EDARSAHUB_SQL_HOST",
    "unit-test.invalid",
)
os.environ.setdefault(
    "EDARSAHUB_SQL_PORT",
    "1433",
)
os.environ.setdefault(
    "EDARSAHUB_SQL_DATABASE",
    "EDARSAHUB",
)
os.environ.setdefault(
    "EDARSAHUB_SQL_USER",
    "UNIT_TEST_READONLY",
)
os.environ.setdefault(
    "EDARSAHUB_SQL_PASSWORD",
    "UNIT_TEST_NOT_A_SECRET",
)

from core.kpis_canonicos import service as service_module
from migrations import comercial_metricas_canonicas_20260609 as catalog


def test_metricas_comerciales_v1_contract(monkeypatch):
    monkeypatch.setattr(
        service_module._Catalogo,
        "defs",
        staticmethod(lambda: {}),
    )

    metricas = (
        service_module.KPIsCanonicosService
        ._metricas_para_agregado({
            "ventas": 1200,
            "ventas_sin_propina": 1000,
            "propinas": 200,
            "cheques": 10,
            "pax": 20,
        })
    )

    assert metricas["ventas"] == 1200
    assert metricas["ventas_total"] == 1200
    assert "ventas_sin_propina" not in metricas
    assert metricas["cheque_promedio"] == 120
    assert metricas["ticket_promedio"] == 120
    assert metricas["pax_promedio"] == 60
    assert metricas["consumo_promedio_pax"] == 60
    assert metricas["pax_por_cheque"] == 2


def test_catalogo_declara_formulas_canonicas():
    metricas = {
        row[0]: row
        for row in catalog.METRICAS
    }

    assert metricas["ventas"][5] == "ventas"

    assert metricas["cheque_promedio"][6:8] == (
        "ventas",
        "cheques",
    )

    assert metricas["ticket_promedio"][6:8] == (
        "ventas",
        "cheques",
    )

    assert metricas["pax_promedio"][6:8] == (
        "ventas",
        "pax",
    )

    assert metricas["pax_por_cheque"][6:8] == (
        "pax",
        "cheques",
    )


def test_series_periodo_resuelve_nombre_legacy_a_unidad_pk(monkeypatch):
    captured = {}
    unidad_pk = "9bc05ced-6b2b-4a0a-aa90-ce649b78e12c"

    monkeypatch.setattr(
        service_module.UnidadesService,
        "resolver_pk",
        staticmethod(lambda valor: unidad_pk),
    )

    def fake_execute_sql_query_params(*args):
        captured["sql"] = args[-2]
        captured["params"] = args[-1]
        return [{
            "periodo": "2026-07-01",
            "fecha_inicio": "2026-07-01",
            "fecha_fin": "2026-07-01",
            "ventas": 1200,
            "propinas": 200,
            "cheques": 10,
            "pax": 20,
            "dias": 1,
        }]

    monkeypatch.setattr(
        service_module,
        "execute_sql_query_params",
        fake_execute_sql_query_params,
    )
    monkeypatch.setattr(
        service_module._Catalogo,
        "defs",
        staticmethod(lambda: {}),
    )

    rows = service_module.KPIsCanonicosService.series_periodo(
        desde="2026-07-01",
        hasta="2026-07-02",
        nivel="dia",
        unidad_nombre="130° Mérida",
    )

    assert "CONVERT(varchar(36), unidad_negocio_pk) = %s" in captured["sql"]
    assert "unidad_negocio_nombre = %s" not in captured["sql"]
    assert captured["params"] == (
        "2026-07-01",
        "2026-07-02",
        unidad_pk,
    )
    assert rows[0]["ventas"] == 1200
    assert rows[0]["cheque_promedio"] == 120
    assert rows[0]["pax_promedio"] == 60


def test_series_periodo_falla_cerrado_si_unidad_no_resuelve(monkeypatch):
    execute = Mock(side_effect=AssertionError("no debe consultar sin unidad_pk"))

    monkeypatch.setattr(
        service_module.UnidadesService,
        "resolver_pk",
        staticmethod(lambda valor: None),
    )
    monkeypatch.setattr(
        service_module,
        "execute_sql_query_params",
        execute,
    )

    assert service_module.KPIsCanonicosService.series_periodo(
        desde="2026-07-01",
        hasta="2026-07-02",
        nivel="dia",
        unidad_nombre="unidad inexistente",
    ) == []
    execute.assert_not_called()


def test_agregados_scope_vacio_no_consulta(monkeypatch):
    execute = Mock(side_effect=AssertionError("scope vacio no debe consultar"))
    conn = Mock(side_effect=AssertionError("scope vacio no debe conectar"))
    monkeypatch.setattr(service_module, "execute_sql_query_params", execute)
    monkeypatch.setattr(service_module, "_conn", conn)
    for scope in ([], (), iter(())):
        assert service_module.KPIsCanonicosService.agregados_por_unidad(
            "2026-07-01", "2026-07-02", scope
        ) == []
    execute.assert_not_called()
    conn.assert_not_called()


def test_agregados_scope_none_y_explicito_preservan_semantica(monkeypatch):
    rows = [
        {"unidad_pk": "u1", "ventas": 100, "cheques": 1},
        {"unidad_pk": "u2", "ventas": 200, "cheques": 1},
    ]
    monkeypatch.setattr(service_module, "_conn", lambda: ())
    monkeypatch.setattr(service_module, "execute_sql_query_params", lambda *args: rows)
    monkeypatch.setattr(
        service_module.KPIsCanonicosService, "_identidad",
        staticmethod(lambda pk: {"unidad_pk": pk}),
    )
    svc = service_module.KPIsCanonicosService
    assert [r["unidad_pk"] for r in svc.agregados_por_unidad("2026-07-01", "2026-07-02")] == ["u1", "u2"]
    assert [r["unidad_pk"] for r in svc.agregados_por_unidad("2026-07-01", "2026-07-02", iter(["u2"]))] == ["u2"]


def test_desglose_conserva_scope_en_tres_lecturas(monkeypatch):
    svc = service_module.KPIsCanonicosService
    calls = []

    def resumen(desde, hasta, unidad_pks, corte_dia_operativo):
        scope = None if unidad_pks is None else tuple(unidad_pks)
        calls.append((desde, hasta, scope, corte_dia_operativo))
        return {"scope": scope}

    monkeypatch.setattr(svc, "resumen_periodo", staticmethod(resumen))
    for scope, expected in ((None, None), (iter(()), ()), (iter(["u2"]), ("u2",)), (["u1", "u2"], ("u1", "u2"))):
        calls.clear()
        result = svc.resumen_periodo_desglosado("2026-07-01", "2026-07-02", scope)
        assert calls == [
            ("2026-07-01", "2026-07-02", expected, mode)
            for mode in ("excluir", "solo", "incluir")
        ]
        assert all(result[key]["scope"] == expected for key in (
            "acumulado_cerrado", "dia_actual", "total_incluyendo_dia"
        ))
