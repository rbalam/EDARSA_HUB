"""Hermetic contract tests for the sealed Toast/commercial SQL metadata profile."""
from modules.worker_ingress import semantic_capabilities as sem


PROFILE = "TOAST_SALES_SCHEMA_METADATA"
TARGETS = {
    "Sync_Sales",
    "Comercial_KPIs_Diarios_v2",
    "Unidades_Negocio",
    "Sistema_IdentificadoresExternos",
    "Servidores_Conexiones",
}


def test_toast_sales_profile_is_scoped_and_readonly():
    profile = sem.sql_readonly_profiles()[PROFILE]
    assert profile.read_only is True
    assert profile.source == "EDARSAHUB"
    assert profile.login_policy == "HRLectura"
    assert set(profile.bounded_contexts) == {
        "INTEGRATIONS_TOAST", "COMERCIAL_ANALYTICS", "WORKER_CONTROL_PLANE"
    }
    assert len(profile.queries) == 5


def test_toast_sales_profile_has_fixed_metadata_only_queries():
    profile = sem.sql_readonly_profiles()[PROFILE]
    names = {query["name"] for query in profile.queries}
    assert names == {
        "toast_sales_metadata_identity",
        "toast_sales_metadata_visibility",
        "toast_sales_metadata_columns",
        "toast_sales_metadata_indexes",
        "toast_sales_metadata_relationships",
    }
    all_sql = "\n".join(query["sql"] for query in profile.queries)
    for table in TARGETS:
        assert table in all_sql
    assert "SELECT *" not in all_sql.upper()
    assert "INSERT " not in all_sql.upper()
    assert "UPDATE " not in all_sql.upper()
    assert "DELETE " not in all_sql.upper()
    assert "ALTER " not in all_sql.upper()
    assert "CREATE " not in all_sql.upper()
    for query in profile.queries:
        assert sem._validate_readonly_sql_query(query) == query
