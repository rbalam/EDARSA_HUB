"""SEC_RBAC remote-access SQL audit profile contract; no SQL execution."""
from tools.mirror_sync import readonly_audit_profiles as audits

PROFILE = "sec_rbac_remote_access_migration_state_v1"


def test_remote_migration_audit_profile_is_registered_and_fixed():
    assert audits.is_allowed_readonly_audit_profile(PROFILE)
    checks = audits.build_readonly_audit_checks(PROFILE)
    assert len(checks) == 1
    assert checks[0]["type"] == "sql_readonly_audit"
    queries = checks[0]["queries"]
    names = {query["name"] for query in queries}
    assert names == {
        "sec_rbac_remote_migration_identity", "sec_rbac_remote_tables",
        "sec_rbac_remote_columns", "sec_rbac_remote_keys",
        "sec_rbac_remote_foreign_keys", "sec_rbac_remote_existing_module",
        "sec_rbac_remote_reusable_actions", "sec_rbac_remote_existing_grants_aggregate",
    }
    for query in queries:
        sql = query["sql"].upper()
        assert sql.startswith("SELECT ")
        assert "USUARIO_CATALOGO" not in sql
        assert "USUARIO_ROLESASIGNACION" not in sql
    aggregate = next(q["sql"] for q in queries if q["name"] == "sec_rbac_remote_existing_grants_aggregate")
    assert "COUNT_BIG(*)" in aggregate
