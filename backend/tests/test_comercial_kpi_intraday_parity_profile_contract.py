"""Contract tests for MB02: COMERCIAL_KPI_INTRADAY_PARITY_V1 sealed SQL READ_ONLY profile & fail-closed handoff verifier."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for p in (REPO_ROOT, BACKEND_ROOT, REPO_ROOT / "tools" / "mirror_sync"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tools.mirror_sync import readonly_audit_profiles as profiles
from tools.mirror_sync import worker_cross_domain_handoff as handoff_mod
from modules.worker_ingress import semantic_capabilities as caps

PROFILE_CODE = "COMERCIAL_KPI_INTRADAY_PARITY_V1"

EXPECTED_QUERIES = {
    "comercial_intraday_identity",
    "comercial_intraday_object_visibility",
    "comercial_intraday_open_closed_parity",
    "comercial_intraday_turnos_and_freshness",
    "comercial_intraday_closed_and_projection_parity",
    "comercial_intraday_metric_catalog",
    "comercial_intraday_history_coverage",
}

ALLOWED_SQL_REFS = {
    "semanas", "referencia", "folios", "clasificados",
    "dbo.Comercial_Inteligencia_VentasDetalleProducto",
    "dbo.Sistema_TurnosOperativosUnidad",
    "sys.objects",
    "targets",
    "unidades",
    "abiertas_ranked",
    "av",
    "kb",
    "rt",
    "horarios",
    "abiertas",
    "sync_ranked",
    "u",
    "vig",
    "win",
    "mb",
    "mr",
    "wh",
    "pr",
    "dbo.Unidades_Negocio",
    "dbo.Comercial_Ventas_Dia_Abiertas_v2",
    "dbo.Comercial_KPIs_Diarios_v2",
    "dbo.vw_Comercial_KPIs_Diarios_v2_Runtime",
    "dbo.Comercial_SyncLog_v2",
    "dbo.Sistema_HorariosServicioUnidad",
    "dbo.Comercial_Metricas_Canonicas",
    "dbo.Comercial_Metricas_Sinonimos",
    "dbo.Finanzas_Presupuestos",
}


def test_sr_ticket_trace_readonly():
    code = profiles.COMERCIAL_SR_TICKET_TRACE_V1
    profile = caps.sql_readonly_profiles()[code]
    assert profile.login_policy == "HRLectura" and profile.read_only
    assert profile.source == "EDARSAHUB" and profile.bounded_contexts == ("COMERCIAL_ANALYTICS",)
    assert profiles.is_allowed_readonly_audit_profile(code)
    job = caps._sql_readonly_profile_audit_builder({"bounded_context": "COMERCIAL_ANALYTICS", "constraints": {"profile_code": code}})
    assert job["actions"] == [] and job["checks"][0]["queries"] == list(profile.queries)
    sql = profile.queries[1]["sql"]
    assert len(sql) <= 4000 and "TOP (100)" in sql and "j.rn<=7" in sql
    assert "MAX(d.ticket_total)" in sql and "SUM(d.ticket_total)" not in sql
    assert "ticket_fecha_cierre" in sql and "cancelado_origen" in sql


def test_sr_open_trace_is_readonly_bounded_and_aggregate_only():
    code = profiles.COMERCIAL_SR_OPEN_TRACE_V1
    assert profiles.is_allowed_readonly_audit_profile(code)
    profile = caps.sql_readonly_profiles()[code]
    assert profile.read_only and profile.source == "EDARSAHUB"
    assert profile.login_policy == "HRLectura"
    assert profile.bounded_contexts == ("COMERCIAL_ANALYTICS",)
    request = {"bounded_context": "COMERCIAL_ANALYTICS", "constraints": {"profile_code": code}}
    compiled = caps._sql_readonly_profile_audit_builder(request)
    assert compiled["actions"] == []
    checks = profiles.build_readonly_audit_checks(code)
    assert len(checks) == 1 and checks[0]["max_rows"] == 100
    assert compiled["checks"][0]["queries"] == list(profile.queries)
    assert len(profile.queries) == 3
    _, scope, detail = profile.queries
    for q in (scope, detail):
        sql = q["sql"]
        assert len(sql) <= 4000 and sql.startswith("WITH ")
        assert "jornada<=7" in sql and "rn=1" in sql
        assert "COUNT(*) OVER() AS total_rows" in sql
        assert "SELECT TOP (100)" in sql
        assert not re.search(r"\b(?:NOLOCK|GETDATE|SYSDATETIME|GETUTCDATE)\b", sql, re.I)
        assert set(re.findall(r"dbo\.(\w+)", sql)) <= {
            "Unidades_Negocio", "Comercial_Ventas_Dia_Abiertas_v2",
            "Comercial_Inteligencia_VentasDetalleProducto", "Comercial_KPIs_Diarios_v2",
        }
        output = sql.rsplit("SELECT TOP (100)", 1)[-1].split(" FROM ", 1)[0]
        assert not re.search(r"\b(?:origen|numero|detalle_abiertas_json|cliente|vendedor|mesa)\b", output)
    sql = detail["sql"]
    assert "$.folio_origen" in sql and "$.fecha_hora" in sql
    assert "GROUP BY unidad,dia,marca,origen" in sql
    assert "d.unidad_negocio_id=c.unidad" in sql and "d.fecha_hora=c.hora" in sql
    # SQL Server 8124: un agregado correlacionado no puede mezclar ambos alcances.
    match_sql = sql.split("FROM cuentas c OUTER APPLY (", 1)[1].split(") d ", 1)[0]
    assert "SELECT TOP (1) CASE WHEN d.id_transaccion=c.origen AND d.fecha_hora=c.hora" in match_sql
    assert "ORDER BY exacto DESC" in match_sql
    assert not re.search(r"\b(?:MAX|MIN|SUM|COUNT|AVG)\s*\(", match_sql, re.I)
    assert "SIN_COINCIDENCIA" in sql and "AMBIGUA" in sql and "SOLO_REFERENCIA" in sql
    assert "ISJSON" in sql and "DATEADD(day,-1,c.dia)" in sql and "DATEADD(day,3,c.dia)" in sql
    assert "d.es_kpi_valido=1" in sql and "d.cancelado_origen" in sql
    with pytest.raises(caps.SemanticCapabilityError):
        caps._sql_readonly_profile_audit_builder(dict(request, bounded_context="RH"))
    with pytest.raises(caps.SemanticCapabilityError):
        caps._sql_readonly_profile_audit_builder(dict(request, constraints={"profile_code": code, "sql": "SELECT 1"}))


def test_intraday_parity_profile_allowlisted_sealed_and_select_only():
    assert profiles.COMERCIAL_KPI_INTRADAY_PARITY_V1 == PROFILE_CODE
    assert profiles.is_allowed_readonly_audit_profile(PROFILE_CODE) is True

    checks = profiles.build_readonly_audit_checks(PROFILE_CODE)
    assert len(checks) == 1
    check = checks[0]
    assert check["type"] == "sql_readonly_audit"
    assert check["source"] == "EDARSAHUB"
    assert check["max_rows"] == 100

    queries = check["queries"]
    assert len(queries) == 7
    audit = next(q["sql"] for q in queries if q["name"] == "comercial_intraday_history_coverage")
    assert "MAX(d.ticket_total)" in audit and "SUM(d.ticket_total)" not in audit
    assert "TOP (100)" in audit and "fuera_turno_reloj" in audit and "diferencia_neta" in audit
    assert "MIN(d.ticket_fecha_alta)=MAX(d.ticket_fecha_alta)" in audit
    assert "neto_previo" in audit and "recuperados" in audit
    assert "THEN MIN(d.ticket_fecha_cierre)" not in audit
    assert {q["name"] for q in queries} == EXPECTED_QUERIES

    forbidden_kw = re.compile(
        r"\b(?:INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|MERGE|EXEC|EXECUTE|"
        r"GRANT|REVOKE|DENY|INTO|OPENROWSET|OPENDATASOURCE|DBCC|SHUTDOWN|BACKUP|RESTORE)\b",
        re.I,
    )
    forbidden_clock = re.compile(r"\b(?:GETDATE|SYSDATETIME|GETUTCDATE|CURRENT_TIMESTAMP)\s*\(", re.I)

    for q in queries:
        sql = q["sql"]
        assert len(sql) <= 4000, f"Query {q['name']} exceeds 4000 chars ({len(sql)})"
        assert sql.startswith(("SELECT ", "WITH "))
        assert not any(tok in sql for tok in (";", "--", "/*", "*/"))
        assert not forbidden_kw.search(sql), f"Forbidden SQL keyword in {q['name']}"
        assert not forbidden_clock.search(sql), f"Clock dependency forbidden in {q['name']}"
        assert not re.search(r"'\d{4}-\d{2}-\d{2}'", sql), f"Hardcoded date forbidden in {q['name']}"
        if q["name"] != "comercial_intraday_identity":
            assert "COUNT(*) OVER() AS total_rows" in sql
        for ref in re.findall(r"\b(?:FROM|JOIN)\s+([A-Za-z_][\w.]*)", sql, re.I):
            assert ref in ALLOWED_SQL_REFS, f"Unexpected table/CTE ref {ref} in {q['name']}"


def test_semantic_capability_reuses_native_profile_and_enforces_domain_fail_closed():
    check = profiles.build_readonly_audit_checks(PROFILE_CODE)[0]
    prof = caps.sql_readonly_profiles()[PROFILE_CODE]
    assert prof.source == "EDARSAHUB"
    assert prof.login_policy == "HRLectura"
    assert prof.read_only is True
    assert prof.bounded_contexts == ("COMERCIAL_ANALYTICS", "WORKER_CONTROL_PLANE")
    assert prof.queries == tuple(caps._validate_readonly_sql_query(q) for q in check["queries"])

    for allowed_ctx in ("COMERCIAL_ANALYTICS", "WORKER_CONTROL_PLANE"):
        built = caps._sql_readonly_profile_audit_builder({
            "bounded_context": allowed_ctx,
            "constraints": {"profile_code": PROFILE_CODE},
        })
        assert built["actions"] == []
        assert built["checks"][0]["type"] == "sql_readonly_audit"
        assert built["checks"][0]["source"] == "EDARSAHUB"
        assert built["checks"][0]["profile_code"] == PROFILE_CODE
        assert built["checks"][0]["queries"] == list(prof.queries)

    with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_SQL_PROFILE_DOMAIN_FORBIDDEN"):
        caps._sql_readonly_profile_audit_builder({
            "bounded_context": "FINANZAS_CXP",
            "constraints": {"profile_code": PROFILE_CODE},
        })

    with pytest.raises(caps.SemanticCapabilityError):
        caps._sql_readonly_profile_audit_builder({
            "bounded_context": "COMERCIAL_ANALYTICS",
            "constraints": {"profile_code": PROFILE_CODE, "sql": "SELECT 1"},
        })


def test_handoff_mb02_semantic_verifier_passes_with_certified_evidence_and_fails_closed(tmp_path):
    qroot = tmp_path / "universal-worker-queue"
    commit_sha = "a" * 40
    mut_jid = "EDARSAHUB-P0-MB02-TEST-R1"
    sql_jid = "EDARSAHUB-P0-MB02-COMERCIAL-INTRADAY-LIVE-TEST-R1"

    handoff = {
        "handoff_id": "HO-COMERCIALANALY-WORKERCONTROLP-2F87F93446CB8B05",
        "source_domain": "COMERCIAL_ANALYTICS",
        "target_domain": "WORKER_CONTROL_PLANE",
        "acceptance_criteria": [
            "canonical_registry_reused",
            "sealed_readonly_profile_integrated_and_certified",
            "hrlectura_edarsahub_verified",
            "day_open_closed_and_projection_parity_evidence",
            "no_business_logic_or_sync_changes",
            "production_touched_false",
        ],
    }

    att_path = tmp_path / "mirror-sync" / "reporting" / "test_attestations" / f"{commit_sha}.json"
    att_path.parent.mkdir(parents=True, exist_ok=True)
    att_path.write_text(json.dumps({
        "source_sha": commit_sha,
        "job_id": mut_jid,
        "tests": "PASS",
        "quality_gate": "PASS",
        "production_touched": False,
    }), encoding="utf-8")

    (qroot / "results").mkdir(parents=True, exist_ok=True)
    (qroot / "results" / f"{mut_jid}.json").write_text(json.dumps({
        "job_id": mut_jid,
        "status": "INTEGRATED",
        "certification": "CERTIFIED",
        "commit_sha": commit_sha,
        "files_changed": [
            "tools/mirror_sync/readonly_audit_profiles.py",
            "backend/modules/worker_ingress/semantic_capabilities.py",
            "tools/mirror_sync/worker_cross_domain_handoff.py",
            "backend/tests/test_comercial_kpi_intraday_parity_profile_contract.py",
        ],
        "production_touched": False,
    }), encoding="utf-8")

    certified_evidence = {
        "job_id": mut_jid,
        "status": "INTEGRATED",
        "certification": "CERTIFIED",
        "commit_sha": commit_sha,
        "tests": "PASS",
        "quality_gate": "PASS",
        "production_touched": False,
    }

    # Fail-closed BEFORE live HRLectura SQL evidence exists
    before = handoff_mod.verify_domain_acceptance_criteria_from_evidence(
        handoff, certified_evidence, repo_root=REPO_ROOT, state_root=qroot
    )
    assert before is not None
    assert before["satisfied"] is False
    assert "hrlectura_edarsahub_verified" in before["unmet_criteria"]
    assert "day_open_closed_and_projection_parity_evidence" in before["unmet_criteria"]

    # Seed certified live HRLectura SQL audit evidence
    (qroot / "results" / f"{sql_jid}.json").write_text(json.dumps({
        "job_id": sql_jid,
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
        "production_touched": False,
        "checks": [{
            "type": "sql_readonly_audit",
            "status": "PASS",
            "sql_evidence": {
                "status": "PASS",
                "mode": "READ_ONLY_SQL",
                "evidence": [
                    {"name": "comercial_intraday_identity", "rows": [["EDARSAHUB", "HRLectura", "HRLectura", 1]], "row_count_returned": 1},
                    {"name": "comercial_intraday_object_visibility", "rows": [["dbo", "Unidades_Negocio"]], "row_count_returned": 9},
                    {"name": "comercial_intraday_open_closed_parity", "rows": [["u1", "130MID"]], "row_count_returned": 5},
                    {"name": "comercial_intraday_turnos_and_freshness", "rows": [["u1", "130MID"]], "row_count_returned": 5},
                    {"name": "comercial_intraday_closed_and_projection_parity", "rows": [["u1", "130MID"]], "row_count_returned": 5},
                    {"name": "comercial_intraday_metric_catalog", "rows": [["ventas"]], "row_count_returned": 8},
                ],
            },
        }],
    }), encoding="utf-8")

    after = handoff_mod.verify_domain_acceptance_criteria_from_evidence(
        handoff, certified_evidence, repo_root=REPO_ROOT, state_root=qroot
    )
    assert after is not None
    assert after["satisfied"] is True
    assert len(after["met_criteria"]) == 6
    assert after["unmet_criteria"] == []

    # Fail-closed if commercial business logic was touched
    (qroot / "results" / f"{mut_jid}.json").write_text(json.dumps({
        "job_id": mut_jid,
        "status": "INTEGRATED",
        "certification": "CERTIFIED",
        "commit_sha": commit_sha,
        "files_changed": ["backend/modules/comercial_v2/routes.py"],
        "production_touched": False,
    }), encoding="utf-8")
    tainted = handoff_mod.verify_domain_acceptance_criteria_from_evidence(
        handoff, certified_evidence, repo_root=REPO_ROOT, state_root=qroot
    )
    assert tainted is not None
    assert tainted["satisfied"] is False
    assert "no_business_logic_or_sync_changes" in tainted["unmet_criteria"]
