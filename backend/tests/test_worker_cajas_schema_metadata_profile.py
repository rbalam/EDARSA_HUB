from modules.worker_ingress import semantic_capabilities as sem
import pytest


def test_cajas_profile_metadata_only():
    p = sem.sql_readonly_profiles()["CAJAS_INCIDENCIAS_SCHEMA_METADATA"]
    assert p.bounded_contexts == ("COMERCIAL_POS",)
    assert p.source == "EDARSAHUB" and p.login_policy == "HRLectura" and p.read_only
    assert len(p.queries) == 9
    discovery = {q["name"] for q in p.queries if q["name"].startswith("cajas_expedientes_")}
    assert discovery == {"cajas_expedientes_tables", "cajas_expedientes_columns", "cajas_expedientes_indexes", "cajas_expedientes_relationships"}
    for q in p.queries:
        assert q["sql"].startswith("SELECT ")
        assert "FROM dbo." not in q["sql"]
        if q["name"] != "cajas_identity":
            assert "FROM sys.tables" in q["sql"]
            if q["name"].startswith("cajas_expedientes_"):
                assert "t.name LIKE" in q["sql"]
            else:
                for name in ["Finanzas_CortesCaja","Finanzas_CuadresZ","Usuario_Autorizaciones","Sistema_Tareas","Operativo_Notificaciones_Queue"]:
                    assert name in q["sql"]


def test_cajas_profile_rejects_other_domain_and_arbitrary_sql():
    request = {"bounded_context": "RH", "constraints": {"profile_code": "CAJAS_INCIDENCIAS_SCHEMA_METADATA"}}
    with pytest.raises(sem.SemanticCapabilityError):
        sem._sql_readonly_profile_audit_builder(request)
    request["bounded_context"] = "COMERCIAL_POS"
    request["constraints"]["sql"] = "SELECT 1"
    with pytest.raises(sem.SemanticCapabilityError):
        sem._sql_readonly_profile_audit_builder(request)


def test_rh_integridad_profile_metadata_only():
    p = sem.sql_readonly_profiles()["RH_INTEGRIDAD_DENUNCIAS_SCHEMA_METADATA"]
    assert p.bounded_contexts == ("RH",)
    assert p.source == "EDARSAHUB" and p.login_policy == "HRLectura" and p.read_only
    assert {q["name"] for q in p.queries} == {
        "rh_integridad_tables", "rh_integridad_columns", "rh_integridad_relationships",
        "rh_integridad_identity", "rh_integridad_key_constraints", "rh_integridad_indexes",
    }
    assert len(p.queries) == 6
    for query in p.queries:
        sql = query["sql"]
        assert sql.startswith("SELECT ")
        assert not any(fragment in sql for fragment in ("RH_Incidencias_Nomina WHERE", "SELECT *", "FROM dbo.", "JOIN dbo."))
        if query["name"] == "rh_integridad_identity":
            assert sql == "SELECT DB_NAME() AS database_name,SUSER_SNAME() AS login_name,USER_NAME() AS database_user"
        elif query["name"] == "rh_integridad_key_constraints":
            assert "FROM sys.key_constraints" in sql and "JOIN sys.tables" in sql
        elif query["name"] == "rh_integridad_indexes":
            assert "FROM sys.indexes" in sql and "JOIN sys.tables" in sql
        else:
            assert "FROM sys.tables" in sql
    req = {"bounded_context": "RH", "constraints": {"profile_code": p.profile_code}}
    plan = sem._sql_readonly_profile_audit_builder(req)
    assert plan["actions"] == []
    assert len(plan["checks"]) == 1
    assert plan["checks"][0]["type"] == "sql_readonly_audit"


def test_rh_integridad_profile_fail_closed_for_domain_and_caller_sql():
    req = {"bounded_context": "COMERCIAL_POS", "constraints": {"profile_code": "RH_INTEGRIDAD_DENUNCIAS_SCHEMA_METADATA"}}
    with pytest.raises(sem.SemanticCapabilityError):
        sem._sql_readonly_profile_audit_builder(req)
    req["bounded_context"] = "RH"
    req["constraints"]["sql"] = "SELECT * FROM dbo.Usuario_Catalogo"
    with pytest.raises(sem.SemanticCapabilityError):
        sem._sql_readonly_profile_audit_builder(req)


def test_cajas_motivos_catalogo_profile_metadata_only():
    p = sem.sql_readonly_profiles()["CAJAS_MOTIVOS_CATALOGO_METADATA"]
    assert p.bounded_contexts == ("COMERCIAL_POS",)
    assert p.source == "EDARSAHUB" and p.login_policy == "HRLectura" and p.read_only
    assert {q["name"] for q in p.queries} == {
        "cajas_catalog_candidate_objects", "cajas_catalog_candidate_columns",
        "cajas_catalog_candidate_relationships",
    }
    for q in p.queries:
        sql = q["sql"]
        assert sql.startswith("SELECT ") and "FROM sys.objects" in sql
        assert "FROM dbo." not in sql and "JOIN dbo." not in sql and "SELECT *" not in sql
        assert "s.name='dbo'" in sql and "o.type IN ('U','V')" in sql
        assert "Comercial_Inteligencia_VentasDetalleProducto" in sql
    req = {"bounded_context": "COMERCIAL_POS", "constraints": {"profile_code": p.profile_code}}
    plan = sem._sql_readonly_profile_audit_builder(req)
    assert plan["actions"] == []
    assert len(plan["checks"]) == 1
    assert plan["checks"][0]["type"] == "sql_readonly_audit"


def test_cajas_motivos_catalogo_profile_fail_closed():
    req = {"bounded_context": "RH", "constraints": {"profile_code": "CAJAS_MOTIVOS_CATALOGO_METADATA"}}
    with pytest.raises(sem.SemanticCapabilityError):
        sem._sql_readonly_profile_audit_builder(req)
    req["bounded_context"] = "COMERCIAL_POS"
    req["constraints"]["sql"] = "SELECT 1"
    with pytest.raises(sem.SemanticCapabilityError):
        sem._sql_readonly_profile_audit_builder(req)
