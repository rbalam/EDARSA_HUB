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
    cap_spec = tcr.get_domain_capability("WORKER_PREPARED_PACKAGE_EXCHANGE")
    assert cap_spec.required_permission == "RBAC_ADMIN"
    assert cap_spec.approval_required is True
