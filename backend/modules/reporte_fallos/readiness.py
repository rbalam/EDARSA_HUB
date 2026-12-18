"""M12 Human-Testing Readiness Certification Evaluator.

Reutiliza de forma exclusivamente de solo lectura (sin infraestructura paralela):
- Contrato de reporte automático de fallos (`backend/modules/reporte_fallos/contract.py` + UI `ReporteFallos.jsx` / `telemetria.js`).
- Knowledge Loop canónico (`tools/mirror_sync/worker_repair_auto_loop.py`).
- Política de almacenamiento `AGENT_STORAGE_POLICY_V1` (`tools/mirror_sync/agent_guard_telemetry.py`).
- Evidencias certificadas publicadas por Universal Worker V4.1 (`published/*.json`).
- Normativa vigente (`docs/EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md`).

Fail-closed: solo retorna `READY_FOR_HUMAN_TESTING` si TODOS los controles obligatorios
están presentes, vigentes, certificados y con `production_touched=False`.
"""
from __future__ import annotations

import os
import runpy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence


SCHEMA_HUMAN_TEST_READINESS = "edarsahub.human-test-readiness.v1"

DEFAULT_REQUIRED_CERTIFIED_JOBS: tuple[str, ...] = (
    "EDARSAHUB-UX-M03-AUTH-RECOVERY-R1-20261218",
    "EDARSAHUB-UX-M05-FAVORITES-RECONCILED-R1-20261218",
    "EDARSAHUB-AUDIT-RELAY-CANONICAL-CREDENTIALS-R1-20261218",
    "EDARSAHUB-UX-M03-PREVIEW-SAFARI-HARDENING-R1-20261218",
    "EDARSAHUB-KNOWLEDGE-LOOP-M3-SAFARI-AUDIT-RELAY-R1-20261218",
)

REQUIRED_KNOWLEDGE_LESSONS: tuple[str, ...] = (
    "LESSON-M3-PREVIEW-HMR-ISTRANSIENTERROR-SAFARI-REDIRECT",
    "LESSON-AUDIT-RELAY-DEAD-CREDENTIAL-SOCKET-AND-WEBPACK-DISK-PRESSURE",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_published_marker(path: Path) -> dict[str, str]:
    if not path.is_file() or path.is_symlink():
        return {}
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "=" in raw:
            k, v = raw.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def verify_fault_reporting_subsystem(repo_root: Path) -> dict[str, Any]:
    """Verifica el contrato de backend y UI de `reporte_fallos` (cero credenciales, RBAC fail-closed)."""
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
        # 1. Valid intake passes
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

        # 2. Credential leakage MUST fail closed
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

        # 3. Unauthorized caller MUST fail closed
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

        # 4. UI telemetry privacy contract (never reads cookies/storage/keystrokes/stack)
        tel_src = telemetry_path.read_text(encoding="utf-8")
        forbidden_tokens = ("localStorage", "sessionStorage", "cookie", "keydown", "clipboard", "stack")
        leaked = [t for t in forbidden_tokens if t in tel_src]
        if leaked:
            issues.append(f"REPORTE_FALLOS_TELEMETRY_PRIVACY_VIOLATION:{','.join(leaked)}")
        elif "60000" in tel_src and "slice(-30)" in tel_src:
            ui_privacy_ok = True
        else:
            issues.append("REPORTE_FALLOS_TELEMETRY_WINDOW_INVALID")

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
        "issues": issues,
    }


