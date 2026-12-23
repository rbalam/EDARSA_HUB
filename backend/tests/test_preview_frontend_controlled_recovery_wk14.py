"""WK14 Stream 3: Controlled Preview Frontend Recovery tests (HO-WORKERRUNTIMEC-CONTINUIDADOPE-C08E416F00F8AD4F)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "tools" / "mirror_sync"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from tools.mirror_sync import preview_frontend_recovery as pfr


def _make_artifact(tmp_path: Path) -> Path:
    art = tmp_path / "verified_build"
    art.mkdir()
    (art / "index.html").write_text('<!doctype html><html><body><div id="root"></div></body></html>', encoding="utf-8")
    (art / "asset-manifest.json").write_text('{"files":{"main.js":"/static/js/main.js"}}', encoding="utf-8")
    return art


def _auth():
    return {
        "approved": True,
        "authorization_id": "GO-WK14-PREVIEW-FRONTEND-RECOVERY-1",
        "approved_by_email": "ricardo@edarsa.com.mx",
        "production_allowed": False,
    }


def test_probe_login_detects_healthy_and_compile_error():
    ok = pfr.probe_preview_frontend_login(
        http_fetcher=lambda url, t: (200, '<html><body><div id="root"></div></body></html>')
    )
    assert ok["healthy"] is True
    assert ok["production_touched"] is False

    broken = pfr.probe_preview_frontend_login(
        http_fetcher=lambda url, t: (200, '<html><body><div id="root"></div>Failed to compile. SyntaxError: broken JSX</body></html>')
    )
    assert broken["healthy"] is False
    assert broken["body_compile_error"] == "Failed to compile"


def test_record_and_activate_verified_artifact_preserves_git_and_stops_on_incompatibility(tmp_path: Path):
    qroot = tmp_path / ".git" / "universal-worker-queue"
    art = _make_artifact(tmp_path)
    manifest = pfr.record_verified_frontend_artifact(
        commit_sha="a" * 40,
        artifact_dir=art,
        verified_by_job_id="WK14-P0-USUARIOS-JSX-FIX-R2-20261216",
        api_contract_version="v1",
        login_probe={"healthy": True},
        state_root=qroot,
        env={"EDARSA_ENV": "PREVIEW"},
    )
    assert manifest["git_movement_performed"] is False
    assert manifest["production_touched"] is False

    # Missing human preauthorization -> blocked fail-closed
    with pytest.raises(pfr.PreviewFrontendRecoveryError, match="EXPLICIT_HUMAN_PREAUTHORIZATION_REQUIRED"):
        pfr.execute_controlled_frontend_recovery(
            action="VERIFIED_ARTIFACT_ACTIVATION",
            human_authorization=None,
            state_root=qroot,
            env={"EDARSA_ENV": "PREVIEW"},
        )

    # Incompatible API contract version -> stops fail-closed
    with pytest.raises(pfr.PreviewFrontendRecoveryError, match="FRONTEND_ARTIFACT_API_INCOMPATIBLE"):
        pfr.execute_controlled_frontend_recovery(
            action="VERIFIED_ARTIFACT_ACTIVATION",
            human_authorization=_auth(),
            expected_api_contract_version="v2",
            state_root=qroot,
            env={"EDARSA_ENV": "PREVIEW"},
            artifact_activator=lambda d: (0, "activated"),
            http_fetcher=lambda u, t: (200, '<div id="root"></div>'),
        )

    # Post-activation /login failure -> stops fail-closed
    with pytest.raises(pfr.PreviewFrontendRecoveryError, match="STOPPED_POST_ACTIVATION_LOGIN_RENDERING_FAILED"):
        pfr.execute_controlled_frontend_recovery(
            action="VERIFIED_ARTIFACT_ACTIVATION",
            human_authorization=_auth(),
            expected_api_contract_version="v1",
            state_root=qroot,
            env={"EDARSA_ENV": "PREVIEW"},
            artifact_activator=lambda d: (0, "activated"),
            http_fetcher=lambda u, t: (502, "Bad Gateway"),
        )

    # Valid activation with matching contract & healthy /login -> succeeds with git_movement_performed=False
    res = pfr.execute_controlled_frontend_recovery(
        action="VERIFIED_ARTIFACT_ACTIVATION",
        human_authorization=_auth(),
        expected_api_contract_version="v1",
        state_root=qroot,
        env={"EDARSA_ENV": "PREVIEW"},
        artifact_activator=lambda d: (0, f"served:{d.name}"),
        http_fetcher=lambda u, t: (200, '<div id="root"></div>'),
    )
    assert res["status"] == "RECOVERED_VERIFIED_ARTIFACT"
    assert res["git_movement_performed"] is False
    assert res["production_touched"] is False


def test_service_restart_separated_from_artifact_activation_and_production_blocked(tmp_path: Path):
    qroot = tmp_path / ".git" / "universal-worker-queue"
    # Production strictly forbidden
    with pytest.raises(pfr.PreviewFrontendRecoveryError, match="PREVIEW_FRONTEND_RECOVERY_BLOCKED_PRODUCTION"):
        pfr.execute_controlled_frontend_recovery(
            action="SERVICE_RESTART_ONLY",
            human_authorization=_auth(),
            state_root=qroot,
            env={"EDARSA_ENV": "PRODUCTION"},
        )

    restarted: list[str] = []
    res = pfr.execute_controlled_frontend_recovery(
        action="SERVICE_RESTART_ONLY",
        human_authorization=_auth(),
        state_root=qroot,
        env={"EDARSA_ENV": "PREVIEW"},
        service_restarter=lambda svc: (restarted.append(svc) or 0, "frontend: started"),
        http_fetcher=lambda u, t: (200, '<div id="root"></div>'),
    )
    assert restarted == ["frontend"]
    assert res["action"] == "SERVICE_RESTART_ONLY"
    assert res["status"] == "RECOVERED_SERVICE_RESTART"
    assert res["git_movement_performed"] is False
    assert res["production_touched"] is False
