"""Hermetic tests for WK70-AAP-07A / AAP-07B:
- Preventive file reservations (TTL, SHA-256, Agent Guard conflict, idempotency, safe release)
- Non-executable PREPARED change package exchange (SHA-256 digest, prepublish parity, recovery by ID)
- Defense-in-depth guarantee that PREPARED packages are NEVER recovered as executable drafts
- Canonical Worker Ingress & MCP wiring (6 MCP tools preserved; zero parallel infrastructure)
"""

from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

ROOT_DIR = Path(__file__).resolve().parents[2]
for candidate in (ROOT_DIR, ROOT_DIR / "backend", ROOT_DIR / "tools" / "mirror_sync"):
    s = str(candidate)
    if s not in sys.path:
        sys.path.insert(0, s)

from modules.worker_ingress import semantic_capabilities as sem_caps  # noqa: E402
from modules.worker_ingress import service as ingress_service  # noqa: E402
from tools.mirror_sync import worker_lifecycle_recovery as wlr  # noqa: E402


def _extract_mcp_tool_names() -> list[str]:
    server_src = (ROOT_DIR / "backend" / "modules" / "worker_mcp" / "server.py").read_text(encoding="utf-8")
    tree = ast.parse(server_src)
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "TOOL_REQUIRED_SCOPES":
            if isinstance(node.value, ast.Dict):
                return [k.value for k in node.value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)]
    return []


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _init_hermetic_repo(tmp_path: Path) -> tuple[Path, Path, str, str, str]:
    """Create a tiny hermetic git repository with one target python file and one dummy test file."""
    repo_root = tmp_path / "repo"
    repo_root.mkdir(parents=True, exist_ok=True)
    state_root = tmp_path / "queue"
    for sub in ("drafts", "pending", "processing", "done", "results", "rejected", "maintenance"):
        (state_root / sub).mkdir(parents=True, exist_ok=True)

    target_rel = "backend/modules/worker_ingress/sample_aap07_target.py"
    test_rel = "backend/tests/test_sample_aap07_dummy.py"
    (repo_root / target_rel).parent.mkdir(parents=True, exist_ok=True)
    (repo_root / test_rel).parent.mkdir(parents=True, exist_ok=True)

    initial_code = '"""Sample module for AAP-07 tests."""\n\nVALUE = 1\n'
    (repo_root / target_rel).write_text(initial_code, encoding="utf-8")
    (repo_root / test_rel).write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    subprocess.run(["git", "-C", str(repo_root), "init", "-b", "Edarsahub_Desarrollo"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_root), "config", "user.email", "test@edarsa.com.mx"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_root), "config", "user.name", "EDARSA Test"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_root), "add", target_rel, test_rel], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo_root), "commit", "-m", "init hermetic repo"], check=True, capture_output=True)
    head_sha = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip().lower()
    target_sha = _sha256_bytes(initial_code.encode("utf-8"))
    return repo_root, state_root, head_sha, target_rel, target_sha


def _actor_resolver(users_by_email: dict[str, dict[str, Any]]):
    def _resolve(email: str) -> dict[str, Any]:
        key = str(email or "").strip().lower()
        if key not in users_by_email:
            raise ValueError(f"UNKNOWN_USER:{key}")
        return dict(users_by_email[key])

    return _resolve


USERS: dict[str, dict[str, Any]] = {
    "dev1@edarsa.com.mx": {
        "email": "dev1@edarsa.com.mx",
        "usuario_id": 101,
        "role": "ADMIN",
        "role_code": "ADMIN",
        "active": True,
        "can_mutate": True,
        "permissions": ["rbac_admin", "worker:submit", "worker:status"],
        "scopes": ["worker:submit", "worker:status"],
    },
    "dev2@edarsa.com.mx": {
        "email": "dev2@edarsa.com.mx",
        "usuario_id": 102,
        "role": "ADMIN",
        "role_code": "ADMIN",
        "active": True,
        "can_mutate": True,
        "permissions": ["rbac_admin", "worker:submit", "worker:status"],
        "scopes": ["worker:submit", "worker:status"],
    },
    "superadmin@edarsa.com.mx": {
        "email": "superadmin@edarsa.com.mx",
        "usuario_id": 1,
        "role": "SUPERADMIN",
        "role_code": "SUPERADMIN",
        "active": True,
        "can_mutate": True,
        "permissions": ["rbac_admin", "worker:submit", "worker:status"],
        "scopes": ["worker:submit", "worker:status"],
    },
    "viewer@edarsa.com.mx": {
        "email": "viewer@edarsa.com.mx",
        "usuario_id": 205,
        "role": "CONSULTA",
        "role_code": "CONSULTA",
        "active": True,
        "can_mutate": False,
        "permissions": ["worker:status"],
        "scopes": ["worker:status"],
    },
}


