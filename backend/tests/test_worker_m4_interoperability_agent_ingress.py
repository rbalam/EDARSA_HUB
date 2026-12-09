"""Positive & negative certification tests for M4 Interoperability P0:
- Authenticated ingress client for AGY / GitHub Copilot / EDARSA Copilot Supervisor / ChatGPT
- PREPARED_CHANGE_LIFECYCLE GET lookup by prepared_id, handoff_id, and request_key (solving PREPARED_ID_REQUIRED)
- Non-destructive prepared_id <-> handoff_id association without handoff duplication
- Git HEAD blob source_sha256 validation under dirty shared checkout (Master Data G3B real case)
- Active prepared_changes exposure in resolve_go_context
- Fail-closed negative controls (no secrets, no arbitrary FS, no self-approval, no Production)
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for p in (REPO_ROOT, BACKEND_ROOT, REPO_ROOT / "tools" / "mirror_sync"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from modules.agent_harness import transversal_capability_registry as tcr
from modules.worker_ingress import semantic_capabilities as sc
from modules.worker_ingress import service as wis
from tools.mirror_sync import worker_agent_ingress_client as agy_client
from tools.mirror_sync import worker_cross_domain_handoff as hm
from tools.mirror_sync import worker_lifecycle_recovery as wlr


def _actor(email: str = "ricardo@edarsa.com.mx") -> dict:
    return {
        "id": "8",
        "usuario_id": 8,
        "email": email,
        "role": "SUPERADMINISTRADOR",
        "role_code": "SUPERADMIN",
        "active": True,
        "permissions": ["RBAC_ADMIN", "worker:status", "worker:submit"],
        "scopes": ["worker:status", "worker:submit"],
        "auth_source": "SQL_CANONICAL_RBAC",
    }


def _resolver(actor_map: dict[str, dict]):
    def _resolve(user):
        email = str((user.get("email") if isinstance(user, dict) else user) or "").strip().lower()
        if email not in actor_map:
            raise wlr.GateAuthorizationError("AUTHORIZATION_IDENTITY_UNVERIFIED")
        u = actor_map[email]
        return {
            "usuario_id": int(u["usuario_id"]),
            "email": u["email"],
            "role": u["role"],
            "role_code": u["role_code"],
            "active": True,
            "permissions": ["RBAC_ADMIN", "worker:status", "worker:submit"],
            "rbac_admin": True,
            "has_rbac_admin": True,
            "auth_source": "SQL_CANONICAL_RBAC",
        }
    return _resolve


def _init_git_fixture(tmp_path: Path) -> tuple[Path, Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "Edarsahub_Desarrollo"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Interop Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "interop@edarsa.com.mx"], check=True)
    (repo / "backend" / "modules" / "corporate_filters").mkdir(parents=True)
    (repo / "backend" / "tests").mkdir(parents=True)
    router_file = repo / "backend" / "modules" / "corporate_filters" / "router.py"
    orig_text = "def filter_items(items):\n    return [it for it in items if it.get('id_empresa') is None]\n"
    router_file.write_text(orig_text, encoding="utf-8")
    (repo / "backend" / "tests" / "test_existing_smoke.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "base"], check=True, capture_output=True)
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    orig_sha = hashlib.sha256(orig_text.encode("utf-8")).hexdigest()

    qroot = repo / ".git" / "universal-worker-queue"
    for sub in (
        "drafts", "pending", "processing", "done", "rejected", "results", "published", "runtime",
        "maintenance/handoffs", "maintenance/prepared_changes", "maintenance/file_reservations",
        "maintenance/authorizations", "maintenance/consent_requests",
    ):
        (qroot / sub).mkdir(parents=True, exist_ok=True)
    return repo, qroot, head, orig_sha


def test_positive_prepare_links_handoff_and_get_resolves_by_prepared_id_handoff_id_and_request_key(tmp_path):
    repo, qroot, head, orig_sha = _init_git_fixture(tmp_path)
    actor = _actor()
    resolver = _resolver({actor["email"]: actor})
    t0 = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)

    # 1. Seed existing canonical MASTER_DATA -> WORKER_CONTROL_PLANE handoff (0 duplicates!)
    ho_reg = hm.register_cross_domain_handoff(
        {
            "objective": "Coordinar desbloqueo MASTER_DATA G3B sin duplicar handoff.",
            "bounded_context": "MASTER_DATA",
            "mode": "READ_ONLY",
            "request_key": "MDM-G3B-INTEROP-TEST-R1",
            "constraints": {"target_domain": "WORKER_CONTROL_PLANE", "auto_dispatch": False},
        },
        current_user=actor,
        state_root=qroot,
    )
    hid = ho_reg["handoff_id"]

    # 2. Simulate real Master Data G3B condition: local shared worktree ALREADY has the drafted edit & new test file!
    new_router = "def filter_items(items):\n    return [it for it in items if it.get('id_empresa') is not None]\n"
    new_test = "def test_isolation():\n    assert True\n"
    (repo / "backend/modules/corporate_filters/router.py").write_text(new_router, encoding="utf-8")
    (repo / "backend/tests/test_master_data_g3b_new.py").write_text(new_test, encoding="utf-8")

    # 3. Register package via PREPARE referencing HEAD source_sha256 + existing handoff_id
    prep_req = {
        "objective": "MASTER_DATA G3B P0: aplicar aislamiento fail-closed en corporate_filters/router.py.",
        "bounded_context": "MASTER_DATA",
        "mode": "MUTATION",
        "capability": "PREPARED_CHANGE_LIFECYCLE",
        "constraints": {
            "action": "PREPARE",
            "request_key": "MASTER-DATA-G3B-CORPORATE-FILTERS-ISOLATION-R1",
            "handoff_id": hid,
            "base_head_sha": head,
            "change_spec": [
                {
                    "operation": "write_file",
                    "path": "backend/modules/corporate_filters/router.py",
                    "source_sha256": orig_sha,
                    "overwrite": True,
                    "content": new_router,
                },
                {
                    "operation": "write_file",
                    "path": "backend/tests/test_master_data_g3b_new.py",
                    "overwrite": False,
                    "content": new_test,
                },
            ],
            "verification_tests": ["backend/tests/test_existing_smoke.py"],
            "rollback_plan": "git revert <commit_sha> en Edarsahub_Desarrollo sin tocar Produccion.",
            "reserve_files": True,
            "ttl_minutes": 120,
        },
    }
    created = wlr.register_prepared_change_package(
        prep_req, current_user=actor, state_root=qroot, repo_root=repo, identity_resolver=resolver, now_utc=t0,
    )
    pid = created["prepared_id"]
    assert created["status"] == "PREPARED"
    assert created["handoff_id"] == hid
    assert created["executable"] is False
    assert created["production_allowed"] is False

    # Verify non-destructive bidirectional association on existing handoff (0 duplicates!)
    assert len(hm.list_handoffs(state_root=qroot)) == 1
    ho_after = hm.load_handoff(hid, state_root=qroot)
    assert ho_after["linked_prepared_id"] == pid
    assert ho_after["linked_prepared_sha256"] == created["package_sha256"]
    assert ho_after["linked_prepared_request_key"] == "MASTER-DATA-G3B-CORPORATE-FILTERS-ISOLATION-R1"

    # 4. GET by prepared_id, GET by handoff_id, and GET by request_key all resolve cleanly with live_sha_intact=True!
    g_pid = wlr.get_prepared_change_package(
        pid, current_user=actor, domain="MASTER_DATA", state_root=qroot, repo_root=repo, identity_resolver=resolver, now_utc=t0 + timedelta(minutes=2),
    )
    g_hid = wlr.get_prepared_change_package(
        "", current_user=actor, domain="MASTER_DATA", handoff_id=hid, state_root=qroot, repo_root=repo, identity_resolver=resolver, now_utc=t0 + timedelta(minutes=2),
    )
    g_rk = wlr.get_prepared_change_package(
        "", current_user=actor, domain="MASTER_DATA", request_key="MASTER-DATA-G3B-CORPORATE-FILTERS-ISOLATION-R1", state_root=qroot, repo_root=repo, identity_resolver=resolver, now_utc=t0 + timedelta(minutes=2),
    )
    assert g_pid["prepared_id"] == g_hid["prepared_id"] == g_rk["prepared_id"] == pid
    assert g_pid["resolved_by"] == "prepared_id"
    assert g_hid["resolved_by"] == "handoff_id"
    assert g_rk["resolved_by"] == "request_key"
    assert g_hid["package_sha256"] == created["package_sha256"]
    assert g_hid["live_sha_intact"] is True
    assert g_hid["live_drift_paths"] == []

    # 5. list_active_prepared_changes_for_domain surfaces the active package for get_go_context!
    active_list = wlr.list_active_prepared_changes_for_domain("MASTER_DATA", state_root=qroot, now_utc=t0 + timedelta(minutes=2))
    assert len(active_list) == 1
    assert active_list[0]["prepared_id"] == pid
    assert active_list[0]["handoff_id"] == hid


def test_negative_fail_closed_controls_for_lookup_domain_handoff_fs_and_production(tmp_path):
    repo, qroot, head, orig_sha = _init_git_fixture(tmp_path)
    actor = _actor()
    resolver = _resolver({actor["email"]: actor})

    # 1. GET with no prepared_id, handoff_id, or request_key -> PREPARED_ID_REQUIRED
    with pytest.raises(wlr.GateAuthorizationError, match="PREPARED_ID_REQUIRED"):
        wlr.get_prepared_change_package("", current_user=actor, domain="MASTER_DATA", state_root=qroot, repo_root=repo, identity_resolver=resolver)

    # 2. GET with unknown handoff_id or request_key -> PREPARED_CHANGE_NOT_FOUND
    with pytest.raises(wlr.GateAuthorizationError, match="PREPARED_CHANGE_NOT_FOUND"):
        wlr.get_prepared_change_package("", current_user=actor, domain="MASTER_DATA", handoff_id="HO-NONEXISTENT-1234", state_root=qroot, repo_root=repo, identity_resolver=resolver)
    with pytest.raises(wlr.GateAuthorizationError, match="PREPARED_CHANGE_NOT_FOUND"):
        wlr.get_prepared_change_package("", current_user=actor, domain="MASTER_DATA", request_key="NO-SUCH-REQUEST-KEY", state_root=qroot, repo_root=repo, identity_resolver=resolver)

    # 3. PREPARE referencing non-existent handoff_id fails closed (never creates duplicate handoff)
    with pytest.raises(wlr.GateAuthorizationError, match="PREPARED_HANDOFF_NOT_FOUND"):
        wlr.register_prepared_change_package(
            {
                "objective": "Intentar preparar paquete apuntando a handoff inexistente.",
                "bounded_context": "MASTER_DATA",
                "mode": "MUTATION",
                "constraints": {
                    "action": "PREPARE",
                    "request_key": "MDM-BAD-HANDOFF-R1",
                    "handoff_id": "HO-DOES-NOT-EXIST-9999",
                    "base_head_sha": head,
                    "change_spec": [{"operation": "write_file", "path": "backend/tests/test_new_x.py", "content": "def test_x():\n    assert True\n"}],
                    "verification_tests": ["backend/tests/test_existing_smoke.py"],
                    "rollback_plan": "git revert <commit_sha> en Edarsahub_Desarrollo.",
                },
            },
            current_user=actor, state_root=qroot, repo_root=repo, identity_resolver=resolver,
        )
    assert hm.list_handoffs(state_root=qroot) == []

    # 4. Agent client rejects arbitrary filesystem paths, path traversal, unknown clients, and production_allowed=True
    with pytest.raises(agy_client.AgentIngressError, match="PACKAGE_PATH_OUTSIDE_ALLOWED_ROOTS|PACKAGE_PATH_FORBIDDEN"):
        agy_client.validate_package_file_path("/etc/passwd")
    with pytest.raises(agy_client.AgentIngressError, match="PACKAGE_PATH_OUTSIDE_ALLOWED_ROOTS"):
        agy_client.validate_package_file_path("/app/backend/.env")
    with pytest.raises(agy_client.AgentIngressError, match="PACKAGE_PATH_FORBIDDEN"):
        agy_client.validate_package_file_path("/app/tmp/agent_handoffs/../../../etc/passwd")
    with pytest.raises(agy_client.AgentIngressError, match="AGENT_CLIENT_FORBIDDEN"):
        agy_client.validate_agent_client("UNKNOWN_BOT")
    with pytest.raises(agy_client.AgentIngressError, match="PRODUCTION_FORBIDDEN"):
        agy_client.submit_objective_authenticated({"production_allowed": True}, agent_client="ANTIGRAVITY")

    # 5. Capability catalog & Agent Harness registry expose canonical interoperability metadata
    entry = next(item for item in sc.capability_catalog() if item["code"] == "PREPARED_CHANGE_LIFECYCLE")
    contract = entry.get("contract") or entry
    assert contract["limits"]["get_supports_handoff_id_and_request_key_lookup"] is True
    assert "handoff_id" in contract["action_required_constraints"]["GET"][0]
    assert "SUBMIT" in contract["actions"]
    assert contract["action_modes"]["SUBMIT"] == "MUTATION"
    assert contract["action_required_constraints"]["SUBMIT"] == ["prepared_id", "package_sha256", "authorization_ref"]
    assert contract["limits"]["submit_expands_to_development_mutation_bounded"] is True
    assert contract["submit_example"]["constraints"]["action"] == "SUBMIT"
    cap_spec = tcr.get_domain_capability("WORKER_PREPARED_PACKAGE_EXCHANGE")
    assert cap_spec.required_permission == "RBAC_ADMIN"
    assert cap_spec.approval_required is True


def test_prepare_get_preflight_submit_and_isolated_dispatch_with_staged_after_sha256(tmp_path, monkeypatch):
    """End-to-end unification of PREPARE -> GET -> AUTH -> PREFLIGHT -> SUBMIT -> ISOLATED WORKTREE
    when shared checkout already holds exact after_sha256 while committed HEAD still matches source_sha256.
    Verifies both positive harmonization and strict fail-closed rejection on any drift or tampering.
    """
    from tools.mirror_sync import git_divergence_guard as gdg
    from tools.mirror_sync import universal_job_dispatcher as ujd

    repo, state, head_sha, orig_sha = _init_git_fixture(tmp_path)
    actor = _actor()
    resolver = _resolver({actor["email"]: actor})
    monkeypatch.setattr(wlr, "_validate_authorized_actor_identity", lambda u, **kw: resolver(u))
    monkeypatch.setattr(sc, "_DEV_REPO_ROOT", repo)
    monkeypatch.setattr(wis, "REPO_ROOT", repo)
    monkeypatch.setattr(wis, "STATE_ROOT", state)
    monkeypatch.setattr(wis, "_assert_mutation_rbac", lambda user: None)

    target_rel = "backend/modules/corporate_filters/router.py"
    new_test_rel = "backend/tests/test_master_data_g3b_corporate_filters_isolation.py"
    new_content = "# updated master data router\ndef router():\n    return 'isolated-g3b'\n"
    new_test_content = "def test_g3b_isolation():\n    assert True\n"
    after_sha = hashlib.sha256(new_content.encode("utf-8")).hexdigest()

    # Simulate shared /app checkout already containing exact staged target bytes (router modified + test untracked)
    (repo / target_rel).write_text(new_content, encoding="utf-8")
    (repo / new_test_rel).write_text(new_test_content, encoding="utf-8")

    change_spec = [
        {
            "operation": "write_file",
            "path": target_rel,
            "overwrite": True,
            "source_sha256": orig_sha,
            "content": new_content,
        },
        {
            "operation": "write_file",
            "path": new_test_rel,
            "overwrite": False,
            "content": new_test_content,
        },
    ]

    # 1. PREPARE + GET
    prep = wlr.register_prepared_change_package(
        {
            "objective": "Integrar Master Data G3B sin alterar worktree compartido.",
            "bounded_context": "MASTER_DATA",
            "mode": "MUTATION",
            "capability": "PREPARED_CHANGE_LIFECYCLE",
            "constraints": {
                "action": "PREPARE",
                "request_key": "master-data-g3b-submit-unify",
                "base_head_sha": head_sha,
                "change_spec": change_spec,
                "verification_tests": [new_test_rel],
                "rollback_plan": "Revertir commit G3B en Edarsahub_Desarrollo.",
                "reserve_files": True,
            },
        },
        current_user=actor,
        state_root=state,
        repo_root=repo,
    )
    assert prep["status"] == "PREPARED"
    assert prep["source_sha256"] == {target_rel: orig_sha}
    assert prep["after_sha256"][target_rel] == after_sha

    fetched = wlr.get_prepared_change_package(
        prep["prepared_id"],
        current_user=actor,
        domain="MASTER_DATA",
        state_root=state,
        repo_root=repo,
    )
    assert fetched["live_sha_intact"] is True

    # 2. Materialize valid Gate authorization bound to original HEAD + source_sha256 (no hash substitution)
    auth_ref = "GO-MASTER-DATA-G3B-UNIFY-R1"
    mat = wlr.materialize_gate_authorization(
        gate_id="MASTER-DATA-G3B-UNIFY-R1",
        authorization_id=auth_ref,
        granted_by=actor["email"],
        domains=["MASTER_DATA"],
        allowed_paths=sorted([target_rel, new_test_rel]),
        authorization_classes=["DEVELOPMENT_MUTATION"],
        base_head_sha=head_sha,
        state_root=state,
        production_allowed=False,
    )
    auth_path = Path(mat["authorization_path"])
    auth_doc = json.loads(auth_path.read_text(encoding="utf-8"))
    auth_doc["authorized_operations"] = ["write_file"]
    auth_doc["source_sha256"] = {target_rel: orig_sha}
    auth_path.write_text(json.dumps(auth_doc, indent=2), encoding="utf-8")

    # 3. Authorization revalidation:
    #    - FAILS closed without expected_after_sha256 (backward-compatible strictness)
    deny_no_after = wlr.revalidate_gate_authorization_for_mutation(
        auth_ref,
        domain="MASTER_DATA",
        requested_paths=[target_rel, new_test_rel],
        requested_operations=["write_file"],
        expected_base_head_sha=head_sha,
        state_root=state,
        repo_root=repo,
        verify_live_sha=True,
    )
    assert deny_no_after["authorized"] is False
    assert deny_no_after["reason"] == f"AUTHORIZATION_SOURCE_SHA256_STALE:{target_rel}"

    #    - PASSES with matching expected_after_sha256 while HEAD:<rel> still equals source_sha256
    ok_reval = wlr.revalidate_gate_authorization_for_mutation(
        auth_ref,
        domain="MASTER_DATA",
        requested_paths=[target_rel, new_test_rel],
        requested_operations=["write_file"],
        expected_base_head_sha=head_sha,
        expected_after_sha256={target_rel: after_sha},
        state_root=state,
        repo_root=repo,
        verify_live_sha=True,
    )
    assert ok_reval["authorized"] is True

    #    - FAILS closed with mismatched expected_after_sha256 (unrelated dirty edit)
    deny_wrong_after = wlr.revalidate_gate_authorization_for_mutation(
        auth_ref,
        domain="MASTER_DATA",
        requested_paths=[target_rel, new_test_rel],
        requested_operations=["write_file"],
        expected_base_head_sha=head_sha,
        expected_after_sha256={target_rel: "0" * 64},
        state_root=state,
        repo_root=repo,
        verify_live_sha=True,
    )
    assert deny_wrong_after["authorized"] is False
    assert deny_wrong_after["reason"] == f"AUTHORIZATION_SOURCE_SHA256_STALE:{target_rel}"

    # 4. Canonical SUBMIT payload + preflight_semantic_objective PASSES end-to-end
    submit_payload = agy_client.build_prepared_submit_payload(
        domain="MASTER_DATA",
        prepared_id=prep["prepared_id"],
        package_sha256=prep["package_sha256"],
        authorization_ref=auth_ref,
    )
    pf = wis.preflight_semantic_objective(
        submit_payload,
        current_user=actor,
        enforce_runtime_convergence=False,
    )
    assert pf["ok"] is True, pf
    assert pf["status"] == "PREFLIGHT_READY"
    assert pf["capability"] == "DEVELOPMENT_MUTATION_BOUNDED"
    assert pf["action_count"] == 2
    assert pf["production_allowed"] is False

    # Verify canonical job preserves original HEAD source_sha256 (never swaps to after_sha256)
    expanded = wis._expand_prepared_submission(submit_payload, current_user=actor)
    canonical_job = wis.build_semantic_job(expanded, current_user=actor)
    router_action = next(a for a in canonical_job["actions"] if a["path"] == target_rel)
    assert router_action["source_sha256"] == orig_sha
    test_action = next(a for a in canonical_job["actions"] if a["path"] == new_test_rel)
    assert "source_sha256" not in test_action

    # 5. Isolated worktree dispatcher + git_divergence_guard.mutation_policy:
    #    - Exact matching dirty paths are allowed with local_checkout_refresh_deferred=True
    dirty_paths = [target_rel, new_test_rel, "backend/modules/other_domain/wip.py"]
    matched = ujd._compute_matching_target_dirty_paths(
        repo,
        canonical_job,
        dirty_paths=dirty_paths,
        requested_paths=[target_rel, new_test_rel],
        base_ref=head_sha,
    )
    assert matched == sorted([target_rel, new_test_rel])

    git_state = {
        "current_branch": gdg.DEV_BRANCH,
        "ahead_count": 0,
        "behind_count": 0,
        "worktree_dirty": True,
        "dirty_paths": dirty_paths,
    }
    pol_ok = gdg.mutation_policy(
        git_state,
        requested_paths=[target_rel, new_test_rel],
        isolated_worktree=True,
        matching_target_paths=matched,
    )
    assert pol_ok["allowed"] is True
    assert pol_ok["local_checkout_refresh_deferred"] is True
    assert pol_ok["scope_conflicts"] == []
    assert pol_ok["matching_target_paths"] == sorted([target_rel, new_test_rel])
    assert "backend/modules/other_domain/wip.py" in pol_ok["dirty_paths_preserved"]

    # 6. Negative controls (strict fail-closed):
    #    a) Tampered package_sha256 rejected
    bad_digest_payload = agy_client.build_prepared_submit_payload(
        domain="MASTER_DATA",
        prepared_id=prep["prepared_id"],
        package_sha256="f" * 64,
        authorization_ref=auth_ref,
    )
    pf_bad_digest = wis.preflight_semantic_objective(
        bad_digest_payload,
        current_user=actor,
        enforce_runtime_convergence=False,
    )
    assert pf_bad_digest["ok"] is False
    assert pf_bad_digest["error_code"] == "PREPARED_CHANGE_INTEGRITY_MISMATCH"

    #    b) Unrelated dirty edit on target file fails closed in BOTH builder AND dispatcher/guard!
    (repo / target_rel).write_text("# UNRELATED DRIFT EDIT\n", encoding="utf-8")
    pf_drift = wis.preflight_semantic_objective(
        submit_payload,
        current_user=actor,
        enforce_runtime_convergence=False,
    )
    assert pf_drift["ok"] is False
    assert pf_drift["error_code"] == "PREPARED_CHANGE_SOURCE_DRIFT"

    with pytest.raises(wis.WorkerIngressError, match="SEMANTIC_SOURCE_SHA256_MISMATCH"):
        wis.build_semantic_job(expanded, current_user=actor)

    matched_drift = ujd._compute_matching_target_dirty_paths(
        repo,
        canonical_job,
        dirty_paths=dirty_paths,
        requested_paths=[target_rel, new_test_rel],
        base_ref=head_sha,
    )
    assert target_rel not in matched_drift
    pol_drift = gdg.mutation_policy(
        git_state,
        requested_paths=[target_rel, new_test_rel],
        isolated_worktree=True,
        matching_target_paths=matched_drift,
    )
    assert pol_drift["allowed"] is False
    assert pol_drift["reason"] == "GIT_WORKTREE_CONCURRENT_SCOPE_CONFLICT"
    assert pol_drift["scope_conflicts"] == [target_rel]

    #    c) Restore target_rel, tamper untracked new test file -> fails closed with SEMANTIC_DEV_FILE_ALREADY_EXISTS
    (repo / target_rel).write_text(new_content, encoding="utf-8")
    (repo / new_test_rel).write_text("# DIFFERENT UNTRACKED CONTENT\n", encoding="utf-8")
    with pytest.raises(wis.WorkerIngressError, match="SEMANTIC_DEV_FILE_ALREADY_EXISTS"):
        wis.build_semantic_job(expanded, current_user=actor)

    #    d) Invalid submit constraints helper fails closed
    with pytest.raises(agy_client.AgentIngressError, match="PREPARED_SUBMIT_CONSTRAINTS_INVALID"):
        agy_client.build_prepared_submit_payload(
            domain="MASTER_DATA",
            prepared_id="PREP-X",
            package_sha256="not-a-sha",
            authorization_ref="GO-X",
        )


def test_integrate_releases_own_agent_guard_claim_before_push_and_client_preflight_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify integrate() releases only its own Agent Guard claim right before git push (preventing
    self-blocking on matching staged files in ROOT) and worker_agent_ingress_client uses the canonical
    /api/internal/worker/objectives/preflight route."""
    from tools.mirror_sync import universal_job_dispatcher as ujd

    events: list[tuple[str, str]] = []
    base_sha = "a" * 40
    cand_sha = "b" * 40

    class _FakeProc:
        def __init__(self, returncode: int = 0, stdout: str = "") -> None:
            self.returncode = returncode
            self.stdout = stdout

    monkeypatch.setattr(ujd, "ROOT", tmp_path)
    monkeypatch.setattr(ujd, "resolve_repository_credential_helper", lambda: "!true")
    monkeypatch.setattr(ujd, "compare_and_swap", lambda root, remote_at_start: base_sha)
    monkeypatch.setattr(ujd, "git", lambda *args, **kw: _FakeProc(0, base_sha))
    monkeypatch.setattr(ujd, "validate_commit_scope", lambda *args, **kw: None)

    def _fake_release(jid: str) -> tuple[bool, str]:
        events.append(("release_own_claim", jid))
        return True, "RELEASED"

    def _fake_run(cmd: list[str], **kw) -> _FakeProc:
        if "push" in cmd:
            events.append(("git_push", str(kw.get("cwd"))))
        return _FakeProc(0, "ok")

    monkeypatch.setattr(ujd, "release_agent_guard_claim", _fake_release)
    monkeypatch.setattr(ujd, "run", _fake_run)
    monkeypatch.setattr(
        ujd,
        "post_push_verify",
        lambda wt, sha: {"remote_after_push": sha, "local_after": sha, "ahead_after": 0, "behind_after": 0},
    )

    ok, detail, final_head, evidence = ujd.integrate(
        tmp_path / "wt",
        "agent/worker/SEM-REQUEST-TEST",
        cand_sha,
        base_sha,
        {"backend/modules/corporate_filters/router.py"},
        "SEM-REQUEST-TEST",
        base_sha,
    )
    assert ok is True, detail
    assert final_head == cand_sha
    assert events == [("release_own_claim", "SEM-REQUEST-TEST"), ("git_push", str(tmp_path))]
    assert evidence[-1]["pre_push_own_claim_release"] == "PASS"

    # Fail-closed when own claim release fails unexpectedly
    monkeypatch.setattr(ujd, "release_agent_guard_claim", lambda jid: (False, "AGENT_GUARD_ERROR"))
    ok2, detail2, _, evidence2 = ujd.integrate(
        tmp_path / "wt",
        "agent/worker/SEM-REQUEST-TEST2",
        cand_sha,
        base_sha,
        {"backend/modules/corporate_filters/router.py"},
        "SEM-REQUEST-TEST2",
        base_sha,
    )
    assert ok2 is False
    assert detail2 == "GIT_PUSH_FAILED:pre_push_own_claim_release_failed"
    assert evidence2[-1]["push_attempted"] is False

    # Verify canonical preflight endpoint path in worker_agent_ingress_client
    captured_urls: list[str] = []
    monkeypatch.setattr(
        agy_client,
        "_mint_authenticated_session",
        lambda **kw: ("tok-test", {"email": "ricardo@edarsa.com.mx"}),
    )

    def _fake_http(*, method: str, url: str, token: str, payload=None, timeout: int = 30):
        captured_urls.append(f"{method} {url}")
        return {"ok": True, "status": "PREFLIGHT_READY"}

    monkeypatch.setattr(agy_client, "_http_json", _fake_http)
    res = agy_client.preflight_objective_authenticated(
        {"objective": "test", "bounded_context": "MASTER_DATA", "mode": "READ_ONLY"},
        agent_client="ANTIGRAVITY",
        actor_email="ricardo@edarsa.com.mx",
        backend_url="http://127.0.0.1:8001",
    )
    assert res["ok"] is True
    assert captured_urls == ["POST http://127.0.0.1:8001/api/internal/worker/objectives/preflight"]


