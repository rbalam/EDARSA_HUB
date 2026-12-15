"""Contrato sellado de inventario canonico BOS G3; sin escrituras SQL."""
import pytest

from modules.worker_ingress import semantic_capabilities as sem

CODE = "BOS_MODULE_NAVIGATION_CATALOG_V1"
DOMAINS = {"BOS_ARCHITECTURE", "ARQUITECTURA", "BOS_CERTIFICATION", "WORKER_CONTROL_PLANE"}


def test_bos_navigation_catalog_is_sealed_and_readonly():
    profile = sem.sql_readonly_profiles()[CODE]
    assert profile.source == "EDARSAHUB"
    assert profile.login_policy == "HRLectura"
    assert profile.read_only is True
    assert set(profile.bounded_contexts) == DOMAINS
    by_name = {query["name"]: query["sql"] for query in profile.queries}
    assert len(profile.queries) == len(by_name) == 4
    assert "DB_NAME()" in by_name["bos_catalog_identity"]
    assert "FROM dbo.Sistema_Modulos" in by_name["bos_modules"]
    assert "FROM dbo.Sistema_ModulosMenus" in by_name["bos_module_menus"]
    assert "MenuPadreID AS parent_menu_id" in by_name["bos_module_menus"]
    assert "COUNT_BIG(*) OVER() AS total_rows" in by_name["bos_modules"]
    assert "COUNT_BIG(*) OVER() AS total_rows" in by_name["bos_module_menus"]
    assert "orphan_menu_total" in by_name["bos_catalog_totals"]
    for query in profile.queries:
        sql = query["sql"].upper()
        assert sql.startswith("SELECT ")
        for forbidden in ("SELECT *", "USUARIO_", "PASSWORD", "INSERT INTO", "UPDATE ", "DELETE FROM", "DROP TABLE", "ALTER TABLE", "EXEC(", "NOLOCK"):
            assert forbidden not in sql


@pytest.mark.parametrize("domain", sorted(DOMAINS))
def test_bos_navigation_catalog_uses_canonical_empty_actions(domain):
    plan = sem._sql_readonly_profile_audit_builder({
        "bounded_context": domain,
        "constraints": {"profile_code": CODE},
    })
    assert plan["actions"] == []
    assert len(plan["checks"]) == 1
    check = plan["checks"][0]
    assert check["type"] == "sql_readonly_audit"
    assert check["source"] == "EDARSAHUB"
    assert check["profile_code"] == CODE


def test_bos_navigation_catalog_rejects_outside_domains_and_arbitrary_sql():
    with pytest.raises(sem.SemanticCapabilityError):
        sem._sql_readonly_profile_audit_builder({
            "bounded_context": "COMERCIAL_POS",
            "constraints": {"profile_code": CODE},
        })
    with pytest.raises(sem.SemanticCapabilityError):
        sem._sql_readonly_profile_audit_builder({
            "bounded_context": "BOS_ARCHITECTURE",
            "constraints": {"profile_code": CODE, "sql": "SELECT 1"},
        })
