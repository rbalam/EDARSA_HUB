"""Cavas sealed metadata profile contract; no database connections."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "backend", ROOT / "tools" / "mirror_sync"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from modules.worker_ingress import semantic_capabilities as caps
from modules.worker_ingress import service
from modules.integrations_runtime.read_only_sql import validate_readonly_sql

CODE = "CAVA_SOCIOS_INVESTIGACION_SCHEMA_METADATA"
CAP = "SQL_READONLY_PROFILE_AUDIT"
CONTEXT = "CAVA_SOCIOS"
USER = {"id": "1", "email": "test-admin@example.invalid", "role": "SuperAdministrador"}
TABLES = ["CavaSocios_Socios","CavaSocios_Botellas","CavaSocios_Movimientos","CavaSocios_Cargos","CavaSocios_Configuracion","CavaSocios_AuditoriaCiega","CavaSocios_InvestigacionVinculos","Usuario_Autorizaciones","Usuario_AutorizacionesDetalle","Sistema_Tareas","Operativo_Notificaciones_Queue","Usuario_Catalogo","Unidades_Negocio","Sistema_Empresas","Sistema_Sucursales"]
SECTIONS = ["identity","object_visibility","columns","indexes","foreign_keys","check_constraints","default_constraints","triggers","dependencies"]
SOURCES = {"target_names", "target_tables", "sys.tables", "sys.schemas",
           "sys.columns", "sys.types", "sys.indexes", "sys.index_columns",
           "sys.foreign_keys", "sys.foreign_key_columns", "sys.check_constraints",
           "sys.default_constraints", "sys.triggers", "sys.sql_expression_dependencies",
           "sys.objects"}

def _build(**changes):
    request = {"objective": "Verify Cavas metadata without business data.",
               "bounded_context": CONTEXT, "mode": "READ_ONLY_SQL",
               "capability": CAP, "constraints": {"profile_code": CODE}}
    request.update(changes)
    return service.build_semantic_job(request, current_user=USER)

def test_profile_is_sealed_and_builder_is_readonly():
    p = caps.sql_readonly_profiles()[CODE]
    assert p.bounded_contexts == (CONTEXT,)
    assert p.source == "EDARSAHUB" and p.login_policy == "HRLectura"
    assert p.read_only is True
    job = _build()
    assert job["mode"] == "READ_ONLY_SQL" and job["production_allowed"] is False
    assert job["actions"] == []
    assert len(job["checks"]) == 1
    check = job["checks"][0]
    assert check["type"] == "sql_readonly_audit"
    assert check["profile_code"] == CODE and check["queries"] == list(p.queries)
    assert job["scheduling"]["bounded_context"] == CONTEXT

@pytest.mark.parametrize("context", ["WORKER_CONTROL_PLANE", "RH", "COMERCIAL_POS", "OTHER_DOMAIN"])
def test_other_domains_rejected(context):
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_SQL_PROFILE_DOMAIN_FORBIDDEN"):
        _build(bounded_context=context)

@pytest.mark.parametrize("mode", ["READ_ONLY", "MUTATION"])
def test_other_modes_rejected(mode):
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_CAPABILITY_MODE_MISMATCH"):
        _build(mode=mode)

@pytest.mark.parametrize("key,value", [("sql","SELECT email FROM dbo.Usuario_Catalogo"),
    ("queries", []), ("login_policy","dbo"), ("source","SERVER"), ("production_allowed",True)])
def test_caller_overrides_rejected(key, value):
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_CONSTRAINTS_UNSUPPORTED"):
        _build(constraints={"profile_code": CODE, key: value})

def test_queries_only_metadata_no_business_rows_or_definitions():
    p = caps.sql_readonly_profiles()[CODE]
    queries = {q["name"].removeprefix("cava_investigacion_"): q["sql"] for q in p.queries}
    assert set(queries) == set(SECTIONS)
    for item in p.queries:
        sql = item["sql"]
        assert caps._validate_readonly_sql_query(item) == item
        assert validate_readonly_sql(sql) == sql
        identifiers = re.sub(r"'(?:''|[^'])*'", "''", sql)
        sources = set(re.findall(r"\b(?:FROM|JOIN)\s+([\w.]+)", identifiers, re.I))
        assert {s.lower() for s in sources} <= SOURCES
        assert not re.search(r"\b(?:definition|filter_definition|object_definition|sql_modules|openquery|openrowset|opendatasource)\b", identifiers, re.I)
        assert "*" not in re.sub(r"COUNT\s*\(\s*\*\s*\)", "COUNT(1)", identifiers, flags=re.I)
        if item["name"] != "cava_investigacion_identity":
            assert "COUNT(*) OVER() AS total_rows" in sql
            assert "ORDER BY" in sql
            for name in TABLES:
                assert "'" + name + "'" in sql
            assert "s.name='dbo'" in sql
    v = queries["object_visibility"]
    assert "NOT_VISIBLE_OR_ABSENT" in v and "LEFT JOIN sys.tables" in v
    assert "can_view_object_metadata" in v and "can_view_database_metadata" in queries["identity"]
    assert "fk.parent_object_id OR t.object_id=fk.referenced_object_id" in queries["foreign_keys"]
    assert len(p.queries) == 9  # Preserve the canonical sealed profile query budget.
    focus_names = "'CavaSocios_AuditoriaCiega','CavaSocios_InvestigacionVinculos'"
    for section in ("object_visibility", "columns", "indexes", "foreign_keys"):
        sql = queries[section]
        assert "AS focus_group," in sql and "AS focus_group_total_rows," in sql
        order = sql.split("ORDER BY ", 1)[1]
        assert order.startswith("CASE WHEN ") and focus_names in order
        assert "THEN 0 ELSE 1 END," in order
    fk = queries["foreign_keys"]
    assert "ps.name='dbo' AND pt.name IN (" + focus_names + ")" in fk
    assert "rs.name='dbo' AND rt.name IN (" + focus_names + ")" in fk

def test_catalog_exposes_profile_only_for_cavas():
    info = {x["code"]: x for x in caps.capability_catalog()}[CAP]["ownership"]["sql_readonly_profiles"][CODE]
    assert info["bounded_contexts"] == [CONTEXT]
    assert info["login_policy"] == "HRLectura"
    assert info["query_count"] == len(SECTIONS)
