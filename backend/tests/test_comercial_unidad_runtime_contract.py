import ast
import asyncio
from pathlib import Path
from typing import Optional
from unittest.mock import Mock

from fastapi import HTTPException


BACKEND = Path(__file__).resolve().parents[1]
INTEL = (BACKEND / "modules/inteligencia_comercial/routes.py").read_text(
    encoding="utf-8"
)
REPORTEADOR = (BACKEND / "modules/reporteador_bi/routes.py").read_text(
    encoding="utf-8"
)
VALIDATION_020 = (
    BACKEND / "database/validation/20260717_020_comercial_runtime_contract_validation.sql"
).read_text(encoding="utf-8")

UUID = "9bc05ced-6b2b-4a0a-aa90-ce649b78e12c"
CODIGO = "130MID"


def _load_functions(source, names, namespace=None):
    wanted = set(names)
    nodes = []
    for node in ast.parse(source).body:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in wanted
        ):
            node.decorator_list = []
            nodes.append(node)
    assert {node.name for node in nodes} == wanted
    module = ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[]))
    scope = {
        "Optional": Optional,
        "HTTPException": HTTPException,
        "Query": lambda default=None, **_kwargs: default,
    }
    scope.update(namespace or {})
    exec(compile(module, "<contract-functions>", "exec"), scope)
    return scope


def _if_exists_blocks(sql):
    marker = "IF EXISTS ("
    cursor = 0
    blocks = []
    while True:
        start = sql.find(marker, cursor)
        if start < 0:
            return blocks
        open_paren = sql.find("(", start)
        depth = 0
        in_string = False
        close_paren = None
        index = open_paren
        while index < len(sql):
            char = sql[index]
            if char == "'":
                if (
                    in_string
                    and index + 1 < len(sql)
                    and sql[index + 1] == "'"
                ):
                    index += 2
                    continue
                in_string = not in_string
            elif not in_string:
                if char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                    if depth == 0:
                        close_paren = index
                        break
            index += 1
        assert close_paren is not None
        begin = sql.find("BEGIN", close_paren + 1)
        assert sql[close_paren + 1:begin].strip() == ""
        end = sql.find("END;", begin + len("BEGIN"))
        assert begin >= 0 and end >= 0
        blocks.append(
            {
                "start": start,
                "condition": sql[open_paren + 1:close_paren],
                "body": sql[begin + len("BEGIN"):end],
            }
        )
        cursor = end + len("END;")


def test_portal_resuelve_pk_con_servicio_sin_consultar_kpis(monkeypatch):
    resolver = Mock(return_value=UUID)
    forbidden_query = Mock(
        side_effect=AssertionError("No debe consultar KPIs para resolver unidad")
    )
    scope = _load_functions(INTEL, ["_unidad_pks_canonicas_portal"])
    monkeypatch.setitem(scope, "_resolver_unidad_pk_runtime", resolver)
    monkeypatch.setitem(scope, "execute_query", forbidden_query)

    assert scope["_unidad_pks_canonicas_portal"]("130° Mérida") == [UUID]
    resolver.assert_called_once_with("130° Mérida")
    forbidden_query.assert_not_called()


def test_detalle_where_traduce_uuid_a_codigo_legacy(monkeypatch):
    resolver_codigo = Mock(return_value=CODIGO)
    scope = _load_functions(
        INTEL,
        ["_unidad_codigo_filtro", "_detalle_where"],
    )
    monkeypatch.setitem(
        scope,
        "_resolver_unidad_codigo_runtime",
        resolver_codigo,
    )

    where, params = scope["_detalle_where"](
        UUID,
        "2026-07-01",
        "2026-07-17",
        alias="d",
    )

    resolver_codigo.assert_called_once_with(UUID)
    assert "d.unidad_negocio_id = %s" in where
    assert params == ("2026-07-01", "2026-07-17", CODIGO)
    assert UUID not in params


