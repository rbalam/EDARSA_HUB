import json
from pathlib import Path

import pytest

from modules.worker_console import governance_review as G
from modules.worker_console import r1_restore as R1
from tools.mirror_sync import worker_cross_domain_handoff as H

SA = {"email": "aprobador@edarsa.com.mx", "rol": "SUPERADMIN"}


def _write_handoff(root: Path, hid: str, src: str, tgt: str, state: str = "ESCALATED_HUMAN_REQUIRED", **extra):
    d = root / "maintenance" / "handoffs"
    d.mkdir(parents=True, exist_ok=True)
    doc = {"schema": H.SCHEMA_HANDOFF, "handoff_id": hid, "source_domain": src, "target_domain": tgt, "lifecycle_state": state,
           "dependency_satisfied": False, "acceptance_criteria": ["Criterio A", "Criterio B"], **extra}
    (d / f"{hid}.json").write_text(json.dumps(doc), encoding="utf-8")
    return doc


@pytest.fixture
def env(tmp_path, monkeypatch):
    qroot = tmp_path / "queue"
    req_file = tmp_path / "requests.json"
    req_file.write_text(json.dumps({"requests": [
        {"objective": "Revisar SEC", "bounded_context": "WORKER_CONTROL_PLANE", "mode": "READ_ONLY",
         "capability": "CROSS_DOMAIN_HANDOFF_REGISTER", "request_key": "KEY-SEC",
         "constraints": {"target_domain": "SEC_RBAC", "auto_dispatch": False, "acceptance_criteria": ["X"]}},
        {"objective": "Revisar DBA", "bounded_context": "WORKER_CONTROL_PLANE", "mode": "READ_ONLY",
         "capability": "CROSS_DOMAIN_HANDOFF_REGISTER", "request_key": "KEY-DBA",
         "constraints": {"target_domain": "DBA_INFRA", "auto_dispatch": False}},
    ]}), encoding="utf-8")
    monkeypatch.setattr(G, "STATE_ROOT", qroot)
    monkeypatch.setattr(G, "REQUESTS_FILE", req_file)
    monkeypatch.setattr(R1, "STATE_ROOT", qroot)
    return qroot


def test_blocking_escalated_handoff_is_reported_and_marked(env):
    _write_handoff(env, "HO-SECRBAC-WORKERCONTROLP-AAAAAAAAAAAAAAAA", "SEC_RBAC", "WORKER_CONTROL_PLANE")
    _write_handoff(env, "HO-OTHER-X", "COMERCIAL", "INVENTARIOS")
    items = {i["request_key"]: i for i in G.list_review_requests()["items"]}
    assert items["KEY-SEC"]["status"] == "BLOQUEADA"
    assert [b["handoff_id"] for b in items["KEY-SEC"]["blockers"]] == ["HO-SECRBAC-WORKERCONTROLP-AAAAAAAAAAAAAAAA"]
    assert items["KEY-DBA"]["status"] == "LISTA"
    esc = G.list_escalated()
    assert esc["blocking_count"] == 1
    assert esc["items"][0]["blocks_requests"] == ["KEY-SEC"]


def test_transitive_cycle_and_satisfied_edges(env):
    _write_handoff(env, "HO-A", "SEC_RBAC", "DBA_INFRA", state="QUEUED_IN_TARGET_DOMAIN")
    _write_handoff(env, "HO-B", "DBA_INFRA", "WORKER_CONTROL_PLANE", state="QUEUED_IN_TARGET_DOMAIN")
    _write_handoff(env, "HO-C", "SEC_RBAC", "WORKER_CONTROL_PLANE", dependency_satisfied=True)
    items = {i["request_key"]: i for i in G.list_review_requests()["items"]}
    assert sorted(b["handoff_id"] for b in items["KEY-SEC"]["blockers"]) == ["HO-A", "HO-B"]


def test_registered_request_is_not_resubmitted_as_blocked(env):
    _write_handoff(env, "HO-SECRBAC-WORKERCONTROLP-BBBBBBBBBBBBBBBB", "SEC_RBAC", "WORKER_CONTROL_PLANE")
    _write_handoff(env, "HO-WORKERCONTROLP-SECRBAC-REG", "WORKER_CONTROL_PLANE", "SEC_RBAC",
                   state="QUEUED_IN_TARGET_DOMAIN", request_key="KEY-SEC")
    item = next(i for i in G.list_review_requests()["items"] if i["request_key"] == "KEY-SEC")
    assert item["status"] == "REGISTRADA" and item["handoff_id"] == "HO-WORKERCONTROLP-SECRBAC-REG"


def test_submit_uses_canonical_ingress_with_human_session(env, monkeypatch):
    calls = []
    import modules.worker_ingress.service as svc
    monkeypatch.setattr(svc, "submit_objective", lambda body, current_user: calls.append((body, current_user)) or {"status": "SUBMITTED"})
    assert G.submit_review_request("KEY-SEC", SA)["status"] == "SUBMITTED"
    body, user = calls[0]
    assert user is SA and body["capability"] == "CROSS_DOMAIN_HANDOFF_REGISTER" and body["request_key"] == "KEY-SEC"
    assert body["constraints"]["auto_dispatch"] is False
    with pytest.raises(G.GovernanceError) as exc:
        G.submit_review_request("NO-EXISTE", SA)
    assert exc.value.status == 404