def _sample_change_spec(target_rel: str, target_sha: str, new_value: int = 2) -> list[dict[str, Any]]:
    return [
        {
            "operation": "replace_text",
            "path": target_rel,
            "source_sha256": target_sha,
            "old_text": "VALUE = 1\n",
            "replacement": f"VALUE = {new_value}\n",
            "expected_occurrences": 1,
        }
    ]


# ---------------------------------------------------------------------------
# AAP-07A: Preventive File Reservations
# ---------------------------------------------------------------------------


def test_aap07a_reservation_lifecycle_idempotency_conflicts_ttl_and_safe_release(tmp_path: Path):
    repo_root, state_root, head_sha, target_rel, target_sha = _init_hermetic_repo(tmp_path)
    resolver = _actor_resolver(USERS)
    t0 = datetime(2026, 11, 29, 1, 0, 0, tzinfo=timezone.utc)

    req = {
        "bounded_context": "WORKER_CONTROL_PLANE",
        "constraints": {
            "request_key": "aap07-res-1",
            "paths": [target_rel],
            "source_sha256": {target_rel: target_sha},
            "base_head_sha": head_sha,
            "ttl_minutes": 30,
        },
    }

    # 1. Dry-run preflight writes nothing
    pf = wlr.reserve_files_preventively(
        req,
        current_user=USERS["dev1@edarsa.com.mx"],
        state_root=state_root,
        repo_root=repo_root,
        identity_resolver=resolver,
        now_utc=t0,
        dry_run=True,
    )
    assert pf["ok"] is True
    assert pf["status"] == "PREFLIGHT_READY"
    assert not (state_root / "maintenance" / "file_reservations").exists()

    # 2. Acquire reservation (stored under maintenance/file_reservations, NEVER drafts/)
    res = wlr.reserve_files_preventively(
        req,
        current_user=USERS["dev1@edarsa.com.mx"],
        state_root=state_root,
        repo_root=repo_root,
        identity_resolver=resolver,
        now_utc=t0,
    )
    assert res["status"] == "ACTIVE"
    assert res["duplicate_prevented"] is False
    assert res["executable"] is False
    assert res["prepared_only"] is True
    assert res["production_allowed"] is False
    assert res["production_touched"] is False
    assert res["source_sha256"][target_rel] == target_sha
    assert res["base_head_sha"] == head_sha
    assert list((state_root / "drafts").glob("*.json")) == []
    assert (state_root / "maintenance" / "file_reservations" / f"{res['reservation_id']}.json").is_file()

    # 3. Idempotent replay returns EXISTS without creating a duplicate file
    replay = wlr.reserve_files_preventively(
        req,
        current_user=USERS["dev1@edarsa.com.mx"],
        state_root=state_root,
        repo_root=repo_root,
        identity_resolver=resolver,
        now_utc=t0 + timedelta(minutes=1),
    )
    assert replay["status"] == "EXISTS"
    assert replay["duplicate_prevented"] is True
    assert replay["reservation_id"] == res["reservation_id"]

    # 4. Same key with scope drift fails closed
    drift_req = {
        "bounded_context": "WORKER_CONTROL_PLANE",
        "constraints": {
            "request_key": "aap07-res-1",
            "paths": [target_rel, "backend/tests/test_sample_aap07_dummy.py"],
            "ttl_minutes": 30,
        },
    }
    with pytest.raises(wlr.GateAuthorizationConflictError, match="RESERVATION_CONFLICT_SCOPE_DRIFT"):
        wlr.reserve_files_preventively(
            drift_req,
            current_user=USERS["dev1@edarsa.com.mx"],
            state_root=state_root,
            repo_root=repo_root,
            identity_resolver=resolver,
            now_utc=t0 + timedelta(minutes=2),
        )

    # 5. Another agent/domain attempting to reserve the same file fails with conflict
    other_req = {
        "bounded_context": "COMERCIAL",
        "constraints": {
            "request_key": "other-domain-res",
            "paths": [target_rel],
            "ttl_minutes": 20,
        },
    }
    with pytest.raises(wlr.GateAuthorizationConflictError, match="FILE_RESERVATION_CONFLICT"):
        wlr.reserve_files_preventively(
            other_req,
            current_user=USERS["dev2@edarsa.com.mx"],
            state_root=state_root,
            repo_root=repo_root,
            identity_resolver=resolver,
            now_utc=t0 + timedelta(minutes=2),
        )

    # 6. Read-only inspection reports active reservation and conflict
    insp = wlr.inspect_file_reservations(
        paths=[target_rel],
        reservation_id=res["reservation_id"],
        state_root=state_root,
        now_utc=t0 + timedelta(minutes=5),
    )
    assert insp["found"] is True
    assert insp["has_conflicts"] is True
    assert insp["active_count"] == 1
    assert insp["reservation"]["reservation_id"] == res["reservation_id"]

    # 7. Non-owner non-SUPERADMIN cannot release
    with pytest.raises(wlr.GateAuthorizationError, match="RESERVATION_RELEASE_FORBIDDEN"):
        wlr.release_file_reservation(
            res["reservation_id"],
            domain="WORKER_CONTROL_PLANE",
            reason="Unauthorized release attempt",
            current_user=USERS["dev2@edarsa.com.mx"],
            state_root=state_root,
            identity_resolver=resolver,
            now_utc=t0 + timedelta(minutes=6),
        )

    # 8. Owner releases safely; replay returns ALREADY_RELEASED; other domain is now unblocked
    rel_out = wlr.release_file_reservation(
        res["reservation_id"],
        domain="WORKER_CONTROL_PLANE",
        reason="Preparation handed off cleanly",
        current_user=USERS["dev1@edarsa.com.mx"],
        state_root=state_root,
        identity_resolver=resolver,
        now_utc=t0 + timedelta(minutes=7),
    )
    assert rel_out["status"] == "RELEASED"
    assert rel_out["duplicate_prevented"] is False

    rel_again = wlr.release_file_reservation(
        res["reservation_id"],
        domain="WORKER_CONTROL_PLANE",
        reason="Idempotent repeat release",
        current_user=USERS["dev1@edarsa.com.mx"],
        state_root=state_root,
        identity_resolver=resolver,
        now_utc=t0 + timedelta(minutes=8),
    )
    assert rel_again["status"] == "ALREADY_RELEASED"
    assert rel_again["duplicate_prevented"] is True

    # 9. Other domain acquires reservation after release, then TTL expiration unblocks next owner
    res2 = wlr.reserve_files_preventively(
        other_req,
        current_user=USERS["dev2@edarsa.com.mx"],
        state_root=state_root,
        repo_root=repo_root,
        identity_resolver=resolver,
        now_utc=t0 + timedelta(minutes=9),
    )
    assert res2["status"] == "ACTIVE"

    # SUPERADMIN can also release someone else's reservation if needed; first check TTL expiry auto-unblock
    after_ttl = t0 + timedelta(minutes=40)
    insp_expired = wlr.inspect_file_reservations(
        reservation_id=res2["reservation_id"],
        state_root=state_root,
        now_utc=after_ttl,
    )
    assert insp_expired["reservation"]["status"] == "EXPIRED"
    assert insp_expired["reservation"]["active"] is False

    res3 = wlr.reserve_files_preventively(
        req,
        current_user=USERS["dev1@edarsa.com.mx"],
        state_root=state_root,
        repo_root=repo_root,
        identity_resolver=resolver,
        now_utc=after_ttl,
    )
    assert res3["status"] == "ACTIVE"
    assert res3["reservation_id"] != res["reservation_id"]

    # SUPERADMIN safe override release
    sa_rel = wlr.release_file_reservation(
        res3["reservation_id"],
        domain="WORKER_CONTROL_PLANE",
        reason="Superadmin emergency release",
        current_user=USERS["superadmin@edarsa.com.mx"],
        state_root=state_root,
        identity_resolver=resolver,
        now_utc=after_ttl + timedelta(minutes=1),
    )
    assert sa_rel["status"] == "RELEASED"


