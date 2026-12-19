"""Controlled Preview Frontend Recovery & Last-Known-Good Artifact Governance (WK14 Stream 3).

Design invariants (HO-WORKERRUNTIMEC-CONTINUIDADOPE-C08E416F00F8AD4F):
- Strictly Preview/Development only: fail-closed on any Production environment indicator.
- Zero Git movement (never runs checkout, reset, revert, pull, or push).
- Explicitly separates SERVICE_RESTART_ONLY vs VERIFIED_ARTIFACT_ACTIVATION.
- VERIFIED_ARTIFACT_ACTIVATION requires:
  1. Existing previously verified compatible frontend artifact manifest (SHA-256 + build directory),
  2. Explicit verifiable human pre-authorization artifact (never inferred or auto-approved),
  3. Post-activation /login rendering verification; stops fail-closed on any incompatibility.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.request import Request as UrlRequest, urlopen

SCHEMA_MANIFEST = "edarsahub.preview-frontend-verified-artifact.v1"
SCHEMA_RECOVERY_STATUS = "edarsahub.preview-frontend-recovery-status.v1"
SCHEMA_RECOVERY_RESULT = "edarsahub.preview-frontend-recovery-result.v1"

DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_BUILD_ERROR_MARKERS = (
    "Failed to compile",
    "SyntaxError:",
    "Module not found:",
    "Cannot find module",
)


class PreviewFrontendRecoveryError(RuntimeError):
    """Fail-closed domain error for Preview frontend recovery controls."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_production_environment(env: Mapping[str, str] | None = None) -> bool:
    source = env if env is not None else os.environ
    for key in ("EDARSA_ENV", "APP_ENV", "ENVIRONMENT", "NODE_ENV_TARGET"):
        val = str(source.get(key) or "").strip().upper()
        if "PROD" in val:
            return True
    return False


def _state_dir(state_root: Path | None = None, repo_root: Path | None = None) -> Path:
    if state_root is not None:
        return Path(state_root) / "maintenance" / "preview_frontend"
    root = Path(repo_root) if repo_root is not None else DEFAULT_REPO_ROOT
    return root / ".git" / "universal-worker-queue" / "maintenance" / "preview_frontend"


def _manifest_path(state_root: Path | None = None, repo_root: Path | None = None) -> Path:
    return _state_dir(state_root=state_root, repo_root=repo_root) / "last_known_good_frontend.v1.json"


def compute_artifact_digest(artifact_dir: Path) -> str:
    """Compute deterministic SHA-256 digest of a verified built frontend artifact directory."""
    base = Path(artifact_dir).resolve()
    if not base.is_dir():
        raise PreviewFrontendRecoveryError("FRONTEND_ARTIFACT_DIR_MISSING")
    index_html = base / "index.html"
    if not index_html.is_file():
        raise PreviewFrontendRecoveryError("FRONTEND_ARTIFACT_INDEX_HTML_MISSING")
    hasher = hashlib.sha256()
    files = sorted(p for p in base.rglob("*") if p.is_file())
    if not files:
        raise PreviewFrontendRecoveryError("FRONTEND_ARTIFACT_EMPTY")
    for fp in files:
        rel = fp.relative_to(base).as_posix()
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(hashlib.sha256(fp.read_bytes()).digest())
        hasher.update(b"\n")
    return hasher.hexdigest()


def probe_preview_frontend_login(
    *,
    login_url: str = "http://127.0.0.1:3000/login",
    timeout_seconds: float = 5.0,
    http_fetcher: Callable[[str, float], tuple[int, str]] | None = None,
    frontend_log_path: Path | None = None,
) -> dict[str, Any]:
    """READ_ONLY health probe verifying /login returns HTTP 200 with clean React root and no compile errors."""
    status_code = 0
    body = ""
    fetch_error: str | None = None
    try:
        if http_fetcher is not None:
            status_code, body = http_fetcher(login_url, timeout_seconds)
        else:
            req = UrlRequest(login_url, headers={"Accept": "text/html"})
            with urlopen(req, timeout=timeout_seconds) as resp:  # noqa: S310
                status_code = int(getattr(resp, "status", 200))
                body = resp.read(262144).decode("utf-8", errors="replace")
    except Exception as exc:
        fetch_error = f"{type(exc).__name__}:{exc}"

    has_root = 'id="root"' in body or "id='root'" in body
    body_compile_error = next((m for m in FRONTEND_BUILD_ERROR_MARKERS if m in body), None)
    log_compile_error: str | None = None
    if frontend_log_path is not None and Path(frontend_log_path).is_file():
        try:
            tail = Path(frontend_log_path).read_text(encoding="utf-8", errors="replace")[-8000:]
            if "webpack compiled successfully" not in tail.splitlines()[-5:]:
                log_compile_error = next((m for m in FRONTEND_BUILD_ERROR_MARKERS if m in tail), None)
        except OSError:
            pass

    healthy = (
        fetch_error is None
        and status_code == 200
        and has_root
        and body_compile_error is None
        and log_compile_error is None
    )
    return {
        "login_url": login_url,
        "http_status": status_code,
        "has_root_container": has_root,
        "body_compile_error": body_compile_error,
        "log_compile_error": log_compile_error,
        "fetch_error": fetch_error,
        "healthy": healthy,
        "checked_at_utc": _utc_now(),
        "production_touched": False,
    }