def test_ambientacion_envia_codigo_legacy_a_execute_query(monkeypatch):
    resolver_codigo = Mock(return_value=CODIGO)
    intel_scope = _load_functions(INTEL, ["_unidad_codigo_filtro"])
    monkeypatch.setitem(
        intel_scope,
        "_resolver_unidad_codigo_runtime",
        resolver_codigo,
    )

    execute_query = Mock(return_value=[])
    report_scope = _load_functions(
        REPORTEADOR,
        ["ambientacion"],
        {
            "_u": lambda _unidad: UUID,
            "_resolver_rango": lambda *_args: (
                "2026-07-01",
                "2026-07-17",
                None,
                None,
                "Julio 2026",
            ),
            "_unidad_codigo_filtro": intel_scope["_unidad_codigo_filtro"],
            "execute_query": execute_query,
            "_real_horario": lambda *_args: [],
            "_envelope": lambda disponible, **extra: {
                "disponible": disponible,
                **extra,
            },
        },
    )

    result = asyncio.run(
        report_scope["ambientacion"](
            unidad=UUID,
            periodo="mes",
            fecha_inicio="2026-07-01",
            fecha_fin="2026-07-17",
        )
    )

    resolver_codigo.assert_called_once_with(UUID)
    execute_query.assert_called_once()
    params = execute_query.call_args.args[1]
    assert params == ("2026-07-01", "2026-07-17", CODIGO)
    assert UUID not in params
    assert result["disponible"] is True


def test_validation_020_bloquea_historicos_antes_del_reporte():
    blocks = _if_exists_blocks(VALIDATION_020)
    report_position = VALIDATION_020.index(
        "COUNT_BIG(*) AS filas_historicas_activas"
    )

    expected = {
        "THROW 51111": ("ticket_promedio", "tickets_total"),
        "THROW 51112": ("pax_promedio", "pax_total"),
    }
    for throw, (ratio, denominator) in expected.items():
        matching = [block for block in blocks if throw in block["body"]]
        assert len(matching) == 1
        block = matching[0]
        assert block["start"] < report_position
        assert "FROM dbo.Comercial_KPIs_Diarios_v2" in block["condition"]
        assert "ISNULL(activo, 1) = 1" in block["condition"]
        assert "ISNULL(es_demo, 0) = 0" in block["condition"]
        assert f"{ratio} IS NULL" in block["condition"]
        assert f"ISNULL({denominator}, 0) > 0" in block["condition"]
        assert "ABS(" in block["condition"]


def _dashboard_aislado():
    """Ejecuta el contrato de la ruta sin inicializar conexiones de aplicación."""
    from datetime import date, datetime, timedelta
    from time import perf_counter

    fecha = date(2026, 7, 17)
    servicio = Mock()
    servicio.resumen_periodo_desglosado.return_value = {
        "acumulado_cerrado": {},
        "dia_actual": {"atomos": {"dias": 1, "ventas": 300, "pax": 3, "cheques": 2}},
        "total_incluyendo_dia": {"atomos": {"ventas": 300}},
    }
    servicio.resumen_periodo.return_value = {"atomos": {"ventas": 240}}
    scope = _load_functions(
        INTEL,
        ["get_dashboard_data", "_dashboard_sincrono", "_fecha_fin_exclusiva",
         "_resumen_periodo_canonico_portal", "_desglose_periodo_canonico_portal",
         "_unidad_pks_canonicas_portal", "_unidad_pk_filtro", "_periodo_rango",
         "_normalizar_resumen_kpi_portal", "_kpi_float", "_kpi_int", "_kpi_num",
         "_trend_pct", "_ventas_por_unidad_desde_resumen", "_label_rango_personalizado"],
        {"asyncio": asyncio, "perf_counter": perf_counter, "logger": Mock(),
         "datetime": datetime, "timedelta": timedelta, "date": date,
         "KPIsCanonicosService": servicio, "_DETALLE_TABLA": "detalle",
         "_MESES_ES": [""] * 13,
         "normalizar_unidad": Mock(return_value=CODIGO),
         "_resolver_unidad_pk_runtime": Mock(return_value=UUID),
         "_ultimo_dia_con_kpis": Mock(return_value=fecha)},
    )
    for parte in ("detalle_total", "horario", "top_productos", "casas", "familias", "clasificacion_nested"):
        scope["_real_" + parte] = Mock(return_value=15.0 if parte == "detalle_total" else [])
    return scope


