"""Contrato del perfil comercial sellado; no importa runtime ni conecta SQL."""
import ast
import re
from pathlib import Path

_SOURCE = Path(__file__).resolve().parents[1] / "modules/worker_ingress/semantic_capabilities.py"
_PROFILE = "COMERCIAL_KPI_CLOSED_SAMPLE_PARITY"


def _profile():
    matches = []
    for node in ast.parse(_SOURCE.read_text(encoding="utf-8")).body:
        if not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call):
            continue
        call = node.value
        if not isinstance(call.func, ast.Name) or call.func.id != "register_sql_readonly_profile" or len(call.args) != 1:
            continue
        inner = call.args[0]
        if not isinstance(inner, ast.Call):
            continue
        fields = {kw.arg: kw.value for kw in inner.keywords}
        if isinstance(fields.get("profile_code"), ast.Constant) and fields["profile_code"].value == _PROFILE:
            matches.append(fields)
    assert len(matches) == 1
    return {key: ast.literal_eval(value) for key, value in matches[0].items()}


def test_comercial_profile_is_sealed_and_select_only():
    profile = _profile()
    assert profile["bounded_contexts"] == ("COMERCIAL_ANALYTICS",)
    assert profile["source"] == "EDARSAHUB"
    assert profile["login_policy"] == "HRLectura"
    assert profile["read_only"] is True
    queries = profile["queries"]
    assert len(queries) == 5
    assert {q["name"] for q in queries} == {"comercial_kpi_identity", "comercial_kpi_visibility", "comercial_kpi_metric_definitions", "comercial_kpi_metric_aliases", "comercial_kpi_closed_sample"}
    for q in queries:
        sql = q["sql"]
        assert len(sql) <= 4000
        assert sql.startswith(("SELECT ", "WITH "))
        assert not any(token in sql for token in (";", "--", "/*", "*/"))
        assert not re.search(r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|MERGE|EXEC|EXECUTE|GRANT|REVOKE|DENY|INTO|OPENROWSET|OPENDATASOURCE)\b", sql, re.I)
        assert not re.search(r"\b(?:GETDATE|SYSDATETIME|GETUTCDATE)\s*\(", sql, re.I)
        assert not re.search(r"'\d{4}-\d{2}-\d{2}'", sql)
        if q["name"] != "comercial_kpi_identity":
            assert "COUNT(*) OVER() AS total_rows" in sql
        for ref in re.findall(r"\b(?:FROM|JOIN)\s+([A-Za-z_][\w.]*)", sql, re.I):
            assert ref in {"sys.objects","targets","vigente","muestras","base_agg","runtime_agg","dbo.Comercial_KPIs_Diarios_v2","dbo.vw_Comercial_KPIs_Diarios_v2_Runtime","dbo.Comercial_Ventas_Dia_Abiertas_v2","dbo.Comercial_Metricas_Canonicas","dbo.Comercial_Metricas_Sinonimos"}


def test_sample_uses_same_unit_operational_date_and_preserves_missing_values():
    queries = {q["name"]: q["sql"] for q in _profile()["queries"]}
    sql = queries["comercial_kpi_closed_sample"]
    assert "MAX(CAST(fecha_operacion AS date)) AS fecha_vigente" in sql
    assert "k.fecha_operacion<v.fecha_vigente" in sql
    assert "LEFT JOIN dbo.Comercial_KPIs_Diarios_v2 k" in sql
    assert sql.count("k.unidad_negocio_pk=m.unidad_negocio_pk AND k.unidad_negocio_id=m.unidad_negocio_id") == 2
    assert sql.count("k.fecha_operacion>=m.fecha_operacion AND k.fecha_operacion<DATEADD(day,1,m.fecha_operacion)") == 2
    assert sql.count("ISNULL(k.activo,1)=1 AND ISNULL(k.es_demo,0)=0") == 2
    assert "LEFT JOIN runtime_agg r" in sql
    assert "LEFT JOIN base_agg b" in sql
    assert "b.filas_atomos_nulos AS base_filas_atomos_nulos" in sql
    assert "r.filas_atomos_nulos AS runtime_filas_atomos_nulos" in sql
    for field in ("ventas_total", "propinas_total", "tickets_total", "pax_total"):
        assert sql.count("SUM(k." + field + ")") == 2
        assert "SUM(ISNULL(k." + field not in sql
    assert "WHERE activo=1" in queries["comercial_kpi_metric_definitions"]
    assert "WHERE activo=1" in queries["comercial_kpi_metric_aliases"]