def record_verified_frontend_artifact(
    *,
    commit_sha: str,
    artifact_dir: Path,
    verified_by_job_id: str,
    api_contract_version: str = "v1",
    login_probe: Mapping[str, Any] | None = None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Persist last-known-good verified Preview frontend build manifest (no Git movement)."""
    if _is_production_environment(env):
        raise PreviewFrontendRecoveryError("PREVIEW_FRONTEND_RECOVERY_BLOCKED_PRODUCTION")
    clean_sha = str(commit_sha or "").strip().lower()
    if len(clean_sha) != 40 or any(c not in "0123456789abcdef" for c in clean_sha):
        raise PreviewFrontendRecoveryError("INVALID_COMMIT_SHA")
    if login_probe is not None and login_probe.get("healthy") is not True:
        raise PreviewFrontendRecoveryError("CANNOT_RECORD_UNHEALTHY_FRONTEND_ARTIFACT")

    digest = compute_artifact_digest(artifact_dir)
    manifest = {
        "schema": SCHEMA_MANIFEST,
        "commit_sha": clean_sha,
        "artifact_dir": str(Path(artifact_dir).resolve()),
        "artifact_sha256": digest,
        "api_contract_version": str(api_contract_version or "v1"),
        "verified_by_job_id": str(verified_by_job_id or "").strip(),
        "login_verified": True if login_probe is None else bool(login_probe.get("healthy")),
        "verified_at_utc": _utc_now(),
        "git_movement_performed": False,
        "production_touched": False,
    }
    mpath = _manifest_path(state_root=state_root, repo_root=repo_root)
    mpath.parent.mkdir(parents=True, exist_ok=True)
    mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def load_verified_frontend_artifact(
    *,
    state_root: Path | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any] | None:
    mpath = _manifest_path(state_root=state_root, repo_root=repo_root)
    if not mpath.is_file():
        return None
    try:
        doc = json.loads(mpath.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) and doc.get("schema") == SCHEMA_MANIFEST else None
    except Exception:
        return None


def get_preview_frontend_recovery_status(
    *,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    login_url: str = "http://127.0.0.1:3000/login",
    http_fetcher: Callable[[str, float], tuple[int, str]] | None = None,
) -> dict[str, Any]:
    """READ_ONLY operational status of Preview frontend & controlled recovery readiness."""
    probe = probe_preview_frontend_login(
        login_url=login_url,
        http_fetcher=http_fetcher,
        frontend_log_path=Path("/var/log/supervisor/frontend.out.log"),
    )
    manifest = load_verified_frontend_artifact(state_root=state_root, repo_root=repo_root)
    artifact_intact = False
    artifact_error: str | None = None
    if manifest is not None:
        try:
            live_digest = compute_artifact_digest(Path(str(manifest["artifact_dir"])))
            artifact_intact = live_digest == manifest.get("artifact_sha256")
            if not artifact_intact:
                artifact_error = "ARTIFACT_DIGEST_MISMATCH"
        except PreviewFrontendRecoveryError as exc:
            artifact_error = str(exc)

    return {
        "schema": SCHEMA_RECOVERY_STATUS,
        "owner_domain": "CONTINUIDAD_OPERATIVA",
        "supported_actions": ["SERVICE_RESTART_ONLY", "VERIFIED_ARTIFACT_ACTIVATION"],
        "git_movement_allowed": False,
        "human_preauthorization_required_for_artifact_activation": True,
        "login_probe": probe,
        "last_known_good_manifest": manifest,
        "last_known_good_intact": artifact_intact,
        "last_known_good_error": artifact_error,
        "production_touched": False,
        "generated_at_utc": _utc_now(),
    }


def execute_controlled_frontend_recovery(
    *,
    action: str,
    human_authorization: Mapping[str, Any] | None = None,
    expected_api_contract_version: str = "v1",
    state_root: Path | None = None,
    repo_root: Path | None = None,
    env: Mapping[str, str] | None = None,
    service_restarter: Callable[[str], tuple[int, str]] | None = None,
    artifact_activator: Callable[[Path], tuple[int, str]] | None = None,
    http_fetcher: Callable[[str, float], tuple[int, str]] | None = None,
    login_url: str = "http://127.0.0.1:3000/login",
) -> dict[str, Any]:
    """Execute bounded Preview frontend recovery WITHOUT moving Git (fail-closed).

    Strictly separates:
    - SERVICE_RESTART_ONLY: restarts Preview frontend supervisor process only.
    - VERIFIED_ARTIFACT_ACTIVATION: activates a previously verified compatible frontend artifact
      only with explicit human pre-authorization, integrity verification, contract compatibility,
      and post-activation /login rendering verification.
    """
    if _is_production_environment(env):
        raise PreviewFrontendRecoveryError("PREVIEW_FRONTEND_RECOVERY_BLOCKED_PRODUCTION")

    clean_action = str(action or "").strip().upper()
    if clean_action not in {"SERVICE_RESTART_ONLY", "VERIFIED_ARTIFACT_ACTIVATION"}:
        raise PreviewFrontendRecoveryError(f"UNSUPPORTED_RECOVERY_ACTION:{clean_action}")

    # Require explicit human pre-authorization for any recovery mutation
    if not isinstance(human_authorization, Mapping) or human_authorization.get("approved") is not True:
        raise PreviewFrontendRecoveryError("EXPLICIT_HUMAN_PREAUTHORIZATION_REQUIRED")
    auth_id = str(human_authorization.get("authorization_id") or "").strip()
    approved_by = str(human_authorization.get("approved_by_email") or "").strip().lower()
    if not auth_id or "@" not in approved_by:
        raise PreviewFrontendRecoveryError("HUMAN_PREAUTHORIZATION_EVIDENCE_INCOMPLETE")
    if human_authorization.get("production_allowed") is True:
        raise PreviewFrontendRecoveryError("PRODUCTION_AUTHORIZATION_FORBIDDEN")

    if clean_action == "SERVICE_RESTART_ONLY":
        if service_restarter is not None:
            rc, out = service_restarter("frontend")
        else:
            proc = subprocess.run(
                ["supervisorctl", "restart", "frontend"],
                text=True,
                capture_output=True,
                timeout=45,
                check=False,
            )
            rc, out = proc.returncode, (proc.stdout or "") + (proc.stderr or "")
        if rc != 0:
            raise PreviewFrontendRecoveryError(f"FRONTEND_SERVICE_RESTART_FAILED:rc={rc}")
        probe = probe_preview_frontend_login(login_url=login_url, http_fetcher=http_fetcher)
        return {
            "schema": SCHEMA_RECOVERY_RESULT,
            "action": clean_action,
            "authorization_id": auth_id,
            "approved_by_email": approved_by,
            "service_restart_output": out[-1000:],
            "login_probe_after": probe,
            "status": "RECOVERED_SERVICE_RESTART" if probe["healthy"] else "STOPPED_LOGIN_UNHEALTHY",
            "git_movement_performed": False,
            "production_touched": False,
            "completed_at_utc": _utc_now(),
        }

    # VERIFIED_ARTIFACT_ACTIVATION path
    manifest = load_verified_frontend_artifact(state_root=state_root, repo_root=repo_root)
    if manifest is None:
        raise PreviewFrontendRecoveryError("NO_VERIFIED_FRONTEND_ARTIFACT_AVAILABLE")
    if str(manifest.get("api_contract_version") or "") != str(expected_api_contract_version or ""):
        raise PreviewFrontendRecoveryError(
            f"FRONTEND_ARTIFACT_API_INCOMPATIBLE:{manifest.get('api_contract_version')}!={expected_api_contract_version}"
        )
    artifact_dir = Path(str(manifest["artifact_dir"]))
    live_digest = compute_artifact_digest(artifact_dir)
    if live_digest != manifest.get("artifact_sha256"):
        raise PreviewFrontendRecoveryError("FRONTEND_ARTIFACT_SHA256_MISMATCH")

    if artifact_activator is None:
        raise PreviewFrontendRecoveryError("PREVIEW_STATIC_ACTIVATOR_NOT_CONFIGURED")
    rc, act_out = artifact_activator(artifact_dir)
    if rc != 0:
        raise PreviewFrontendRecoveryError(f"FRONTEND_ARTIFACT_ACTIVATION_FAILED:rc={rc}")

    probe = probe_preview_frontend_login(login_url=login_url, http_fetcher=http_fetcher)
    if not probe["healthy"]:
        raise PreviewFrontendRecoveryError("STOPPED_POST_ACTIVATION_LOGIN_RENDERING_FAILED")

    return {
        "schema": SCHEMA_RECOVERY_RESULT,
        "action": clean_action,
        "authorization_id": auth_id,
        "approved_by_email": approved_by,
        "activated_commit_sha": manifest["commit_sha"],
        "activated_artifact_sha256": live_digest,
        "activation_output": act_out[-1000:],
        "login_probe_after": probe,
        "status": "RECOVERED_VERIFIED_ARTIFACT",
        "git_movement_performed": False,
        "production_touched": False,
        "completed_at_utc": _utc_now(),
    }
