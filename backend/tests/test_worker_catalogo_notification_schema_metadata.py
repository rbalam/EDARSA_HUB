"""Sealed H2 notification schema profile; no database connection or SQL execution.

These tests cover the canonical builder and the security properties of its fixed
metadata SQL. Physical schema, permissions and result truncation remain evidence
to obtain through the canonical Worker after integration of this profile.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
for path in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "tools" / "mirror_sync"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from modules.integrations_runtime.read_only_sql import validate_readonly_sql
from modules.worker_ingress import semantic_capabilities as sem_caps
from modules.worker_ingress import service


PROFILE_CODE = "CATALOGO_NOTIFICATION_SCHEMA_METADATA"
CONTEXT = "CATALOGO_AMPLIADO_NOTIFICATIONS"
CAPABILITY = "SQL_READONLY_PROFILE_AUDIT"
TEST_USER = {"id": "1", "email": "test-admin@example.invalid", "role": "SuperAdministrador"}
EXPECTED_TABLES = {
    "Operativo_Notificaciones_Queue",
    "Operativo_Notificaciones_Log",
    "Sistema_NotificacionesConfig",
    "Gobierno_AlertaEvento",
    "Gobierno_AlertaRegla",
    "Gobierno_DocumentoVersion",
    "Gobierno_Documento",
    "Gobierno_PersonaEmpresaRol",
    "Usuario_Catalogo",
    "Usuario_PortalConfiguracion",
}
EXPECTED_SECTIONS = {
    "identity", "object_visibility", "columns", "indexes", "foreign_keys",
    "check_constraints", "default_constraints", "triggers",
}
ALLOWED_METADATA_SOURCES = {
    "target_tables", "sys.schemas", "sys.tables", "sys.columns", "sys.types",
    "sys.indexes", "sys.index_columns", "sys.foreign_keys",
    "sys.foreign_key_columns", "sys.check_constraints",
    "sys.default_constraints", "sys.triggers",
}


def _request(**changes):
    request = {
        "objective": "Verificar metadatos de notificaciones y alcance empresarial sin datos de negocio.",
        "bounded_context": CONTEXT,
        "capability": CAPABILITY,
        "mode": "READ_ONLY_SQL",
        "constraints": {"profile_code": PROFILE_CODE},
    }
    request.update(changes)
    return request


def _build(**changes):
    return service.build_semantic_job(_request(**changes), current_user=TEST_USER)


def _without_literals(sql):
    """Retain SQL identifiers while excluding permission names in string literals."""
    return re.sub(r"'(?:''|[^'])*'", "''", sql).replace("[", "").replace("]", "")


def _scope_and_select(sql):
    """Separate the closed target CTE from its outer metadata projection."""
    parts = re.split(r"\)\s+(?=SELECT\b)", sql, maxsplit=1, flags=re.IGNORECASE)
    assert len(parts) == 2, "Each multirow query must retain the fixed target-table CTE"
    return parts


@pytest.fixture
def profile():
    return sem_caps.sql_readonly_profiles()[PROFILE_CODE]


@pytest.fixture
def queries(profile):
    return {
        query["name"].removeprefix("catalogo_notification_"): query["sql"]
        for query in profile.queries
    }


def test_profile_is_readonly_and_owned_only_by_notification_context(profile):
    assert profile.profile_code == PROFILE_CODE
    assert profile.bounded_contexts == (CONTEXT,)
    assert profile.source == "EDARSAHUB"
    assert profile.login_policy == "HRLectura"
    assert profile.read_only is True
    assert sem_caps.resolve_capability(CAPABILITY).modes == ("READ_ONLY_SQL",)


def test_canonical_builder_emits_sealed_readonly_job(profile):
    job = _build()
    assert job["schema"] == "edarsahub.worker-job.v2"
    assert job["mode"] == "READ_ONLY_SQL"
    assert job["production_allowed"] is False
    assert job["actions"] == []
    assert len(job["checks"]) == 1
    check = job["checks"][0]
    assert check["type"] == "sql_readonly_audit"
    assert check["source"] == "EDARSAHUB"
    assert check["profile_code"] == PROFILE_CODE
    assert check["queries"] == list(profile.queries)
    assert job["scheduling"]["bounded_context"] == CONTEXT
    assert job["scheduling"]["conflict_domains"] == [CONTEXT]
    assert job["scheduling"]["max_parallelism"] == 1
    assert job["scheduling"]["resource_claims"] == []


@pytest.mark.parametrize("context", [
    "WORKER_CONTROL_PLANE", "CATALOGO_AMPLIADO", "CONEXIONES_COMUNICACIONES",
    "SEC_RBAC", "COA", "OTHER_DOMAIN",
])
def test_builder_rejects_other_domains(context):
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_SQL_PROFILE_DOMAIN_FORBIDDEN"):
        _build(bounded_context=context)


@pytest.mark.parametrize("mode", ["READ_ONLY", "MUTATION"])
def test_builder_rejects_modes_outside_readonly_sql(mode):
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_CAPABILITY_MODE_MISMATCH"):
        _build(mode=mode)


@pytest.mark.parametrize(("key", "value"), [
    ("sql", "SELECT email FROM dbo.Usuario_Catalogo"),
    ("queries", [{"name": "caller_query", "sql": "SELECT 1 AS caller_value"}]),
    ("source", "SERVER"),
    ("login", "HRAdministrador"),
    ("login_policy", "dbo"),
    ("tables", ["dbo.Usuario_Catalogo"]),
    ("bounded_context", "WORKER_CONTROL_PLANE"),
    ("read_only", False),
    ("production_allowed", True),
    ("max_rows", 100000),
    ("actions", [{"type": "sql_execute"}]),
])
def test_builder_rejects_caller_sql_and_scope_overrides(key, value):
    constraints = {"profile_code": PROFILE_CODE, key: value}
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_CONSTRAINTS_UNSUPPORTED"):
        _build(constraints=constraints)


@pytest.mark.parametrize("code", [None, "", "MISSING_PROFILE", "PROFILE;DROP"])
def test_builder_rejects_invalid_or_unknown_profiles(code):
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_SQL_PROFILE_(INVALID|UNKNOWN)"):
        _build(constraints={"profile_code": code})


def test_builder_results_cannot_mutate_the_registered_sql(profile):
    original = [dict(query) for query in profile.queries]
    expanded = _build()
    expanded["checks"][0]["queries"][0]["sql"] = "SELECT email FROM dbo.Usuario_Catalogo"
    expanded["checks"][0]["queries"].append({"name": "caller_query", "sql": "SELECT 1 AS n"})
    expanded["checks"][0]["source"] = "SERVER"
    fresh = _build()["checks"][0]
    assert fresh["queries"] == original
    assert fresh["source"] == "EDARSAHUB"
    assert list(profile.queries) == original


def test_profile_queries_fit_registry_limits_and_runtime_safety_validator(profile, queries):
    assert set(queries) == EXPECTED_SECTIONS
    assert 1 <= len(profile.queries) <= 10
    assert len({query["name"] for query in profile.queries}) == len(profile.queries)
    for query in profile.queries:
        assert len(query["sql"].encode("utf-8")) <= 4000
        assert sem_caps._validate_readonly_sql_query(query) == query
        assert validate_readonly_sql(query["sql"]) == query["sql"]


def test_queries_read_only_metadata_and_never_project_business_values(queries):
    for sql in queries.values():
        identifiers = _without_literals(sql)
        sources = set(re.findall(r"\b(?:FROM|JOIN)\s+([\w.]+)", identifiers, re.IGNORECASE))
        assert {source.lower() for source in sources} <= ALLOWED_METADATA_SOURCES
        assert not re.search(r"\b(?:FROM|JOIN)\s+(?:\w+\.)?dbo\.", identifiers, re.IGNORECASE)
        assert not re.search(
            r"\b(?:definition|filter_definition|object_definition|sql_modules|"
            r"sql_expression_dependencies|openquery|openrowset|opendatasource)\b",
            identifiers, re.IGNORECASE,
        )
        assert not re.search(
            r"\b(?:email|correo|telefono|password|password_hash|secret|credentials|"
            r"api_key|access_token|refresh_token|payload|payloadjson|"
            r"payloadrenderizado|destinatariosjson)\b",
            identifiers, re.IGNORECASE,
        )
        # COUNT(*) is an aggregate, whereas a projection wildcard could expose
        # future sensitive columns added to a source catalog or business table.
        without_count = re.sub(r"\bCOUNT\s*\(\s*\*\s*\)", "COUNT(1)", identifiers, flags=re.IGNORECASE)
        assert "*" not in without_count


def test_every_metadata_query_uses_exact_closed_dbo_target_set(queries):
    for section, sql in queries.items():
        if section == "identity":
            assert not re.search(r"\b(?:FROM|JOIN)\b", _without_literals(sql), re.IGNORECASE)
            continue
        scope, projection = _scope_and_select(sql)
        values = re.search(
            r"\bVALUES\s+(.*?)\)\s+AS\s+(\w+)\s*\(\s*table_name\s*\)",
            scope, re.IGNORECASE,
        )
        assert values, "Target tables must be literal values, not a caller selector"
        tables = re.findall(r"'([^']+)'", values.group(1))
        assert len(tables) == len(EXPECTED_TABLES)
        assert set(tables) == EXPECTED_TABLES
        assert re.search(r"\b\w+\.name\s*=\s*'dbo'", scope, re.IGNORECASE)
        assert not re.search(r"\b(?:WHERE|HAVING|UNION|EXCEPT|INTERSECT)\b", scope, re.IGNORECASE)
        table_alias = re.search(r"\bJOIN\s+sys\.tables\s+(\w+)\b", scope, re.IGNORECASE)
        assert table_alias
        assert re.search(
            rf"\b{re.escape(table_alias.group(1))}\.name\s*=\s*"
            rf"{re.escape(values.group(2))}\.table_name\b", scope, re.IGNORECASE,
        )
        assert re.search(r"\bFROM\s+target_tables\b", projection, re.IGNORECASE)
        assert not re.search(r"\b(?:UNION|EXCEPT|INTERSECT)\b", projection, re.IGNORECASE)


def test_visibility_keeps_missing_targets_and_does_not_claim_absence(queries):
    scope, projection = _scope_and_select(queries["object_visibility"])
    for catalog in ("schemas", "tables"):
        assert re.search(rf"\bLEFT\s+(?:OUTER\s+)?JOIN\s+sys\.{catalog}\b", scope, re.IGNORECASE)
    assert re.search(r"\bFROM\s+target_tables\b", projection, re.IGNORECASE)
    assert not re.search(r"\b(?:WHERE|HAVING|JOIN|DISTINCT|UNION|EXCEPT|INTERSECT)\b", projection, re.IGNORECASE)
    assert re.search(
        r"\bCASE\s+WHEN\s+(?:\w+\.)?object_id\s+IS\s+NULL\s+"
        r"THEN\s+'NOT_VISIBLE_OR_ABSENT'\s+ELSE\s+'VISIBLE'\s+END\s+AS\s+metadata_status\b",
        projection, re.IGNORECASE,
    )
    assert not re.search(r"'(?:ABSENT|MISSING|NOT_FOUND)'", projection, re.IGNORECASE)
    for section in ("identity", "object_visibility"):
        assert "HAS_PERMS_BY_NAME(" in queries[section].upper()
        assert not re.search(r"\b(?:COALESCE|ISNULL)\s*\(", queries[section], re.IGNORECASE)
    assert "can_view_database_metadata" in queries["identity"]
    assert "can_view_object_metadata" in projection
    assert "can_select_object" in projection


def test_multirow_metadata_reports_total_count_and_deterministic_order(queries):
    for section, sql in queries.items():
        if section != "identity":
            _, projection = _scope_and_select(sql)
            assert re.search(r"\bCOUNT\s*\(\s*\*\s*\)\s+OVER\s*\(\s*\)\s+AS\s+total_rows\b", projection, re.IGNORECASE)
            assert re.search(r"\bORDER\s+BY\b", projection, re.IGNORECASE)
            assert not re.search(r"\b(?:TOP|OFFSET|FETCH)\b", projection, re.IGNORECASE)


@pytest.mark.parametrize(("section", "required_fields"), [
    ("columns", {"is_nullable", "is_identity", "is_computed", "default_object_id"}),
    ("indexes", {"is_unique", "is_primary_key", "is_unique_constraint", "is_disabled",
                 "is_hypothetical", "has_filter", "key_ordinal", "is_included_column"}),
    ("foreign_keys", {"constraint_column_id", "referenced_schema", "referenced_table",
                      "referenced_column", "is_disabled", "is_not_trusted",
                      "delete_referential_action_desc", "update_referential_action_desc"}),
    ("check_constraints", {"is_disabled", "is_not_trusted", "is_not_for_replication"}),
    ("default_constraints", {"parent_column_id", "is_system_named"}),
    ("triggers", {"is_disabled", "is_instead_of_trigger", "is_not_for_replication"}),
])
def test_schema_flags_needed_to_assess_h2_are_retained(queries, section, required_fields):
    _, projection = _scope_and_select(queries[section])
    identifiers = set(re.findall(r"\b[a-z_][a-z_0-9]*\b", _without_literals(projection).lower()))
    assert required_fields <= identifiers


def test_catalog_publishes_profile_context_and_its_actual_query_count(profile):
    catalog = {item["code"]: item for item in sem_caps.capability_catalog()}
    capability = catalog[CAPABILITY]
    assert capability["modes"] == ["READ_ONLY_SQL"]
    assert capability["allowed_constraints"] == ["profile_code"]
    assert capability["allowed_path_roots"] == []
    assert capability["limits"]["arbitrary_sql_forbidden"] is True
    assert PROFILE_CODE in capability["ownership"]["registered_sql_readonly_profiles"]
    metadata = capability["ownership"]["sql_readonly_profiles"][PROFILE_CODE]
    assert metadata["bounded_contexts"] == [CONTEXT]
    assert metadata["source"] == "EDARSAHUB"
    assert metadata["login_policy"] == "HRLectura"
    assert metadata["query_count"] == len(profile.queries)