def test_decision_payloads_map_to_canonical_capabilities(env):
    h = _write_handoff(env, "HO-SECRBAC-WORKERCONTROLP-CCCCCCCCCCCCCCCC", "SEC_RBAC", "WORKER_CONTROL_PLANE",
                       owner_domain="WORKER_CONTROL_PLANE", source_job_id="SEM-SRC-1", dependency_id="DEP-1",
                       resolution_job_id="SEM-RES-1")
    data = {"reason": "Criterios verificados con evidencia certificada", "job_id": "JOB-CERT-1", "authorization_ref": "GO-1"}
    res = G.build_decision_payload(h, "RESOLVER", data)
    sa = res["constraints"]["semantic_assessment"]
    assert res["capability"] == "CROSS_DOMAIN_HANDOFF_REGISTER" and res["mode"] == "READ_ONLY"
    assert sa["satisfied"] is True and sa["met_criteria"] == ["Criterio A", "Criterio B"]
    assert res["constraints"]["resolution_job_id"] == "SEM-RES-1" and res["constraints"]["dependency_id"] == "DEP-1"
    dev = G.build_decision_payload(h, "DEVOLVER", data)["constraints"]["semantic_assessment"]
    assert dev["satisfied"] is False and dev["unmet_criteria"] and dev["blockers"]
    sup = G.build_decision_payload(h, "REEMPLAZAR", data)
    assert sup["capability"] == "CROSS_DOMAIN_HANDOFF_SUPERSEDE" and sup["mode"] == "MUTATION"
    assert sup["constraints"]["expected_source_job_id"] == "SEM-SRC-1" and sup["bounded_context"] == "WORKER_CONTROL_PLANE"
    assert sup["constraints"]["superseded_by_job_id"] == "JOB-CERT-1" and "certified_job_authorization_ref" not in sup["constraints"]
    h.pop("resolution_job_id")
    with pytest.raises(G.GovernanceError) as exc:
        G.build_decision_payload(h, "RESOLVER", data)
    assert exc.value.code == "HANDOFF_RESOLUTION_JOB_REQUIRED"
    with pytest.raises(G.GovernanceError):
        G.build_decision_payload(h, "RESOLVER", {**data, "reason": "corto"})


def test_decide_rejects_non_escalated_and_invalid_action(env):
    _write_handoff(env, "HO-SECRBAC-WORKERCONTROLP-DDDDDDDDDDDDDDDD", "SEC_RBAC", "WORKER_CONTROL_PLANE", state="QUEUED_IN_TARGET_DOMAIN")
    data = {"reason": "Motivo suficientemente largo", "job_id": "JOB-1"}
    with pytest.raises(G.GovernanceError) as exc:
        G.decide_escalated("HO-SECRBAC-WORKERCONTROLP-DDDDDDDDDDDDDDDD", "RESOLVER", data, SA)
    assert exc.value.status == 409
    with pytest.raises(G.GovernanceError):
        G.decide_escalated("HO-SECRBAC-WORKERCONTROLP-DDDDDDDDDDDDDDDD", "BORRAR", data, SA)


# ---------- R1 ----------

PENDING_ROWS = [{"id": i, "modulo": "m", "Activo": True, "Permitido": True, "RequiereAutorizacion": False,
                 "NivelAutorizacionRequerido": None, "ModifiedBy": R1.FULL_ACCESS_TAG} for i in R1.R1_IDS]


@pytest.fixture
def r1env(env, tmp_path, monkeypatch):
    script = tmp_path / "r1.sql"
    script.write_text("-- R1", encoding="utf-8")
    monkeypatch.setattr(R1, "R1_SQL_FILE", script)
    state = {"rows": [dict(r) for r in PENDING_ROWS]}
    monkeypatch.setattr(R1, "_rows", lambda: state["rows"])
    ids = {"a1@edarsa.com.mx": 101, "a2@edarsa.com.mx": 102, "a3@edarsa.com.mx": 103, "ejecutor@edarsa.com.mx": 200}
    monkeypatch.setattr(R1, "_sql_user", lambda u: {"usuario_id": ids[u["email"]], "email": u["email"]})
    monkeypatch.setattr(R1, "es_superadmin", lambda u: u.get("rol") == "SUPERADMIN")
    monkeypatch.setattr(R1, "target_environment", lambda: "SHARED_PRODUCTION")
    return state


def _approve_all(emails):
    for dom, email in zip(R1.R1_DOMAINS, emails):
        assert R1.approve(dom, {"email": email, "rol": "SUPERADMIN"})["status"] == "APPROVED"


