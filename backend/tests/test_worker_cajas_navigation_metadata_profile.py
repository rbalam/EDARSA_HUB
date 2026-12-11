"""Sealed exact-route navigation lookup, without SQL execution or permissions."""
import pytest

from modules.worker_ingress import semantic_capabilities as sem

PROFILE = "CAJAS_INCIDENCIAS_NAVIGATION_METADATA"


def test_profile_is_exact_readonly_catalog_metadata():
    profile = sem.sql_readonly_profiles()[PROFILE]
    assert profile.bounded_contexts == ("ARQ_COMMITS", "COMERCIAL_POS")
    assert profile.source == "EDARSAHUB"
    assert profile.login_policy == "HRLectura"
    assert profile.read_only is True
    identity, route = profile.queries
    assert identity["name"] == "cajas_navigation_identity"
    assert route["name"] == "cajas_navigation_exact_route"
    assert "HAS_PERMS_BY_NAME" in identity["sql"]
    sql = route["sql"]
    assert "WHERE m.Ruta='/comercial/cajas/incidencias'" in sql
    assert "FROM dbo.Sistema_ModulosMenus m" in sql
    assert "LEFT JOIN dbo.Sistema_Modulos mo ON mo.ModuloID=m.ModuloID" in sql
    assert "COUNT_BIG(*) AS total_rows" in sql
    assert "LEFT JOIN target_menu t ON 1=1" in sql
    assert "SELECT *" not in sql.upper()
    assert "dbo.Usuario_" not in sql
    assert "dbo.Finanzas_" not in sql
    for query in profile.queries:
        assert sem._validate_readonly_sql_query(query) == query


@pytest.mark.parametrize("domain", ["ARQ_COMMITS", "COMERCIAL_POS"])
def test_builder_uses_sealed_profile_without_actions(domain):
    plan = sem._sql_readonly_profile_audit_builder({
        "bounded_context": domain,
        "mode": "READ_ONLY_SQL",
        "constraints": {"profile_code": PROFILE},
    })
    assert plan["actions"] == []
    assert plan["checks"] == [{
        "type": "sql_readonly_audit",
        "source": "EDARSAHUB",
        "profile_code": PROFILE,
        "queries": list(sem.sql_readonly_profiles()[PROFILE].queries),
    }]


@pytest.mark.parametrize("domain", ["IA_ASSISTANT", "RH", "WORKER_CONTROL_PLANE"])
def test_other_domains_are_denied(domain):
    with pytest.raises(sem.SemanticCapabilityError, match="SEMANTIC_SQL_PROFILE_DOMAIN_FORBIDDEN"):
        sem._sql_readonly_profile_audit_builder({
            "bounded_context": domain,
            "constraints": {"profile_code": PROFILE},
        })


@pytest.mark.parametrize("extra", [{"sql": "SELECT 1"}, {"route": "/other"}])
def test_callers_cannot_override_sql_or_route(extra):
    with pytest.raises(sem.SemanticCapabilityError, match="SEMANTIC_CONSTRAINTS_UNSUPPORTED"):
        sem._sql_readonly_profile_audit_builder({
            "bounded_context": "COMERCIAL_POS",
            "constraints": {"profile_code": PROFILE, **extra},
        })
