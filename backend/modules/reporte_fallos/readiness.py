"""M12/MB13 Human-Testing Readiness Certification Evaluator (Hardened Fail-Closed).

Reutiliza exclusivamente fuentes canónicas de solo lectura (sin infraestructura paralela):
- Contrato y pipeline de reporte automático de fallos (`backend/modules/reporte_fallos/contract.py`,
  `pipeline.py` + UI `ReporteFallos.jsx` / `telemetria.js`).
- Knowledge Loop canónico (`tools/mirror_sync/worker_repair_auto_loop.py`).
- Política de almacenamiento `AGENT_STORAGE_POLICY_V1` (`tools/mirror_sync/agent_guard_telemetry.py`).
- Lector canónico de resultados (`tools/mirror_sync/worker_result_reader.py`), atestaciones
  SHA-bound (`.git/mirror-sync/reporting/test_attestations/<sha>.json`), marcadores publicados
  (`published/<job_id>.json`) y validaciones operativas de Preview (`preview_validations/<job_id>.json`
  validadas mediante `tools/mirror_sync/worker_result_status.py`).
- Evidencia ejecutable real de navegadores (`preview_validations/BROWSER_RUNTIME_CERTIFICATION.json`).
- Telemetría viva del Control Plane (`runtime/control_plane_status.json`) y convergencia Git real.
- Normativa vigente (`docs/EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md`).

Fail-closed estricto (MB13):
- NINGÚN valor faltante, nulo o vencido se interpreta como saludable por defecto.
- NINGÚN marcador `published/*.json` aislado basta sin resultado canónico, atestación SHA-bound y
  validación operativa `ACTIVE_IN_PREVIEW` (sin `PENDING_PREVIEW_VALIDATION`).
- Solo retorna `READY_FOR_HUMAN_TESTING` si TODOS los controles obligatorios aprueban con
  evidencia vigente y `production_touched=False`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import runpy
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence


SCHEMA_HUMAN_TEST_READINESS = "edarsahub.human-test-readiness.v2"
SCHEMA_BROWSER_RUNTIME_CERT = "edarsahub.browser-runtime-certification.v1"

_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA64_RE = re.compile(r"^[0-9a-f]{64}$")

DEFAULT_MAX_TELEMETRY_AGE_SECONDS = 300.0
DEFAULT_MAX_BROWSER_EVIDENCE_AGE_SECONDS = 86_400.0

DEFAULT_REQUIRED_CERTIFIED_JOBS: tuple[str, ...] = (
    "EDARSAHUB-UX-M03-AUTH-RECOVERY-R1-20261218",
    "EDARSAHUB-UX-M05-FAVORITES-RECONCILED-R1-20261218",
    "EDARSAHUB-AUDIT-RELAY-CANONICAL-CREDENTIALS-R1-20261218",
    "EDARSAHUB-UX-M03-PREVIEW-SAFARI-HARDENING-R1-20261218",
    "EDARSAHUB-KNOWLEDGE-LOOP-M3-SAFARI-AUDIT-RELAY-R1-20261218",
    "EDARSAHUB-UX-M08-HANDOFF-DOMAIN-RECONCILIATION-R1-20261218",
    "EDARSAHUB-UX-M09-STORAGE-POLICY-HYGIENE-R1-20261218",
    "EDARSAHUB-UX-M10-GOLD-MAXIMS-NORMATIVE-R1-20261218",
    "EDARSAHUB-UX-M11-DESKTOP-MOBILE-VISUAL-A11Y-R1-20261218",
    "EDARSAHUB-UX-M12-HUMAN-TESTING-READINESS-R1-20261218",
    "EDARSAHUB-P0-STORAGE-POLICY-V1-PREVENTION-R2-20261218",
)

REQUIRED_KNOWLEDGE_LESSONS: tuple[str, ...] = (
    "LESSON-M3-PREVIEW-HMR-ISTRANSIENTERROR-SAFARI-REDIRECT",
    "LESSON-AUDIT-RELAY-DEAD-CREDENTIAL-SOCKET-AND-WEBPACK-DISK-PRESSURE",
    "LESSON-P0-STORAGE-NVME0N6-SHARED-VOLUME-PREVENTION",
    "LESSON-M12-READINESS-EVALUATOR-FAIL-CLOSED-AND-REPORTE-FALLOS-E2E",
    "LESSON-MB14-MB16-SEMANTIC-VERIFIER-AND-PREVIEW-OPERATIONAL-PARITY",
)


def _utc_now(now_utc: datetime | None = None) -> datetime:
    if now_utc is None:
        return datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        return now_utc.replace(tzinfo=timezone.utc)
    return now_utc.astimezone(timezone.utc)


def _fmt_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _read_json_strict(path: Path) -> dict[str, Any] | None:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _parse_published_marker(path: Path) -> dict[str, str]:
    if not path.is_file() or path.is_symlink():
        return {}
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "=" in raw:
            k, v = raw.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def _as_strict_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def verify_fault_reporting_subsystem(repo_root: Path) -> dict[str, Any]:
    """Verifica el contrato de backend y UI de `reporte_fallos` (cero credenciales, RBAC fail-closed)
    y audita honestamente si existe persistencia/montaje en vivo."""
    contract_path = repo_root / "backend/modules/reporte_fallos/contract.py"
    ui_path = repo_root / "frontend/src/components/reporteFallos/ReporteFallos.jsx"
    telemetry_path = repo_root / "frontend/src/components/reporteFallos/telemetria.js"

    issues: list[str] = []
    if not contract_path.is_file():
        issues.append("REPORTE_FALLOS_CONTRACT_MISSING")
    if not ui_path.is_file():
        issues.append("REPORTE_FALLOS_UI_MISSING")
    if not telemetry_path.is_file():
        issues.append("REPORTE_FALLOS_TELEMETRY_MISSING")

    credential_guard_ok = False
    rbac_guard_ok = False
    valid_intake_ok = False
    ui_privacy_ok = False

    if not issues:
        mod = runpy.run_path(str(contract_path))
        validate = mod["validate_report"]
        try:
            validated = validate(
                {
                    "action": "Abrir tablero ejecutivo",
                    "actual": "Demora en carga",
                    "expected": "Carga menor a 5s",
                    "blocked": False,
                    "events": [{"kind": "timeout", "ageMs": 1200}],
                },
                trusted_scope={"user_id": 8, "empresa_id": 1, "sucursal_id": 1},
                permitted=True,
                images=[],
                sanitize_image=lambda b: b,
            )
            valid_intake_ok = validated.get("scope", {}).get("user_id") == 8
        except Exception as exc:
            issues.append(f"REPORTE_FALLOS_VALID_INTAKE_FAILED:{type(exc).__name__}")

        try:
            validate(
                {
                    "action": "Login",
                    "actual": "Bearer secret-token-value",
                    "expected": "Acceso",
                    "blocked": True,
                    "events": [],
                },
                trusted_scope={"user_id": 8, "empresa_id": 1, "sucursal_id": 1},
                permitted=True,
                images=[],
                sanitize_image=lambda b: b,
            )
            issues.append("REPORTE_FALLOS_CREDENTIAL_GUARD_FAIL_OPEN")
        except ValueError:
            credential_guard_ok = True

        try:
            validate(
                {
                    "action": "Guardar",
                    "actual": "Error",
                    "expected": "Guardado",
                    "blocked": False,
                    "events": [],
                },
                trusted_scope={"user_id": 8, "empresa_id": 1, "sucursal_id": 1},
                permitted=False,
                images=[],
                sanitize_image=lambda b: b,
            )
            issues.append("REPORTE_FALLOS_RBAC_GUARD_FAIL_OPEN")
        except PermissionError:
            rbac_guard_ok = True

        tel_src = telemetry_path.read_text(encoding="utf-8")
        forbidden_tokens = ("localStorage", "sessionStorage", "cookie", "keydown", "clipboard", "stack")
        leaked = [t for t in forbidden_tokens if t in tel_src]
        if leaked:
            issues.append(f"REPORTE_FALLOS_TELEMETRY_PRIVACY_VIOLATION:{','.join(leaked)}")
        elif "60000" in tel_src and "slice(-30)" in tel_src:
            ui_privacy_ok = True
        else:
            issues.append("REPORTE_FALLOS_TELEMETRY_WINDOW_INVALID")

    server_src = (repo_root / "backend/server.py").read_text(encoding="utf-8", errors="replace") if (repo_root / "backend/server.py").is_file() else ""
    layout_src = (repo_root / "frontend/src/pages/Layout.js").read_text(encoding="utf-8", errors="replace") if (repo_root / "frontend/src/pages/Layout.js").is_file() else ""
    live_route = "reporte_fallos" in server_src or "reporte-fallos" in server_src
    live_ui = "ReporteFallos" in layout_src
    live_persistence_active = live_route and live_ui

    ok = (
        not issues
        and valid_intake_ok
        and credential_guard_ok
        and rbac_guard_ok
        and ui_privacy_ok
    )
    return {
        "status": "PASS" if ok else "FAIL",
        "valid_intake_ok": valid_intake_ok,
        "credential_guard_ok": credential_guard_ok,
        "rbac_guard_ok": rbac_guard_ok,
        "ui_privacy_ok": ui_privacy_ok,
        "live_backend_route_mounted": live_route,
        "live_ui_mounted": live_ui,
        "live_persistence_status": (
            "LIVE_PERSISTENCE_ACTIVE"
            if live_persistence_active
            else "DEFERRED_NO_SQL_WRITE_ISOLATION_OR_LIVE_ENDPOINT"
        ),
        "issues": issues,
    }


def _verify_storage_policy_v1(
    repo_root: Path,
    storage_snapshot: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], list[str]]:
    """Valida telemetría completa de AGENT_STORAGE_POLICY_V1 sin valores saludables por defecto."""
    if storage_snapshot is None:
        from tools.mirror_sync import agent_guard_telemetry as ag_tel

        raw_info, raw_status = ag_tel._inspect_storage(repo_root)
        snap = dict(raw_info)
        snap.setdefault("status", raw_status)
    else:
        snap = dict(storage_snapshot)

    used = _as_strict_float(snap.get("used_percent"))
    warn_thr = _as_strict_float(
        snap.get("warn_threshold_percent")
        if snap.get("warn_threshold_percent") is not None
        else snap.get("warn_percent")
    )
    block_thr = _as_strict_float(
        snap.get("block_threshold_percent")
        if snap.get("block_threshold_percent") is not None
        else snap.get("block_percent")
    )
    policy_status = str(snap.get("status") or "").strip().upper()

    issues: list[str] = []
    if used is None or used <= 0.0 or used > 100.0:
        issues.append("STORAGE_TELEMETRY_USED_PERCENT_INVALID")
    if warn_thr is None or block_thr is None or not (0.0 < warn_thr < block_thr <= 100.0):
        issues.append("STORAGE_TELEMETRY_THRESHOLDS_MISSING_OR_INVALID")
    if policy_status not in {"OK", "WARNING", "BLOCK"}:
        issues.append("STORAGE_TELEMETRY_STATUS_MISSING_OR_INVALID")
    if used is not None and block_thr is not None and (used >= block_thr or policy_status == "BLOCK"):
        issues.append(f"AGENT_STORAGE_POLICY_V1_BLOCKED:{used}%")

    ok = len(issues) == 0
    return (
        {
            "status": "PASS" if ok else "FAIL",
            "policy_code": "AGENT_STORAGE_POLICY_V1",
            "policy_status": policy_status or "UNKNOWN",
            "used_percent": used,
            "warn_threshold_percent": warn_thr,
            "block_threshold_percent": block_thr,
            "issues": issues,
        },
        issues,
    )


def _verify_git_convergence(
    repo_root: Path,
    git_convergence_snapshot: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], list[str]]:
    """Exige rama Edarsahub_Desarrollo y convergencia exacta HEAD == origin/Edarsahub_Desarrollo == origin/mirror/emergent-live."""
    if git_convergence_snapshot is not None:
        branch = str(git_convergence_snapshot.get("branch") or "").strip()
        head = str(git_convergence_snapshot.get("head") or "").strip().lower()
        dev = str(git_convergence_snapshot.get("origin_dev") or "").strip().lower()
        mirror = str(git_convergence_snapshot.get("origin_mirror") or "").strip().lower()
    else:
        def _git(*args: str) -> str:
            p = subprocess.run(["git", "-C", str(repo_root), *args], capture_output=True, text=True, check=False)
            return p.stdout.strip() if p.returncode == 0 else ""

        branch = _git("branch", "--show-current")
        head = _git("rev-parse", "HEAD").lower()
        dev = _git("rev-parse", "origin/Edarsahub_Desarrollo").lower()
        mirror = _git("rev-parse", "origin/mirror/emergent-live").lower()

    issues: list[str] = []
    if branch != "Edarsahub_Desarrollo":
        issues.append(f"GIT_BRANCH_INVALID:{branch or 'UNKNOWN'}")
    if not (_SHA40_RE.fullmatch(head) and _SHA40_RE.fullmatch(dev) and _SHA40_RE.fullmatch(mirror)):
        issues.append("GIT_CONVERGENCE_REFS_MISSING_OR_INVALID")
    elif not (head == dev == mirror):
        issues.append(f"GIT_BRANCH_DIVERGED:head={head[:10]}:dev={dev[:10]}:mirror={mirror[:10]}")

    ok = len(issues) == 0
    return (
        {
            "status": "PASS" if ok else "FAIL",
            "branch": branch or None,
            "head": head or None,
            "origin_dev": dev or None,
            "origin_mirror": mirror or None,
            "converged": ok,
            "issues": issues,
        },
        issues,
    )


def _verify_control_plane_telemetry(
    state_root: Path,
    *,
    now_dt: datetime,
    max_age_seconds: float,
    control_plane_snapshot: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], list[str]]:
    """Exige telemetría viva, fresca y completa de Control Plane + AGENT_STORAGE_POLICY_V1 hygiene."""
    cp = dict(control_plane_snapshot) if control_plane_snapshot is not None else _read_json_strict(
        state_root / "runtime" / "control_plane_status.json"
    )
    if not cp:
        return (
            {
                "status": "FAIL",
                "present": False,
                "age_seconds": None,
                "issues": ["CONTROL_PLANE_TELEMETRY_MISSING"],
            },
            ["CONTROL_PLANE_TELEMETRY_MISSING"],
        )

    issues: list[str] = []
    at_dt = _parse_iso_utc(cp.get("at_utc"))
    age_seconds: float | None = None
    if at_dt is None:
        issues.append("CONTROL_PLANE_TIMESTAMP_INVALID")
    else:
        age_seconds = max(0.0, (now_dt - at_dt).total_seconds())
        if age_seconds > max_age_seconds:
            issues.append(f"CONTROL_PLANE_TELEMETRY_STALE:{round(age_seconds, 1)}s")

    if cp.get("production_touched") is not False:
        issues.append("CONTROL_PLANE_PRODUCTION_TOUCHED")

    runtime = cp.get("runtime") if isinstance(cp.get("runtime"), Mapping) else {}
    if runtime.get("pid_alive") is not True:
        issues.append("WORKER_RUNTIME_PID_NOT_ALIVE")

    sup = cp.get("agent_guard_supervision") if isinstance(cp.get("agent_guard_supervision"), Mapping) else {}
    sup_health = str(sup.get("health") or "").strip().upper()
    if sup_health not in {"HEALTHY", "ATTENTION_REQUIRED"}:
        issues.append(f"AGENT_GUARD_SUPERVISION_UNHEALTHY:{sup_health or 'MISSING'}")

    hyg = cp.get("storage_policy_hygiene") if isinstance(cp.get("storage_policy_hygiene"), Mapping) else {}
    if hyg.get("policy_code") != "AGENT_STORAGE_POLICY_V1" or hyg.get("production_touched") is not False:
        issues.append("STORAGE_POLICY_HYGIENE_TELEMETRY_MISSING")

    ok = len(issues) == 0
    return (
        {
            "status": "PASS" if ok else "FAIL",
            "present": True,
            "at_utc": cp.get("at_utc"),
            "age_seconds": round(age_seconds, 1) if age_seconds is not None else None,
            "worker_pid_alive": runtime.get("pid_alive") is True,
            "agent_guard_health": sup_health or None,
            "storage_hygiene_action": hyg.get("action"),
            "issues": issues,
        },
        issues,
    )


def _verify_browser_certification_evidence(
    state_root: Path,
    *,
    now_dt: datetime,
    max_age_seconds: float,
    expected_head_sha: str | None,
    browser_evidence_snapshot: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], list[str]]:
    """Exige evidencia real, fresca y SHA-bound de ejecución en Chromium y WebKit/Safari (escritorio + móvil)."""
    ev = (
        dict(browser_evidence_snapshot)
        if browser_evidence_snapshot is not None
        else _read_json_strict(state_root / "preview_validations" / "BROWSER_RUNTIME_CERTIFICATION.json")
    )
    if not ev:
        return (
            {
                "status": "FAIL",
                "present": False,
                "issues": ["BROWSER_RUNTIME_CERTIFICATION_EVIDENCE_MISSING"],
            },
            ["BROWSER_RUNTIME_CERTIFICATION_EVIDENCE_MISSING"],
        )

    issues: list[str] = []
    if str(ev.get("schema") or "").strip() != SCHEMA_BROWSER_RUNTIME_CERT:
        issues.append("BROWSER_EVIDENCE_SCHEMA_INVALID")
    if ev.get("production_touched") is not False:
        issues.append("BROWSER_EVIDENCE_PRODUCTION_TOUCHED")

    ev_sha = str(ev.get("commit_sha") or "").strip().lower()
    if not _SHA40_RE.fullmatch(ev_sha):
        issues.append("BROWSER_EVIDENCE_COMMIT_SHA_INVALID")
    elif expected_head_sha and _SHA40_RE.fullmatch(expected_head_sha) and ev_sha != expected_head_sha:
        issues.append(f"BROWSER_EVIDENCE_COMMIT_STALE:{ev_sha[:10]}!={expected_head_sha[:10]}")

    ev_digest = str(ev.get("evidence_sha256") or "").strip().lower()
    if not _SHA64_RE.fullmatch(ev_digest):
        issues.append("BROWSER_EVIDENCE_DIGEST_INVALID")

    val_dt = _parse_iso_utc(ev.get("validated_at_utc"))
    age_seconds: float | None = None
    if val_dt is None:
        issues.append("BROWSER_EVIDENCE_TIMESTAMP_INVALID")
    else:
        age_seconds = max(0.0, (now_dt - val_dt).total_seconds())
        if age_seconds > max_age_seconds:
            issues.append(f"BROWSER_EVIDENCE_STALE:{round(age_seconds, 1)}s")

    engines = ev.get("engines") if isinstance(ev.get("engines"), Mapping) else {}
    for eng in ("chromium", "webkit"):
        edata = engines.get(eng) if isinstance(engines.get(eng), Mapping) else {}
        if str(edata.get("status") or "").strip().upper() != "PASS":
            issues.append(f"BROWSER_ENGINE_NOT_PASS:{eng}")

    if ev.get("zero_pageerrors") is not True:
        issues.append("BROWSER_PAGEERRORS_NOT_ZERO")
    if ev.get("desktop_mobile_pass") is not True:
        issues.append("BROWSER_DESKTOP_MOBILE_NOT_PASS")

    ok = len(issues) == 0
    return (
        {
            "status": "PASS" if ok else "FAIL",
            "present": True,
            "commit_sha": ev_sha or None,
            "validated_at_utc": ev.get("validated_at_utc"),
            "age_seconds": round(age_seconds, 1) if age_seconds is not None else None,
            "evidence_sha256": ev_digest or None,
            "chromium": (engines.get("chromium") or {}).get("status") if isinstance(engines.get("chromium"), Mapping) else None,
            "webkit": (engines.get("webkit") or {}).get("status") if isinstance(engines.get("webkit"), Mapping) else None,
            "zero_pageerrors": ev.get("zero_pageerrors") is True,
            "desktop_mobile_pass": ev.get("desktop_mobile_pass") is True,
            "issues": issues,
        },
        issues,
    )


def _verify_certified_jobs_full(
    state_root: Path,
    required_certified_jobs: Sequence[str],
    *,
    require_operational_preview_validation: bool = True,
) -> tuple[dict[str, Any], list[str]]:
    """Verifica 4 capas independientes por job: resultado canónico, marcador CERTIFIED,
    atestación SHA-bound y validación operativa ACTIVE_IN_PREVIEW."""
    from tools.mirror_sync import worker_result_reader as result_reader
    from tools.mirror_sync import worker_result_status as result_status

    if not required_certified_jobs:
        return (
            {
                "status": "FAIL",
                "certified_count": 0,
                "required_count": 0,
                "details": {},
                "issues": ["NO_REQUIRED_CERTIFIED_JOBS_SPECIFIED"],
            },
            ["NO_REQUIRED_CERTIFIED_JOBS_SPECIFIED"],
        )

    att_dir = state_root.parent / "mirror-sync" / "reporting" / "test_attestations"
    pv_dir = state_root / "preview_validations"

    details: dict[str, dict[str, Any]] = {}
    failing_jobs: list[str] = []
    pending_preview_jobs: list[str] = []

    for jid in required_certified_jobs:
        job_issues: list[str] = []
        res_path = state_root / "results" / f"{jid}.json"
        read = result_reader.read_canonical_result(res_path, expected_job_id=jid)
        payload = read.payload if isinstance(read.payload, dict) else {}
        if not read.terminal_result_valid:
            job_issues.append(f"CANONICAL_RESULT_INVALID:{read.state}")
        if payload.get("production_touched") is not False:
            job_issues.append("RESULT_PRODUCTION_TOUCHED")
        if str(payload.get("tests") or "").upper() != "PASS":
            job_issues.append("RESULT_TESTS_NOT_PASS")
        if str(payload.get("quality_gate") or "").upper() != "PASS":
            job_issues.append("RESULT_QUALITY_GATE_NOT_PASS")
        if payload.get("blockers"):
            job_issues.append("RESULT_HAS_BLOCKERS")

        commit_sha = str(
            payload.get("certified_source_sha")
            or payload.get("development_sha")
            or payload.get("candidate_sha")
            or ""
        ).strip().lower()
        if not _SHA40_RE.fullmatch(commit_sha):
            job_issues.append("RESULT_COMMIT_SHA_INVALID")

        marker = _parse_published_marker(state_root / "published" / f"{jid}.json")
        pub_cert = str(marker.get("certification") or "").upper()
        pub_commit = str(marker.get("commit") or "").strip().lower()
        if pub_cert != "CERTIFIED" or not _SHA40_RE.fullmatch(pub_commit):
            job_issues.append(f"PUBLISHED_MARKER_NOT_CERTIFIED:{pub_cert or 'ABSENT'}")

        att_doc = _read_json_strict(att_dir / f"{commit_sha}.json") if _SHA40_RE.fullmatch(commit_sha) else None
        if not att_doc:
            job_issues.append("ATTESTATION_MISSING")
        else:
            if str(att_doc.get("source_sha") or "").strip().lower() != commit_sha:
                job_issues.append("ATTESTATION_SHA_MISMATCH")
            if str(att_doc.get("job_id") or "").strip() != jid:
                job_issues.append("ATTESTATION_JOB_ID_MISMATCH")
            if str(att_doc.get("tests") or "").upper() != "PASS" or str(att_doc.get("quality_gate") or "").upper() != "PASS":
                job_issues.append("ATTESTATION_GATES_NOT_PASS")
            if att_doc.get("production_touched") is not False:
                job_issues.append("ATTESTATION_PRODUCTION_TOUCHED")

        raw_pv = _read_json_strict(pv_dir / f"{jid}.json")
        pv_eval = result_status.validate_operational_preview_evidence(
            raw_pv,
            expected_job_id=jid,
            expected_commit_sha=commit_sha if _SHA40_RE.fullmatch(commit_sha) else None,
        )
        op_status = str(pv_eval.get("status") or "PENDING_PREVIEW_VALIDATION")
        if require_operational_preview_validation and not (pv_eval.get("valid") is True and op_status == "ACTIVE_IN_PREVIEW"):
            job_issues.append(f"OPERATIONAL_PREVIEW_NOT_ACTIVE:{op_status}:{pv_eval.get('reason')}")
            pending_preview_jobs.append(jid)

        job_ok = len(job_issues) == 0
        if not job_ok:
            failing_jobs.append(jid)
        details[jid] = {
            "status": "PASS" if job_ok else "FAIL",
            "commit_sha": commit_sha or None,
            "published_commit": pub_commit or None,
            "published_certification": pub_cert or None,
            "attestation_verified": att_doc is not None and not any(i.startswith("ATTESTATION_") for i in job_issues),
            "operational_validation_status": op_status,
            "issues": job_issues,
        }

    blockers: list[str] = []
    if failing_jobs:
        blockers.append(f"UNCERTIFIED_OR_UNVERIFIED_JOBS:{','.join(failing_jobs)}")
    if pending_preview_jobs:
        blockers.append(f"PENDING_PREVIEW_VALIDATION_JOBS:{','.join(pending_preview_jobs)}")

    certified_count = sum(1 for d in details.values() if d["status"] == "PASS")
    return (
        {
            "status": "PASS" if not failing_jobs else "FAIL",
            "certified_count": certified_count,
            "required_count": len(required_certified_jobs),
            "failing_jobs": failing_jobs,
            "pending_preview_jobs": pending_preview_jobs,
            "details": details,
        },
        blockers,
    )


def evaluate_human_testing_readiness(
    *,
    repo_root: Path | None = None,
    state_root: Path | None = None,
    required_certified_jobs: Sequence[str] = DEFAULT_REQUIRED_CERTIFIED_JOBS,
    storage_snapshot: Mapping[str, Any] | None = None,
    git_convergence_snapshot: Mapping[str, Any] | None = None,
    control_plane_snapshot: Mapping[str, Any] | None = None,
    browser_evidence_snapshot: Mapping[str, Any] | None = None,
    require_operational_preview_validation: bool = True,
    require_live_fault_persistence: bool = False,
    max_telemetry_age_seconds: float = DEFAULT_MAX_TELEMETRY_AGE_SECONDS,
    max_browser_evidence_age_seconds: float = DEFAULT_MAX_BROWSER_EVIDENCE_AGE_SECONDS,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Evalúa fail-closed (MB13) la disponibilidad de Preview para pruebas humanas sin
    valores saludables por defecto ni falsos positivos."""
    rroot = Path(repo_root or os.environ.get("EDARSAHUB_ROOT", "/app")).resolve()
    qroot = Path(state_root) if state_root is not None else (rroot / ".git" / "universal-worker-queue")
    now_dt = _utc_now(now_utc)

    blockers: list[str] = []
    deferred_controls: list[dict[str, Any]] = []

    # 1. Fault reporting contract & live persistence audit
    fault_reporting = verify_fault_reporting_subsystem(rroot)
    if fault_reporting["status"] != "PASS":
        blockers.extend(fault_reporting["issues"] or ["REPORTE_FALLOS_NOT_READY"])
    if fault_reporting["live_persistence_status"] != "LIVE_PERSISTENCE_ACTIVE":
        deferred_controls.append({
            "control": "reporte_fallos_live_sql_persistence",
            "status": fault_reporting["live_persistence_status"],
            "reason": "Sin tabla SQL acreditada con aislamiento de escritura ni endpoint/montaje UI en vivo; validado E2E en laboratorio sintético aislado.",
        })
        if require_live_fault_persistence:
            blockers.append("REPORTE_FALLOS_LIVE_PERSISTENCE_MISSING")

    # 2. Knowledge Loop canonical lessons
    from tools.mirror_sync import worker_repair_auto_loop as auto_loop

    lessons = auto_loop.list_knowledge_lessons(lessons_dir=qroot / "maintenance" / "knowledge_lessons")
    lesson_ids = {str(item.get("lesson_id") or "") for item in lessons}
    missing_lessons = [lid for lid in REQUIRED_KNOWLEDGE_LESSONS if lid not in lesson_ids]
    knowledge_loop = {
        "status": "PASS" if not missing_lessons else "FAIL",
        "total_lessons": len(lessons),
        "required_present": [lid for lid in REQUIRED_KNOWLEDGE_LESSONS if lid in lesson_ids],
        "missing_lessons": missing_lessons,
    }
    if missing_lessons:
        blockers.append(f"KNOWLEDGE_LOOP_LESSONS_MISSING:{','.join(missing_lessons)}")

    # 3. AGENT_STORAGE_POLICY_V1 strict telemetry (zero healthy defaults)
    storage_check, storage_issues = _verify_storage_policy_v1(rroot, storage_snapshot)
    blockers.extend(storage_issues)

    # 4. Git branch convergence (Edarsahub_Desarrollo == origin == mirror)
    git_check, git_issues = _verify_git_convergence(rroot, git_convergence_snapshot)
    blockers.extend(git_issues)

    # 5. Live Control Plane telemetry freshness & storage hygiene
    cp_check, cp_issues = _verify_control_plane_telemetry(
        qroot,
        now_dt=now_dt,
        max_age_seconds=max_telemetry_age_seconds,
        control_plane_snapshot=control_plane_snapshot,
    )
    blockers.extend(cp_issues)

    # 6. Certified jobs: canonical result + published CERTIFIED + SHA attestation + ACTIVE_IN_PREVIEW
    jobs_check, job_blockers = _verify_certified_jobs_full(
        qroot,
        required_certified_jobs,
        require_operational_preview_validation=require_operational_preview_validation,
    )
    blockers.extend(job_blockers)

    # 7. Real Browser runtime certification evidence (Chromium + WebKit/Safari, desktop + mobile)
    browser_check, browser_issues = _verify_browser_certification_evidence(
        qroot,
        now_dt=now_dt,
        max_age_seconds=max_browser_evidence_age_seconds,
        expected_head_sha=git_check.get("head") if git_check.get("converged") else None,
        browser_evidence_snapshot=browser_evidence_snapshot,
    )
    blockers.extend(browser_issues)

    # 8. Normative Máximas de Oro (1-15 sin duplicados) & a11y/browser guards
    maxims_path = rroot / "docs/EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md"
    browser_m3_path = rroot / "backend/tests/test_ux_m03_browser_login_regression.py"
    browser_m11_path = rroot / "backend/tests/test_ux_m11_desktop_mobile_visual_a11y_certification.py"
    a11y_script_path = rroot / "frontend/scripts/validate_ux_accessibility.js"
    maxims_txt = maxims_path.read_text(encoding="utf-8") if maxims_path.is_file() else ""
    maxim_headings = re.findall(r"^### MÁXIMA (\d+):", maxims_txt, flags=re.MULTILINE)
    all_maxims_present = all(str(n) in maxim_headings for n in range(1, 16))
    no_duplicate_maxims = len(maxim_headings) == len(set(maxim_headings))
    normative_ok = (
        maxims_path.is_file()
        and all_maxims_present
        and no_duplicate_maxims
        and browser_m3_path.is_file()
        and browser_m11_path.is_file()
        and a11y_script_path.is_file()
    )
    if not normative_ok:
        blockers.append("NORMATIVE_OR_BROWSER_GUARDS_INCOMPLETE")

    ready = len(blockers) == 0
    return {
        "schema": SCHEMA_HUMAN_TEST_READINESS,
        "evaluated_at_utc": _fmt_utc(now_dt),
        "verdict": "READY_FOR_HUMAN_TESTING" if ready else "NOT_READY",
        "ready": ready,
        "production_touched": False,
        "environment_scope": "Edarsahub_Desarrollo_and_Preview_ONLY",
        "checks": {
            "fault_reporting": fault_reporting,
            "knowledge_loop": knowledge_loop,
            "storage_policy_v1": storage_check,
            "git_convergence": git_check,
            "control_plane_telemetry": cp_check,
            "certified_jobs": jobs_check,
            "browser_certification": browser_check,
            "normative_and_browser_guards": {
                "status": "PASS" if normative_ok else "FAIL",
                "maxims_present": maxims_path.is_file(),
                "all_maxims_1_to_15_present": all_maxims_present,
                "no_duplicate_maxims": no_duplicate_maxims,
                "browser_m3_regression_present": browser_m3_path.is_file(),
                "browser_m11_desktop_mobile_present": browser_m11_path.is_file(),
                "a11y_verifier_present": a11y_script_path.is_file(),
            },
        },
        "deferred_controls": deferred_controls,
        "blockers": blockers,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EDARSAHUB Human-Testing Readiness Evaluator (Fail-Closed)")
    parser.add_argument("--repo-root", default=os.environ.get("EDARSAHUB_ROOT", "/app"))
    parser.add_argument("--require-live-fault-persistence", action="store_true")
    parser.add_argument("--max-telemetry-age", type=float, default=DEFAULT_MAX_TELEMETRY_AGE_SECONDS)
    args = parser.parse_args(argv)

    report = evaluate_human_testing_readiness(
        repo_root=Path(args.repo_root),
        require_live_fault_persistence=bool(args.require_live_fault_persistence),
        max_telemetry_age_seconds=args.max_telemetry_age,
    )
    print(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True))
    return 0 if report["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