def test_prepared_submit_multiop_same_file_staged_reconciliation_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Parity between PREPARED GET (live_sha_intact=True) and SUBMIT for chained multi-op
    replace_text edits on a single file whose shared checkout already holds the final staged bytes.
    """
    from modules.worker_ingress import semantic_capabilities as sc
    from modules.worker_ingress import service as wis
    from tools.mirror_sync import worker_agent_ingress_client as agy_client
    from tools.mirror_sync import worker_lifecycle_recovery as lr

    repo = tmp_path / "repo"
    qroot = repo / ".git" / "universal-worker-queue"
    target_rel = "backend/modules/catalogos/multiop_reconcile_sample.py"
    test_rel = "backend/tests/test_worker_m4_interoperability_agent_ingress.py"

    (repo / "backend/modules/catalogos").mkdir(parents=True)
    (repo / "backend/tests").mkdir(parents=True)
    initial_text = (
        '"""Multi-op staged reconciliation sample."""\n'
        "STEP_ONE = 1\n"
        "STEP_TWO = 2\n"
        "STEP_THREE = 3\n"
    )
    (repo / target_rel).write_text(initial_text, encoding="utf-8")
    (repo / test_rel).write_text("def test_placeholder():\n    assert True\n", encoding="utf-8")

    subprocess.run(["git", "init", "-b", "Edarsahub_Desarrollo", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@edarsa.com.mx"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", target_rel, test_rel], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "base"], check=True, capture_output=True)
    head_sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

    # Build 3 chained replace_text ops on the SAME file with exact sequential source_sha256
    step1_text = initial_text.replace("STEP_ONE = 1", "STEP_ONE = 10", 1)
    step2_text = step1_text.replace("STEP_TWO = 2", "STEP_TWO = 20", 1)
    final_text = step2_text.replace("STEP_THREE = 3", "STEP_THREE = 30", 1)

    sha0 = hashlib.sha256(initial_text.encode("utf-8")).hexdigest()
    sha1 = hashlib.sha256(step1_text.encode("utf-8")).hexdigest()
    sha2 = hashlib.sha256(step2_text.encode("utf-8")).hexdigest()
    sha_final = hashlib.sha256(final_text.encode("utf-8")).hexdigest()

    change_spec = [
        {
            "operation": "replace_text",
            "path": target_rel,
            "source_sha256": sha0,
            "old_text": "STEP_ONE = 1",
            "replacement": "STEP_ONE = 10",
            "expected_occurrences": 1,
        },
        {
            "operation": "replace_text",
            "path": target_rel,
            "source_sha256": sha1,
            "old_text": "STEP_TWO = 2",
            "replacement": "STEP_TWO = 20",
            "expected_occurrences": 1,
        },
        {
            "operation": "replace_text",
            "path": target_rel,
            "source_sha256": sha2,
            "old_text": "STEP_THREE = 3",
            "replacement": "STEP_THREE = 30",
            "expected_occurrences": 1,
        },
    ]

    # Stage exact final target bytes in the shared checkout (HEAD still holds initial_text)
    (repo / target_rel).write_text(final_text, encoding="utf-8")

    monkeypatch.setattr(sc, "_DEV_REPO_ROOT", repo)
    monkeypatch.setattr(wis, "REPO_ROOT", repo)
    monkeypatch.setattr(wis, "STATE_ROOT", qroot)

    actor = {
        "usuario_id": 8,
        "email": "ricardo@edarsa.com.mx",
        "role_code": "SUPERADMIN",
        "permissions": ["RBAC_ADMIN", "WORKER_ADMIN"],
        "scopes": ["worker:status", "worker:submit"],
    }
    monkeypatch.setattr(lr, "_validate_authorized_actor_identity", lambda _u, identity_resolver=None: dict(actor))
    monkeypatch.setattr(wis, "_assert_mutation_rbac", lambda _u: None)

    prep_req = {
        "objective": "Multi-op staged reconciliation parity test",
        "bounded_context": "MASTER_DATA",
        "mode": "MUTATION",
        "capability": "PREPARED_CHANGE_LIFECYCLE",
        "constraints": {
            "action": "PREPARE",
            "request_key": "MULTIOP-RECONCILE-PARITY-V1",
            "base_head_sha": head_sha,
            "ttl_minutes": 120,
            "rollback_plan": "Revert single commit on Edarsahub_Desarrollo; never touch Production.",
            "verification_tests": [test_rel],
            "change_spec": change_spec,
        },
    }
    prep = lr.register_prepared_change_package(
        prep_req,
        current_user=actor,
        state_root=qroot,
        repo_root=repo,
    )
    assert prep["after_sha256"][target_rel] == sha_final

    fetched = lr.get_prepared_change_package(
        prep["prepared_id"],
        current_user=actor,
        domain="MASTER_DATA",
        state_root=qroot,
        repo_root=repo,
    )
    assert fetched["live_sha_intact"] is True

    # Materialize exact gate authorization bound to HEAD source_sha256
    auth_ref = "GO-MULTIOP-RECONCILE-R1"
    mat = lr.materialize_gate_authorization(
        gate_id="MULTIOP-RECONCILE-R1",
        authorization_id=auth_ref,
        granted_by=actor["email"],
        domains=["MASTER_DATA"],
        allowed_paths=[target_rel],
        authorization_classes=["DEVELOPMENT_MUTATION"],
        base_head_sha=head_sha,
        state_root=qroot,
        production_allowed=False,
    )
    auth_path = Path(mat["authorization_path"])
    auth_doc = json.loads(auth_path.read_text(encoding="utf-8"))
    auth_doc["authorized_operations"] = ["replace_text"]
    auth_doc["source_sha256"] = {target_rel: sha0}
    auth_path.write_text(json.dumps(auth_doc, indent=2), encoding="utf-8")

    # 1. Positive: SUBMIT preflight + build_semantic_job succeed on 3-op chained edits
    submit_payload = agy_client.build_prepared_submit_payload(
        domain="MASTER_DATA",
        prepared_id=prep["prepared_id"],
        package_sha256=prep["package_sha256"],
        authorization_ref=auth_ref,
    )
    pf_ok = wis.preflight_semantic_objective(
        submit_payload,
        current_user=actor,
        enforce_runtime_convergence=False,
    )
    assert pf_ok["ok"] is True, pf_ok

    expanded = {
        "objective": "Multi-op staged reconciliation parity test",
        "bounded_context": "MASTER_DATA",
        "mode": "MUTATION",
        "capability": "DEVELOPMENT_MUTATION_BOUNDED",
        "constraints": {
            "authorization_ref": auth_ref,
            "change_spec": change_spec,
            "verification_tests": [test_rel],
        },
    }
    built = wis.build_semantic_job(expanded, current_user=actor)
    assert len(built["actions"]) == 3
    assert [a["source_sha256"] for a in built["actions"]] == [sha0, sha1, sha2]

    # 2. Negative: partial staged disk (after op 1 only, not final op 3) fails closed
    (repo / target_rel).write_text(step1_text, encoding="utf-8")
    with pytest.raises(wis.WorkerIngressError, match="SEMANTIC_SOURCE_SHA256_MISMATCH"):
        wis.build_semantic_job(expanded, current_user=actor)

    # 3. Negative: unrelated dirty drift on disk fails closed
    (repo / target_rel).write_text(final_text + "# UNRELATED_DRIFT\n", encoding="utf-8")
    with pytest.raises(wis.WorkerIngressError, match="SEMANTIC_SOURCE_SHA256_MISMATCH"):
        wis.build_semantic_job(expanded, current_user=actor)

    # 4. Negative: tampered intermediate source_sha256 on op 2 fails closed even with exact final disk
    (repo / target_rel).write_text(final_text, encoding="utf-8")
    bad_chain = [dict(c) for c in change_spec]
    bad_chain[1]["source_sha256"] = "0" * 64
    bad_expanded = {
        **expanded,
        "constraints": {
            **expanded["constraints"],
            "change_spec": bad_chain,
        },
    }
    with pytest.raises(wis.WorkerIngressError, match="SEMANTIC_SOURCE_SHA256_MISMATCH"):
        wis.build_semantic_job(bad_expanded, current_user=actor)