def test_dashboard_dia_unidad_conserva_operacion_y_evita_detalle_vacio():
    import threading

    scope = _dashboard_aislado()
    hilos = []
    ancla = scope["_ultimo_dia_con_kpis"]

    def registrar_hilo(*args):
        hilos.append(threading.get_ident())
        return ancla.return_value

    ancla.side_effect = registrar_hilo
    resultado = asyncio.run(scope["get_dashboard_data"](UUID, "dia", None, None))
    ancla.assert_called_once_with(CODIGO, "dia")
    assert hilos[0] != threading.get_ident()
    kpi = scope["KPIsCanonicosService"]
    kpi.resumen_periodo_desglosado.assert_called_once_with("2026-07-17", "2026-07-18", [UUID])
    kpi.resumen_periodo.assert_called_once_with(
        "2026-07-16", "2026-07-17", [UUID], corte_dia_operativo="excluir"
    )
    assert resultado["ventas_dia_actual"]["kpis"]["ventas_totales"] == 300
    assert resultado["ventas_dia_actual"]["kpis"]["pax_total"] == 3
    assert resultado["ventas_dia_actual"]["kpis"]["cheques_total"] == 2
    assert resultado["kpis"]["ventas_totales"] == 0
    for nombre, lector in scope.items():
        if nombre.startswith("_real_"):
            lector.assert_not_called()


def test_dashboard_rango_cerrado_recupera_detalle_sin_consultar_tendencias():
    scope = _dashboard_aislado()
    kpi = scope["KPIsCanonicosService"]
    kpi.resumen_periodo_desglosado.return_value["dia_actual"] = {}
    resultado = asyncio.run(scope["get_dashboard_data"]("todas", None, "2026-07-10", "2026-07-16"))
    kpi.resumen_periodo_desglosado.assert_called_once_with("2026-07-10", "2026-07-17", None)
    kpi.resumen_periodo.assert_not_called()
    scope["_ultimo_dia_con_kpis"].assert_not_called()
    scope["_real_horario"].assert_called_once_with(None, "2026-07-10", "2026-07-16")
    assert resultado["_detalle_total"] == 15.0


def test_dashboard_unidad_invalida_no_devuelve_consolidado():
    scope = _dashboard_aislado()
    scope["normalizar_unidad"].return_value = None
    try:
        asyncio.run(scope["get_dashboard_data"]("invalida", "dia", None, None))
    except HTTPException as exc:
        assert exc.status_code == 400
    else:
        raise AssertionError("Se esperaba rechazo de la unidad")
    scope["_ultimo_dia_con_kpis"].assert_not_called()

    scope["normalizar_unidad"].return_value = "invalida"
    scope["_resolver_unidad_pk_runtime"].return_value = None
    try:
        asyncio.run(scope["get_dashboard_data"]("invalida", "dia", None, None))
    except HTTPException as exc:
        assert exc.status_code == 400
    else:
        raise AssertionError("Se esperaba rechazo de la unidad sin PK")
    scope["KPIsCanonicosService"].resumen_periodo_desglosado.assert_not_called()
    scope["_real_horario"].assert_not_called()


def test_dashboard_mes_compara_solo_cerrado_y_conserva_detalle_hasta_ayer():
    scope = _dashboard_aislado()
    desglose = scope["KPIsCanonicosService"].resumen_periodo_desglosado.return_value
    desglose["acumulado_cerrado"] = {"atomos": {"ventas": 360}}
    resultado = asyncio.run(scope["get_dashboard_data"](UUID, "mes", None, None))
    assert resultado["kpis_trends"]["ventas_totales"] == 50
    scope["_real_horario"].assert_called_once_with(CODIGO, "2026-07-01", "2026-07-16")


def test_dashboard_no_consulta_rangos_invalidos():
    scope = _dashboard_aislado()
    for inicio in ("2026-07-18", "2026-07-15texto"):
        try:
            asyncio.run(scope["get_dashboard_data"](UUID, None, inicio, "2026-07-17"))
        except HTTPException as exc:
            assert exc.status_code == 400
        else:
            raise AssertionError("Se esperaba rechazo del rango inválido")
    scope["KPIsCanonicosService"].resumen_periodo_desglosado.assert_not_called()
    scope["_real_horario"].assert_not_called()


def test_dashboard_falla_de_fuente_no_publica_ceros_ni_excepciones_internas():
    for fallo, estado in [(HTTPException(503, "Fuente no disponible"), 503),
                          (ValueError("mensaje interno"), 500)]:
        scope = _dashboard_aislado()
        scope["KPIsCanonicosService"].resumen_periodo_desglosado.side_effect = fallo
        try:
            asyncio.run(scope["get_dashboard_data"](UUID, "dia", None, None))
        except HTTPException as exc:
            assert exc.status_code == estado
            assert "mensaje interno" not in str(exc.detail)
        else:
            raise AssertionError("Una falla debe interrumpir el cálculo")
