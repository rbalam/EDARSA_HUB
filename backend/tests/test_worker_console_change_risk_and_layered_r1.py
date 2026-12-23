import json
from datetime import datetime, timedelta, timezone

import pytest

from modules.worker_console import change_risk as CR
from modules.worker_console import governance_review as G
from modules.worker_console import r1_restore as R1
from tests.test_worker_console_governance_review import PENDING_ROWS, _fake_sql, _FakeCursor  # noqa: F401
from tests.test_worker_console_governance_review import env  # noqa: F401

R1_AFTER = [dict(r, **R1.TARGET_ROW) for r in PENDING_ROWS]
USERS = {"owner@edarsa.com.mx": 8, "carlos@edarsa.com.mx": 3, "sec@edarsa.com.mx": 50, "tab@edarsa.com.mx": 60,
         "cava@edarsa.com.mx": 70}
PERMS = {"sec@edarsa.com.mx": {"RBAC_ADMIN"}, "tab@edarsa.com.mx": {"tablajeria"}, "cava@edarsa.com.mx": {"cava_socios"},
         "carlos@edarsa.com.mx": {"RBAC_ADMIN", "tablajeria", "cava_socios"}}


def _change(env_name, before=PENDING_ROWS, after=R1_AFTER):
    return {"environment": env_name, "process_criticality": "ALTA", "rows_affected": 7, "before": before, "after": after,
            "data_sensitivity": "RBAC", "reversible": True, "domains": ["TABLAJERIA", "CAVA_SOCIOS"]}


def test_classifier_r1_in_qa_reduces_privileges_with_post_security_review():
    rk = CR.classify(_change("QA_ISOLATED"))
    assert rk["factors"]["privilegios"] == "REDUCE" and rk["factors"]["modifica_controles"] is True
    assert rk["level"] == "ALTO" and rk["advisory_only"] is True and rk["grants_permissions"] is False
    req = rk["requirements"]
    assert req["owner_approval"] is True and req["technical_validation"] == "AUTOMATICA"
    assert req["independent_security_review"] == "POSTERIOR" and req["domain_technical_review"] == "PREVIA"
    assert req["reviewer_executor_separation"] is True and req["production_procedure"] is False


def test_classifier_shared_production_and_widening_require_prior_security_review():
    shared = CR.classify(_change("SHARED_PRODUCTION"))["requirements"]
    assert shared["independent_security_review"] == "PREVIA" and shared["production_procedure"] is True
    widen = CR.classify(_change("QA_ISOLATED", before=R1_AFTER, after=PENDING_ROWS))
    assert widen["factors"]["privilegios"] == "AMPLIA" and widen["requirements"]["independent_security_review"] == "PREVIA"
    assert CR.classify(_change("MARTE"))["factors"]["entorno"] == "SHARED_PRODUCTION"


def test_classifier_never_lowers_existing_floor():
    computed = {"owner_approval": True, "independent_security_review": "NO_REQUERIDA", "domain_technical_review": "NO_REQUERIDA",
                "reviewer_executor_separation": False, "production_procedure": False}
    floor = {"independent_security_review": "PREVIA", "domain_technical_review": "POSTERIOR",
             "reviewer_executor_separation": True, "production_procedure": True}
    out = CR.merge_requirements(floor, computed)
    assert out["independent_security_review"] == "PREVIA" and out["domain_technical_review"] == "POSTERIOR"
    assert out["reviewer_executor_separation"] is True and out["production_procedure"] is True


@pytest.mark.parametrize("readiness,expected", [
    ({"development_executor_operational": False, "shared_production_risk": True}, "SHARED_PRODUCTION"),
    ({"development_executor_operational": True, "shared_production_risk": True}, "SHARED_PRODUCTION"),
    ({"development_executor_operational": True, "shared_production_risk": False}, "QA_ISOLATED"),
    (RuntimeError("boom"), "SHARED_PRODUCTION"),
])
def test_target_environment_requires_canonical_dba_attestation(monkeypatch, readiness, expected):
    import modules.agent_harness.dba_infra_executor as dba

    def _fake(**kw):
        if isinstance(readiness, Exception):
            raise readiness
        return readiness
    monkeypatch.setattr(dba, "evaluate_dba_infra_runtime_readiness", _fake)
    assert R1.target_environment() == expected


@pytest.fixture
def qa(env, tmp_path, monkeypatch):  # noqa: F811
    script = tmp_path / "r1.sql"
    script.write_text("-- R1", encoding="utf-8")
    monkeypatch.setattr(R1, "R1_SQL_FILE", script)
    state = {"rows": [dict(r) for r in PENDING_ROWS]}
    monkeypatch.setattr(R1, "_rows", lambda: state["rows"])
    monkeypatch.setattr(R1, "_sql_user", lambda u: {"usuario_id": USERS[u["email"]], "email": u["email"]})
    monkeypatch.setattr(R1, "es_superadmin", lambda u: u.get("rol") == "SUPERADMIN")
    monkeypatch.setattr(R1, "target_environment", lambda: "QA_ISOLATED")

    def _perm(email, *, code=None, modules=()):
        granted = PERMS.get(email, set())
        return (code in granted) if code else any(m in granted for m in modules)
    monkeypatch.setattr(R1, "_has_permission", _perm)
    return state


OWNER = {"email": "owner@edarsa.com.mx", "rol": "SUPERADMIN"}