def test_aap07a_reservation_blocks_on_agent_guard_claim_and_invalid_inputs(tmp_path: Path):
    repo_root, state_root, head_sha, target_rel, target_sha = _init_hermetic_repo(tmp_path)
    resolver = _actor_resolver(USERS)
    t0 = datetime(2026, 11, 29, 1, 0, 0, tzinfo=timezone.utc)

    # Insufficient RBAC rejected fail-closed
    with pytest.raises(wlr.GateAuthorizationError, match="AUTHORIZATION_RBAC_ADMIN_REQUIRED"):
        wlr.reserve_files_preventively(
            {
                "bounded_context": "WORKER_CONTROL_PLANE",
                "constraints": {
                    "request_key": "unauth-rbac-res",
                    "paths": [target_rel],
                    "ttl_minutes": 15,
                },
            },
            current_user=USERS["viewer@edarsa.com.mx"],
            state_root=state_root,
            repo_root=repo_root,
            identity_resolver=resolver,
            now_utc=t0,
        )

    # Stale SHA-256 rejected
    with pytest.raises(wlr.GateAuthorizationError, match="RESERVATION_SOURCE_SHA256_STALE"):
        wlr.reserve_files_preventively(
            {
                "bounded_context": "WORKER_CONTROL_PLANE",
                "constraints": {
                    "request_key": "stale-sha-res",
                    "paths": [target_rel],
                    "source_sha256": {target_rel: "0" * 64},
                    "ttl_minutes": 15,
                },
            },
            current_user=USERS["dev1@edarsa.com.mx"],
            state_root=state_root,
            repo_root=repo_root,
            identity_resolver=resolver,
            now_utc=t0,
        )

    # Wildcard and production_allowed rejected
    with pytest.raises(wlr.GateAuthorizationError, match="RESERVATION_PATH_NOT_EXACT"):
        wlr.reserve_files_preventively(
            {
                "bounded_context": "WORKER_CONTROL_PLANE",
                "constraints": {"request_key": "wild-res", "paths": ["backend/modules/*"], "ttl_minutes": 15},
            },
            current_user=USERS["dev1@edarsa.com.mx"],
            state_root=state_root,
            repo_root=repo_root,
            identity_resolver=resolver,
            now_utc=t0,
        )

    with pytest.raises(wlr.GateAuthorizationError, match="PRODUCTION_AUTHORIZATION_FORBIDDEN"):
        wlr.reserve_files_preventively(
            {
                "bounded_context": "WORKER_CONTROL_PLANE",
                "production_allowed": True,
                "constraints": {"request_key": "prod-res", "paths": [target_rel], "ttl_minutes": 15},
            },
            current_user=USERS["dev1@edarsa.com.mx"],
            state_root=state_root,
            repo_root=repo_root,
            identity_resolver=resolver,
            now_utc=t0,
        )

    # Active Agent Guard claim blocks reservation
    claims_dir = repo_root / ".git" / "agent-guard" / "claims"
    claims_dir.mkdir(parents=True, exist_ok=True)
    claim_file = claims_dir / "claim-active.json"
    claim_file.write_text(
        json.dumps(
            {
                "claim_id": "CLAIM-ACTIVE-1",
                "status": "ACTIVE",
                "paths": [target_rel],
                "expires_at_utc": (t0 + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(wlr.GateAuthorizationConflictError, match="AGENT_GUARD_CLAIM_CONFLICT"):
        wlr.reserve_files_preventively(
            {
                "bounded_context": "WORKER_CONTROL_PLANE",
                "constraints": {
                    "request_key": "blocked-by-guard",
                    "paths": [target_rel],
                    "base_head_sha": head_sha,
                    "ttl_minutes": 15,
                },
            },
            current_user=USERS["dev1@edarsa.com.mx"],
            state_root=state_root,
            repo_root=repo_root,
            identity_resolver=resolver,
            now_utc=t0,
        )

    # Expired Agent Guard claim no longer blocks
    res = wlr.reserve_files_preventively(
        {
            "bounded_context": "WORKER_CONTROL_PLANE",
            "constraints": {
                "request_key": "after-guard-expiry",
                "paths": [target_rel],
                "source_sha256": {target_rel: target_sha},
                "base_head_sha": head_sha,
                "ttl_minutes": 15,
            },
        },
        current_user=USERS["dev1@edarsa.com.mx"],
        state_root=state_root,
        repo_root=repo_root,
        identity_resolver=resolver,
        now_utc=t0 + timedelta(minutes=25),
    )
    assert res["status"] == "ACTIVE"


# ---------------------------------------------------------------------------
# AAP-07B: Non-Executable PREPARED Change Package Exchange
# ---------------------------------------------------------------------------


def test_aap07b_prepared_change_lifecycle_integrity_drift_and_release(tmp_path: Path):
    repo_root, state_root, head_sha, target_rel, target_sha = _init_hermetic_repo(tmp_path)
    resolver = _actor_resolver(USERS)
    t0 = datetime(2026, 11, 29, 1, 15, 0, tzinfo=timezone.utc)

    prep_req = {
        "bounded_context": "WORKER_CONTROL_PLANE",
        "objective": "Prepare bounded change package for safe cross-agent review without publishing",
        "constraints": {
            "action": "PREPARE",
            "request_key": "aap07-prep-1",
            "base_head_sha": head_sha,
            "change_spec": _sample_change_spec(target_rel, target_sha, new_value=2),
            "verification_tests": ["backend/tests/test_sample_aap07_dummy.py"],
            "rollback_plan": "Revert bounded commit or restore VALUE = 1 via Worker V4.",
            "ttl_minutes": 60,
            "reserve_files": True,
        },
    }

    # 1. Preflight validates everything with zero disk writes
    pf = wlr.preflight_prepared_change_lifecycle(
        prep_req,
        current_user=USERS["dev1@edarsa.com.mx"],
        state_root=state_root,
        repo_root=repo_root,
        identity_resolver=resolver,
        now_utc=t0,
    )
    assert pf["ok"] is True
    assert pf["status"] == "PREFLIGHT_READY"
    assert pf["executable"] is False
    assert pf["prepared_only"] is True
    assert not (state_root / "maintenance" / "prepared_changes").exists()
    assert not (state_root / "maintenance" / "file_reservations").exists()

    # 2. Register PREPARED package + linked preventive file reservation
    created = wlr.register_prepared_change_package(
        prep_req,
        current_user=USERS["dev1@edarsa.com.mx"],
        state_root=state_root,
        repo_root=repo_root,
        identity_resolver=resolver,
        now_utc=t0,
    )
    assert created["status"] == "PREPARED"
    assert created["executable"] is False
    assert created["prepared_only"] is True
    assert created["auto_published"] is False
    assert created["production_allowed"] is False
    assert created["production_touched"] is False
    assert created["reservation_id"] is not None
    assert len(created["package_sha256"]) == 64
    assert created["source_sha256"][target_rel] == target_sha
    assert created["after_sha256"][target_rel] != target_sha
    assert list((state_root / "drafts").glob("*.json")) == []
    assert (state_root / "maintenance" / "prepared_changes" / f"{created['prepared_id']}.json").is_file()

    # 3. Idempotent replay returns EXISTS with same package_sha256 & prepared_id
    replay = wlr.register_prepared_change_package(
        prep_req,
        current_user=USERS["dev1@edarsa.com.mx"],
        state_root=state_root,
        repo_root=repo_root,
        identity_resolver=resolver,
        now_utc=t0 + timedelta(minutes=1),
    )
    assert replay["status"] == "EXISTS"
    assert replay["duplicate_prevented"] is True
    assert replay["prepared_id"] == created["prepared_id"]
    assert replay["package_sha256"] == created["package_sha256"]

    # 4. Same request_key with modified change_spec fails closed with drift conflict
    drifted = {
        **prep_req,
        "constraints": {
            **prep_req["constraints"],
            "change_spec": _sample_change_spec(target_rel, target_sha, new_value=99),
        },
    }
    with pytest.raises(wlr.GateAuthorizationConflictError, match="PREPARED_CHANGE_CONFLICT_DRIFT"):
        wlr.register_prepared_change_package(
            drifted,
            current_user=USERS["dev1@edarsa.com.mx"],
            state_root=state_root,
            repo_root=repo_root,
            identity_resolver=resolver,
            now_utc=t0 + timedelta(minutes=2),
        )

    # 5. Another authorized agent in a different domain cannot prepare on the reserved path
    other_prep = {
        "bounded_context": "COMERCIAL",
        "objective": "Competing agent tries to prepare a change on an already reserved file",
        "constraints": {
            "action": "PREPARE",
            "request_key": "other-agent-prep",
            "base_head_sha": head_sha,
            "change_spec": _sample_change_spec(target_rel, target_sha, new_value=3),
            "verification_tests": ["backend/tests/test_sample_aap07_dummy.py"],
            "rollback_plan": "Revert competing change cleanly.",
            "ttl_minutes": 30,
            "reserve_files": False,
        },
    }
    with pytest.raises(wlr.GateAuthorizationConflictError, match="FILE_RESERVATION_CONFLICT"):
        wlr.register_prepared_change_package(
            other_prep,
            current_user=USERS["dev2@edarsa.com.mx"],
            state_root=state_root,
            repo_root=repo_root,
            identity_resolver=resolver,
            now_utc=t0 + timedelta(minutes=2),
        )

    # 6. Authorized peer agent recovers package by ID with cryptographic SHA-256 verification
    fetched = wlr.get_prepared_change_package(
        created["prepared_id"],
        current_user=USERS["dev2@edarsa.com.mx"],
        domain="WORKER_CONTROL_PLANE",
        state_root=state_root,
        repo_root=repo_root,
        identity_resolver=resolver,
        now_utc=t0 + timedelta(minutes=3),
    )
    assert fetched["found"] is True
    assert fetched["executable"] is False
    assert fetched["prepared_only"] is True
    assert fetched["package_sha256"] == created["package_sha256"]
    assert fetched["live_sha_intact"] is True
    assert fetched["live_drift_paths"] == []
    assert fetched["change_spec"] == prep_req["constraints"]["change_spec"]

    # 7. Foreign domain lookup fails closed
    with pytest.raises(wlr.GateAuthorizationError, match="PREPARED_DOMAIN_MISMATCH"):
        wlr.get_prepared_change_package(
            created["prepared_id"],
            current_user=USERS["dev2@edarsa.com.mx"],
            domain="COMERCIAL",
            state_root=state_root,
            repo_root=repo_root,
            identity_resolver=resolver,
            now_utc=t0 + timedelta(minutes=3),
        )

    # 8. Live file drift is detected cleanly on GET
    (repo_root / target_rel).write_text('"""Sample module for AAP-07 tests."""\n\nVALUE = 42\n', encoding="utf-8")
    fetched_drifted = wlr.get_prepared_change_package(
        created["prepared_id"],
        current_user=USERS["dev2@edarsa.com.mx"],
        domain="WORKER_CONTROL_PLANE",
        state_root=state_root,
        repo_root=repo_root,
        identity_resolver=resolver,
        now_utc=t0 + timedelta(minutes=4),
    )
    assert fetched_drifted["live_sha_intact"] is False
    assert fetched_drifted["live_drift_paths"] == [target_rel]

    # 9. On-disk tampering fails closed with cryptographic mismatch
    pkg_file = state_root / "maintenance" / "prepared_changes" / f"{created['prepared_id']}.json"
    orig_raw = pkg_file.read_text(encoding="utf-8")
    tampered = json.loads(orig_raw)
    tampered["objective"] = "Tampered objective after sealing"
    pkg_file.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(wlr.GateAuthorizationError, match="PREPARED_CHANGE_INTEGRITY_MISMATCH"):
        wlr.get_prepared_change_package(
            created["prepared_id"],
            current_user=USERS["dev2@edarsa.com.mx"],
            domain="WORKER_CONTROL_PLANE",
            state_root=state_root,
            repo_root=repo_root,
            identity_resolver=resolver,
            now_utc=t0 + timedelta(minutes=4),
        )
    pkg_file.write_text(orig_raw, encoding="utf-8")

    # 10. Safe release of PREPARED package also releases its linked file reservation
    rel = wlr.release_prepared_change_package(
        created["prepared_id"],
        domain="WORKER_CONTROL_PLANE",
        reason="Superseded after live file update",
        current_user=USERS["dev1@edarsa.com.mx"],
        release_reservation=True,
        state_root=state_root,
        identity_resolver=resolver,
        now_utc=t0 + timedelta(minutes=5),
    )
    assert rel["status"] == "RELEASED"
    assert rel["executable"] is False
    assert rel["reservation_release"]["status"] == "RELEASED"

    insp_after = wlr.inspect_file_reservations(
        reservation_id=created["reservation_id"],
        state_root=state_root,
        now_utc=t0 + timedelta(minutes=6),
    )
    assert insp_after["reservation"]["status"] == "RELEASED"
    assert insp_after["active_count"] == 0


def test_aap07b_rejects_broken_python_syntax_via_prepublish_parity(tmp_path: Path):
    repo_root, state_root, head_sha, target_rel, target_sha = _init_hermetic_repo(tmp_path)
    resolver = _actor_resolver(USERS)

    bad_req = {
        "bounded_context": "WORKER_CONTROL_PLANE",
        "objective": "Attempt to prepare invalid python syntax that prepublish must reject",
        "constraints": {
            "action": "PREPARE",
            "request_key": "aap07-bad-syntax",
            "base_head_sha": head_sha,
            "change_spec": [
                {
                    "operation": "replace_text",
                    "path": target_rel,
                    "source_sha256": target_sha,
                    "old_text": "VALUE = 1\n",
                    "replacement": "def broken(:\n",
                    "expected_occurrences": 1,
                }
            ],
            "verification_tests": ["backend/tests/test_sample_aap07_dummy.py"],
            "rollback_plan": "Never reaches disk because prepublish fails closed.",
            "ttl_minutes": 30,
        },
    }
    with pytest.raises(wlr.GateAuthorizationError, match="PREPARED_PREPUBLISH_CONTRACT_FAILED"):
        wlr.register_prepared_change_package(
            bad_req,
            current_user=USERS["dev1@edarsa.com.mx"],
            state_root=state_root,
            repo_root=repo_root,
            identity_resolver=resolver,
        )
    assert not (state_root / "maintenance" / "prepared_changes").exists()


# ---------------------------------------------------------------------------
# Defense-in-depth: PREPARED packages NEVER recovered as executable drafts
# ---------------------------------------------------------------------------


def test_prepared_packages_and_reservations_are_never_recovered_as_executable_drafts(tmp_path: Path):
    repo_root, state_root, head_sha, target_rel, target_sha = _init_hermetic_repo(tmp_path)
    drafts_dir = state_root / "drafts"

    prepared_payload = {
        "schema": wlr.SCHEMA_PREPARED_CHANGE,
        "prepared_id": "PREP-WORKERCONTROL-AABBCCDDEEFF",
        "job_id": "PREP-WORKERCONTROL-AABBCCDDEEFF",
        "status": "PREPARED",
        "lifecycle_state": "PREPARED",
        "executable": False,
        "prepared_only": True,
        "mode": "READ_ONLY",
        "actions": [],
        "production_allowed": False,
        "scheduling": {"bounded_context": "WORKER_CONTROL_PLANE"},
    }
    reservation_payload = {
        "schema": wlr.SCHEMA_FILE_RESERVATION,
        "reservation_id": "RES-WORKERCONTROL-112233445566",
        "job_id": "RES-WORKERCONTROL-112233445566",
        "status": "ACTIVE",
        "executable": False,
        "prepared_only": True,
        "production_allowed": False,
        "paths": [target_rel],
        "source_sha256": {target_rel: target_sha},
        "base_head_sha": head_sha,
    }

    prep_draft = drafts_dir / "PREP-WORKERCONTROL-AABBCCDDEEFF.json"
    res_draft = drafts_dir / "RES-WORKERCONTROL-112233445566.json"
    prep_draft.write_text(json.dumps(prepared_payload), encoding="utf-8")
    res_draft.write_text(json.dumps(reservation_payload), encoding="utf-8")

    # 1. Global blocker scanner completely ignores both non-executable artifacts
    scan = wlr.scan_global_lifecycle_blockers(
        state_root=state_root,
        repo_root=repo_root,
        draft_grace_seconds=0,
        remote_inbox_ids=set(),
        remote_result_ids=set(),
    )
    assert scan["persistent_drafts"] == []
    assert scan["transient_drafts"] == []
    assert scan["corrupt_drafts"] == []

    # 2. Draft recovery eligibility explicitly refuses both with SKIP_NON_EXECUTABLE_PREPARED
    claims_dir = repo_root / ".git" / "agent-guard" / "claims"
    circuit_dir = state_root / "maintenance" / "circuit_breakers"
    for dp in (prep_draft, res_draft):
        elig = wlr.evaluate_draft_recovery_eligibility(
            dp,
            state_root=state_root,
            repo_root=repo_root,
            claims_dir=claims_dir,
            circuit_state_dir=circuit_dir,
            remote_inbox_ids=set(),
            remote_result_ids=set(),
            draft_grace_seconds=0,
        )
        assert elig["eligible"] is False
        assert elig["action"] == "SKIP_NON_EXECUTABLE_PREPARED"
        assert elig["reason"] == "PREPARED_PACKAGE_NOT_EXECUTABLE_DRAFT"
        assert elig["production_touched"] is False

    # 3. Worker Ingress queue snapshot and canonical request index exclude both
    snap, _cache_hit = ingress_service._load_cached_queue_snapshot(state_root)
    assert snap["unpublished_drafts"] == []
    req_idx = ingress_service._load_canonical_request_index(state_root)
    assert "PREP-WORKERCONTROL-AABBCCDDEEFF" not in req_idx
    assert "RES-WORKERCONTROL-112233445566" not in req_idx


# ---------------------------------------------------------------------------
# Canonical Worker Ingress & MCP Capability Registry Integration
# ---------------------------------------------------------------------------


def test_prepared_change_lifecycle_capability_end_to_end_via_ingress_and_6_mcp_tools(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    repo_root, state_root, head_sha, target_rel, target_sha = _init_hermetic_repo(tmp_path)
    resolver = _actor_resolver(USERS)

    monkeypatch.setattr(ingress_service, "REPO_ROOT", repo_root)
    monkeypatch.setattr(ingress_service, "STATE_ROOT", state_root)
    monkeypatch.setattr(ingress_service, "_require_mutation_runtime_convergence", lambda: None)
    monkeypatch.setattr(
        ingress_service,
        "_requester_from_authenticated_user",
        lambda user, project="EDARSAHUB": {
            "email": user["email"],
            "project": project,
            "chat": "hermetic-test",
            "source": "edarsahub-worker-ingress",
        },
    )
    monkeypatch.setattr(ingress_service, "_assert_mutation_rbac", lambda user: None)
    monkeypatch.setattr(
        wlr,
        "_validate_authorized_actor_identity",
        lambda user, identity_resolver=None: resolver(str((user or {}).get("email") or "")),
    )

    # 1. Capability registered; MCP server keeps strictly 6 tools (no 7th MCP tool)
    catalog_codes = {item["code"] for item in sem_caps.capability_catalog()}
    assert "PREPARED_CHANGE_LIFECYCLE" in catalog_codes
    assert len(_extract_mcp_tool_names()) == 6

    # 2. Mutating PREPARE action rejected in READ_ONLY mode
    base_payload = {
        "capability": "PREPARED_CHANGE_LIFECYCLE",
        "bounded_context": "WORKER_CONTROL_PLANE",
        "mode": "READ_ONLY",
        "objective": "Prepare bounded change via canonical Worker Ingress",
        "constraints": {
            "action": "PREPARE",
            "request_key": "ingress-aap07-1",
            "base_head_sha": head_sha,
            "change_spec": _sample_change_spec(target_rel, target_sha, new_value=7),
            "verification_tests": ["backend/tests/test_sample_aap07_dummy.py"],
            "rollback_plan": "Restore original VALUE = 1 via bounded Worker V4 job.",
            "ttl_minutes": 45,
            "reserve_files": True,
        },
    }
    with pytest.raises(ingress_service.WorkerIngressError, match="SEMANTIC_CAPABILITY_MODE_MISMATCH"):
        ingress_service.submit_objective(base_payload, current_user=USERS["dev1@edarsa.com.mx"])

    # 3. Preflight + submit PREPARE in MUTATION mode succeeds without writing to drafts/
    mut_payload = {**base_payload, "mode": "MUTATION"}
    pf = ingress_service.preflight_semantic_objective(mut_payload, current_user=USERS["dev1@edarsa.com.mx"])
    assert pf["ok"] is True
    assert pf["executable"] is False
    assert pf["prepared_only"] is True
    assert pf["production_touched"] is False

    sub = ingress_service.submit_objective(mut_payload, current_user=USERS["dev1@edarsa.com.mx"])
    assert sub["status"] == "PREPARED"
    assert sub["executable"] is False
    assert sub["prepared_only"] is True
    assert sub["production_allowed"] is False
    assert sub["production_touched"] is False
    assert sub["prepared_id"] is not None
    assert sub["reservation_id"] is not None
    assert len(sub["package_sha256"]) == 64
    assert list((state_root / "drafts").glob("*.json")) == []

    # 4. READ_ONLY GET recovers the prepared package cleanly
    got = ingress_service.submit_objective(
        {
            "capability": "PREPARED_CHANGE_LIFECYCLE",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "READ_ONLY",
            "objective": "Retrieve prepared change package by ID for cross-agent handoff",
            "constraints": {
                "action": "GET",
                "prepared_id": sub["prepared_id"],
            },
        },
        current_user=USERS["dev2@edarsa.com.mx"],
    )
    assert got["prepared_id"] == sub["prepared_id"]
    assert got["package_sha256"] == sub["package_sha256"]
    assert got["live_sha_intact"] is True
    assert got["executable"] is False

    # 5. READ_ONLY INSPECT_RESERVATIONS shows active reservation
    insp = ingress_service.submit_objective(
        {
            "capability": "PREPARED_CHANGE_LIFECYCLE",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "READ_ONLY",
            "objective": "Inspect active preventive file reservations",
            "constraints": {
                "action": "INSPECT_RESERVATIONS",
                "paths": [target_rel],
            },
        },
        current_user=USERS["dev2@edarsa.com.mx"],
    )
    assert insp["active_count"] == 1
    assert insp["has_conflicts"] is True

    # 6. MUTATION RELEASE_PREPARED releases both prepared package and linked reservation
    rel = ingress_service.submit_objective(
        {
            "capability": "PREPARED_CHANGE_LIFECYCLE",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "MUTATION",
            "objective": "Release prepared package and linked file reservation cleanly",
            "constraints": {
                "action": "RELEASE_PREPARED",
                "prepared_id": sub["prepared_id"],
                "reason": "Completed cross-agent test handoff",
                "release_reservation": True,
            },
        },
        current_user=USERS["dev1@edarsa.com.mx"],
    )
    assert rel["status"] == "RELEASED"
    assert rel["reservation_release"]["status"] == "RELEASED"
    assert rel["production_touched"] is False
