"""Sealed reservations metadata profile contract; no database connections."""
from __future__ import annotations
import re
from modules.worker_ingress import semantic_capabilities as caps
from modules.worker_ingress import service
from modules.integrations_runtime.read_only_sql import validate_readonly_sql
CODE = "RESERVATIONS_SCHEMA_METADATA"
USER = {"id":"1","email":"test-admin@example.invalid","role":"SuperAdministrador"}
def _build(**changes):
    req={"objective":"Verify reservations metadata without business rows.","bounded_context":"ATENCION_OMNICANAL","mode":"READ_ONLY_SQL","capability":"SQL_READONLY_PROFILE_AUDIT","constraints":{"profile_code":CODE}}
    req.update(changes)
    return service.build_semantic_job(req,current_user=USER)
def test_profile_is_sealed_and_readonly():
    p=caps.sql_readonly_profiles()[CODE]
    assert p.bounded_contexts == ("ATENCION_OMNICANAL",)
    assert p.source == "EDARSAHUB" and p.login_policy == "HRLectura" and p.read_only is True
    job=_build()
    assert job["mode"] == "READ_ONLY_SQL" and job["production_allowed"] is False and job["actions"] == []
    assert len(job["checks"]) == 1 and job["checks"][0]["profile_code"] == CODE
    assert job["checks"][0]["queries"] == list(p.queries)
    assert job["scheduling"]["bounded_context"] == "ATENCION_OMNICANAL"

def test_other_domain_and_modes_rejected():
    import pytest
    for domain in ("WORKER_CONTROL_PLANE","RH","COMERCIAL_POS"):
        with pytest.raises(service.WorkerIngressError):
            _build(bounded_context=domain)
    for mode in ("READ_ONLY","MUTATION"):
        with pytest.raises(service.WorkerIngressError):
            _build(mode=mode)

def test_queries_are_catalog_only():
    p=caps.sql_readonly_profiles()[CODE]
    assert len(p.queries) == 7
    for item in p.queries:
        if item["name"] != "reservations_metadata_identity":
            for token in ("sistema_turnosoperativosunidad", "%turno%", "%shift%", "%provider%", "%servicio%", "%asset%", "%equipo%", "%evento%", "%mantenimiento%"):
                assert token in item["sql"].lower()
    allowed={"target_objects","sys.objects","sys.schemas","sys.columns","sys.types","sys.indexes","sys.index_columns","sys.foreign_keys","sys.foreign_key_columns","sys.check_constraints","sys.default_constraints"}
    for item in p.queries:
        sql=item["sql"]
        assert caps._validate_readonly_sql_query(item) == item
        assert validate_readonly_sql(sql) == sql
        sources=set(re.findall(r"\b(?:FROM|JOIN)\s+([\w.]+)",sql,re.I))
        if item["name"] != "reservations_metadata_identity":
            assert sources and "target_objects" in sources
        assert sources <= allowed
        assert "dbo." not in sql.lower() and "object_definition(" not in sql.lower()
        if item["name"] != "reservations_metadata_identity":
            assert "total_rows" in sql and "ORDER BY" in sql