def test_layered_owner_approves_once_and_executes_own_decision(qa, monkeypatch, env):  # noqa: F811
    st = R1.status(OWNER)
    assert st["model"] == "CAPAS" and [r["role"] for r in st["roles"] if r["timing"] == "PREVIA"] == ["OWNER", "TABLAJERIA", "CAVA_SOCIOS"]
    assert R1.approve("OWNER", OWNER)["status"] == "APPROVED"
    with pytest.raises(G.GovernanceError) as exc:
        R1.approve("OWNER", {"email": "tab@edarsa.com.mx", "rol": "ADMIN"})
    assert exc.value.code == "R1_REVIEWER_PERMISSION_REQUIRED"
    assert R1.approve("TABLAJERIA", {"email": "tab@edarsa.com.mx", "rol": "ADMIN"})["status"] == "APPROVED"
    assert R1.approve("CAVA_SOCIOS", {"email": "cava@edarsa.com.mx", "rol": "GERENCIA"})["status"] == "APPROVED"
    st = R1.status(OWNER)
    assert st["can_execute"] is True and st["executor_is_approver"] is False
    conn = _fake_sql(monkeypatch, _FakeCursor(7, 7))
    out = R1.execute(OWNER, "10.0.0.1")
    assert conn.committed and out["audit"]["modelo"] == "CAPAS"
    assert [p["rol"] for p in out["audit"]["revisiones_posteriores"]] == ["SEC_RBAC"]


def test_layered_security_review_is_posterior_and_independent(qa, monkeypatch, env):  # noqa: F811
    with pytest.raises(G.GovernanceError) as exc:
        R1.approve("SEC_RBAC", {"email": "sec@edarsa.com.mx", "rol": "ADMIN"})
    assert exc.value.code == "R1_ROLE_NOT_REQUIRED_BEFORE_EXECUTION"
    R1.approve("OWNER", OWNER)
    R1.approve("TABLAJERIA", {"email": "carlos@edarsa.com.mx", "rol": "SUPERADMIN"})
    R1.approve("CAVA_SOCIOS", {"email": "cava@edarsa.com.mx", "rol": "ADMIN"})
    reviewer = {"email": "carlos@edarsa.com.mx", "rol": "SUPERADMIN"}
    assert R1.status(reviewer)["executor_is_approver"] is True
    with pytest.raises(G.GovernanceError) as exc:
        R1.execute(reviewer, None)
    assert exc.value.code == "R1_EXECUTOR_MUST_DIFFER_FROM_REVIEWERS"
    _fake_sql(monkeypatch, _FakeCursor(7, 7))
    R1.execute(OWNER, None)
    for r in qa["rows"]:
        r.update(R1.TARGET_ROW)
    pending = R1.status(OWNER)["post_reviews"]
    assert len(pending) == 1 and pending[0]["role"] == "SEC_RBAC" and pending[0]["status"] == "PENDIENTE"
    with pytest.raises(G.GovernanceError) as exc:
        R1.complete_post_review("SEC_RBAC", OWNER)
    assert exc.value.code == "R1_REVIEWER_PERMISSION_REQUIRED"
    PERMS["owner@edarsa.com.mx"] = {"RBAC_ADMIN"}
    try:
        with pytest.raises(G.GovernanceError) as exc:
            R1.complete_post_review("SEC_RBAC", OWNER)
        assert exc.value.code == "R1_POST_REVIEWER_MUST_DIFFER_FROM_EXECUTOR"
    finally:
        PERMS.pop("owner@edarsa.com.mx")
    assert R1.complete_post_review("SEC_RBAC", {"email": "sec@edarsa.com.mx", "rol": "ADMIN"})["status"] == "COMPLETED"
    done = R1.status(OWNER)["post_reviews"][0]
    assert done["status"] == "COMPLETADA" and done["reviewer"] == "sec@edarsa.com.mx"


def test_layered_post_review_overdue_is_flagged(qa, monkeypatch, env):  # noqa: F811
    R1.approve("OWNER", OWNER)
    R1.approve("TABLAJERIA", {"email": "tab@edarsa.com.mx", "rol": "ADMIN"})
    R1.approve("CAVA_SOCIOS", {"email": "cava@edarsa.com.mx", "rol": "ADMIN"})
    _fake_sql(monkeypatch, _FakeCursor(7, 7))
    R1.execute(OWNER, None)
    future = datetime.now(timezone.utc) + timedelta(days=R1.POST_REVIEW_DAYS + 1)
    monkeypatch.setattr(R1, "_now", lambda: future)
    assert R1.post_reviews(R1._digest())[0]["status"] == "VENCIDA"


def test_shared_production_keeps_current_contract(qa, monkeypatch):
    monkeypatch.setattr(R1, "target_environment", lambda: "SHARED_PRODUCTION")
    st = R1.status(OWNER)
    assert st["model"] == "VIGENTE_PRODUCCION" and st["domains"] == list(R1.R1_DOMAINS)
    assert st["risk"]["requirements"]["production_procedure"] is True
    with pytest.raises(G.GovernanceError) as exc:
        R1.approve("OWNER", OWNER)
    assert exc.value.code == "R1_DOMAIN_INVALID"


def test_agents_cannot_approve(qa):
    USERS["worker@edarsahub.local"] = 999
    try:
        with pytest.raises(Exception):
            R1.approve("OWNER", {"email": "worker@edarsahub.local", "rol": "SUPERADMIN"})
    finally:
        USERS.pop("worker@edarsahub.local")
    approvals = list((R1.STATE_ROOT / "maintenance" / "approvals").glob("APPROVAL-R1-*.json"))
    assert all(json.loads(p.read_text()).get("email") != "worker@edarsahub.local" for p in approvals)
