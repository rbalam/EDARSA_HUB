import pytest
from modules.worker_ingress import semantic_capabilities as sem
from modules.worker_ingress import service as svc

PROFILE = "DOGHAUS_CONNECTION_CATALOG_READONLY"

def payload(domain="DOGHAUS", **extra):
    return {"objective": "Audit connection catalog", "bounded_context": domain,
            "mode": "READ_ONLY_SQL", "capability": "SQL_READONLY_PROFILE_AUDIT",
            "constraints": {"profile_code": PROFILE, **extra}}

def test_sealed_profile():
    p = sem.sql_readonly_profiles()[PROFILE]
    assert p.bounded_contexts == ("DOGHAUS",)
    assert p.source == "EDARSAHUB" and p.login_policy == "HRLectura" and p.read_only
    q, = p.queries
    assert sem._validate_readonly_sql_query(q) == q
    sql = q["sql"]
    assert "dbo.Unidades_Negocio" in sql and "dbo.Servidores_Conexiones" in sql
    assert all(x in sql for x in ("DB_NAME()='EDARSAHUB'", "SUSER_SNAME()='HRLectura'", "USER_NAME()='HRLectura'"))
    assert sql.count("api_key_encrypted") == 1
    assert "DATALENGTH(s.api_key_encrypted)>0" in sql
    result = sql.split(") SELECT target_name,expected_port,")[1].split("FROM catalog")[0]
    assert "api_key_encrypted" not in result and "api_url" not in result
    assert "COUNT_BIG(connection_id)=1" in result
    assert "SELECT *" not in sql.upper()
    plan = sem._sql_readonly_profile_audit_builder(payload())
    assert plan["actions"] == []
    assert plan["checks"][0]["profile_code"] == PROFILE
    assert plan["checks"][0]["queries"] == list(p.queries)

def test_deny_other_domains_and_sql():
    with pytest.raises(sem.SemanticCapabilityError, match="SEMANTIC_SQL_PROFILE_DOMAIN_FORBIDDEN"):
        sem._sql_readonly_profile_audit_builder(payload("COMERCIAL_POS"))
    with pytest.raises(sem.SemanticCapabilityError, match="SEMANTIC_CONSTRAINTS_UNSUPPORTED"):
        sem._sql_readonly_profile_audit_builder(payload(sql="SELECT 1"))

def test_ingress_rbac(monkeypatch):
    monkeypatch.setattr(svc, "_load_canonical_request_index", lambda *a, **kw: {})
    monkeypatch.setattr(svc, "canonicalize_job", lambda j: j)
    monkeypatch.setattr(svc.gate_chain_publisher, "validate_template", lambda j: j)
    reader = {"email": "reader@example.invalid", "permissions": ["worker:status"], "allowed_domains": ["DOGHAUS"]}
    with pytest.raises(svc.WorkerIngressError, match="RBAC_.*FORBIDDEN"):
        svc.build_semantic_job(payload(), current_user=reader)
    admin = {"email": "admin@example.invalid", "role": "administrador", "allowed_domains": ["COMERCIAL_POS"]}
    with pytest.raises(svc.WorkerIngressError, match="RBAC_DOMAIN_ACCESS_FORBIDDEN"):
        svc.build_semantic_job(payload(), current_user=admin)
    admin["allowed_domains"] = ["DOGHAUS"]
    job = svc.build_semantic_job(payload(), current_user=admin)
    assert job["actions"] == []
    assert job["checks"][0]["profile_code"] == PROFILE