def test_r1_approval_requires_superadmin_and_is_idempotent(r1env):
    with pytest.raises(G.GovernanceError) as exc:
        R1.approve("SEC_RBAC", {"email": "a1@edarsa.com.mx", "rol": "ADMIN"})
    assert exc.value.status == 403
    with pytest.raises(G.GovernanceError):
        R1.approve("VENTAS", {"email": "a1@edarsa.com.mx", "rol": "SUPERADMIN"})
    assert R1.approve("SEC_RBAC", {"email": "a1@edarsa.com.mx", "rol": "SUPERADMIN"})["status"] == "APPROVED"
    assert R1.approve("SEC_RBAC", {"email": "a2@edarsa.com.mx", "rol": "SUPERADMIN"})["status"] == "ALREADY_APPROVED"


def test_r1_executor_must_differ_from_approvers(r1env):
    _approve_all(["a1@edarsa.com.mx", "a2@edarsa.com.mx", "ejecutor@edarsa.com.mx"])
    st = R1.status({"email": "ejecutor@edarsa.com.mx", "rol": "SUPERADMIN"})
    assert st["can_execute"] is False and st["executor_is_approver"] is True
    with pytest.raises(G.GovernanceError) as exc:
        R1.execute({"email": "ejecutor@edarsa.com.mx"}, "10.0.0.1")
    assert exc.value.code == "R1_EXECUTOR_MUST_DIFFER_FROM_APPROVERS"


class _FakeCursor:
    def __init__(self, count, rowcount):
        self.count, self.rowcount, self.sql = count, rowcount, []

    def execute(self, sql, params=None):
        self.sql.append((sql, params))

    def fetchone(self):
        return (self.count,)


class _FakeConn:
    def __init__(self, cur):
        self.cur, self.committed, self.rolled_back = cur, False, False

    def cursor(self):
        return self.cur

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True


def _fake_sql(monkeypatch, cur):
    from contextlib import contextmanager
    conn = _FakeConn(cur)

    @contextmanager
    def _cm(profile="default"):
        yield conn
    monkeypatch.setattr(R1, "sql_connection", _cm)
    return conn


def test_r1_execute_commits_audits_and_consumes(r1env, monkeypatch, env):
    _approve_all(["a1@edarsa.com.mx", "a2@edarsa.com.mx", "a3@edarsa.com.mx"])
    assert R1.status({"email": "ejecutor@edarsa.com.mx", "rol": "ADMIN"})["can_execute"] is True
    cur = _FakeCursor(7, 7)
    conn = _fake_sql(monkeypatch, cur)
    R1.execute({"email": "ejecutor@edarsa.com.mx"}, "10.0.0.1")
    assert conn.committed and not conn.rolled_back
    assert "UPDLOCK" in cur.sql[0][0] and "UPDATE dbo.Usuario_PermisosRolModulo" in cur.sql[1][0]
    audit_sql, audit_params = cur.sql[2]
    assert "Usuario_RBAC_Bitacora" in audit_sql and audit_params[4] == 200
    assert len(json.loads(audit_params[2])["aprobaciones"]) == 3
    docs = [json.loads(p.read_text()) for p in (env / "maintenance" / "approvals").glob("APPROVAL-R1-*.json")]
    assert len(docs) == 3 and all(d["consumed"] is True for d in docs)


def test_r1_execute_rolls_back_on_precondition_failure(r1env, monkeypatch, env):
    _approve_all(["a1@edarsa.com.mx", "a2@edarsa.com.mx", "a3@edarsa.com.mx"])
    conn = _fake_sql(monkeypatch, _FakeCursor(6, 7))
    with pytest.raises(G.GovernanceError) as exc:
        R1.execute({"email": "ejecutor@edarsa.com.mx"}, None)
    assert exc.value.code == "R1_PRECONDITION_FAILED" and conn.rolled_back and not conn.committed
    docs = [json.loads(p.read_text()) for p in (env / "maintenance" / "approvals").glob("APPROVAL-R1-*.json")]
    assert all(d.get("consumed") is not True for d in docs)


def test_r1_not_pending_blocks_approval_and_execution(r1env):
    for r in r1env["rows"]:
        r.update(Activo=False, Permitido=False, RequiereAutorizacion=True, NivelAutorizacionRequerido=2)
    assert R1.status({"email": "ejecutor@edarsa.com.mx", "rol": "SUPERADMIN"})["state"] == "RESTAURADO"
    with pytest.raises(G.GovernanceError) as exc:
        R1.approve("SEC_RBAC", {"email": "a1@edarsa.com.mx", "rol": "SUPERADMIN"})
    assert exc.value.status == 409


def test_escalated_recommendations_cover_the_eight_and_never_decide():
    from modules.worker_console import escalated_recommendations as ER
    from modules.worker_console.governance_review import DECISIONS
    assert len(ER.RECOMMENDATIONS) == 8
    for hid, rec in ER.RECOMMENDATIONS.items():
        assert rec["action"] in (*DECISIONS, "MANTENER")
        assert 12 <= len(rec["reason"]) <= 500 and rec["requires"]
    assert ER.recommendation_for("HO-NO-EXISTE") is None
    assert "MANTENER" not in DECISIONS