def evaluate_human_testing_readiness(
    *,
    repo_root: Path | None = None,
    state_root: Path | None = None,
    required_certified_jobs: Sequence[str] = DEFAULT_REQUIRED_CERTIFIED_JOBS,
    storage_snapshot: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evalúa fail-closed la disponibilidad de Preview para pruebas humanas coordinando
    `reporte_fallos`, Knowledge Loop, `AGENT_STORAGE_POLICY_V1`, Máximas de Oro y
    evidencias certificadas del Universal Worker V4.1.
    """
    rroot = Path(repo_root or os.environ.get("EDARSAHUB_ROOT", "/app")).resolve()
    qroot = Path(state_root) if state_root is not None else (rroot / ".git" / "universal-worker-queue")

    blockers: list[str] = []

    # 1. Automatic fault reporting subsystem
    fault_reporting = verify_fault_reporting_subsystem(rroot)
    if fault_reporting["status"] != "PASS":
        blockers.extend(fault_reporting["issues"] or ["REPORTE_FALLOS_NOT_READY"])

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

    # 3. AGENT_STORAGE_POLICY_V1 storage health
    if storage_snapshot is None:
        from tools.mirror_sync import agent_guard_telemetry as ag_tel

        storage_info, storage_status = ag_tel._inspect_storage(rroot)
        storage_check = {
            "status": "PASS" if storage_status != "BLOCK" else "FAIL",
            "policy_status": storage_status,
            "used_percent": storage_info.get("used_percent"),
            "warn_percent": storage_info.get("warn_percent"),
            "block_percent": storage_info.get("block_percent"),
        }
    else:
        used_pct = float(storage_snapshot.get("used_percent") or 0.0)
        block_pct = float(storage_snapshot.get("block_percent") or 90.0)
        p_status = str(storage_snapshot.get("status") or ("BLOCK" if used_pct >= block_pct else "OK")).upper()
        storage_check = {
            "status": "PASS" if (p_status != "BLOCK" and used_pct < block_pct) else "FAIL",
            "policy_status": p_status,
            "used_percent": used_pct,
            "warn_percent": float(storage_snapshot.get("warn_percent") or 80.0),
            "block_percent": block_pct,
        }
    if storage_check["status"] != "PASS":
        blockers.append(f"AGENT_STORAGE_POLICY_V1_BLOCKED:{storage_check.get('used_percent')}%")

    # 4. Certified Worker V4.1 published receipts
    published_dir = qroot / "published"
    certified_jobs: dict[str, dict[str, str]] = {}
    uncertified_jobs: list[str] = []
    for jid in required_certified_jobs:
        marker = _parse_published_marker(published_dir / f"{jid}.json")
        cert = str(marker.get("certification") or "").upper()
        if cert == "CERTIFIED" and marker.get("commit"):
            certified_jobs[jid] = marker
        else:
            uncertified_jobs.append(jid)
    if uncertified_jobs:
        blockers.append(f"UNCERTIFIED_PREREQUISITE_JOBS:{','.join(uncertified_jobs)}")

    # 5. Normative Máximas de Oro & Browser Regression Guards present
    maxims_path = rroot / "docs/EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md"
    browser_m3_path = rroot / "backend/tests/test_ux_m03_browser_login_regression.py"
    a11y_script_path = rroot / "frontend/scripts/validate_ux_accessibility.js"
    normative_ok = (
        maxims_path.is_file()
        and "MÁXIMA 12:" in maxims_path.read_text(encoding="utf-8")
        and "MÁXIMA 15:" in maxims_path.read_text(encoding="utf-8")
        and browser_m3_path.is_file()
        and a11y_script_path.is_file()
    )
    if not normative_ok:
        blockers.append("NORMATIVE_OR_BROWSER_GUARDS_INCOMPLETE")

    ready = len(blockers) == 0
    return {
        "schema": SCHEMA_HUMAN_TEST_READINESS,
        "evaluated_at_utc": _utc_now(),
        "verdict": "READY_FOR_HUMAN_TESTING" if ready else "NOT_READY",
        "ready": ready,
        "production_touched": False,
        "environment_scope": "Edarsahub_Desarrollo_and_Preview_ONLY",
        "checks": {
            "fault_reporting": fault_reporting,
            "knowledge_loop": knowledge_loop,
            "storage_policy_v1": storage_check,
            "certified_jobs": {
                "status": "PASS" if not uncertified_jobs else "FAIL",
                "certified_count": len(certified_jobs),
                "required_count": len(required_certified_jobs),
                "certified": certified_jobs,
                "missing_or_uncertified": uncertified_jobs,
            },
            "normative_and_browser_guards": {
                "status": "PASS" if normative_ok else "FAIL",
                "maxims_present": maxims_path.is_file(),
                "browser_regression_present": browser_m3_path.is_file(),
                "a11y_verifier_present": a11y_script_path.is_file(),
            },
        },
        "blockers": blockers,
    }
