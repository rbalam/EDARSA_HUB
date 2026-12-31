"""MB15: Validación E2E aislada y 100% sintética del flujo completo de reporte automático de fallos:
captura de pantalla -> telemetría real (`telemetria.js` en Node.js) -> recepción y validación RBAC/credenciales
(`contract.py`) -> clasificación y diagnóstico (`pipeline.py`) -> vinculación Knowledge Loop -> trazabilidad
en laboratorio aislado.

Si no existe aislamiento de escritura SQL en vivo, detiene explícitamente las pruebas de persistencia real
(`live_sql_persistence_skipped=True`) sin tocar SQL EDARSAHUB ni Producción.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for p in (str(REPO_ROOT), str(BACKEND_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from modules.reporte_fallos.pipeline import (
    SCHEMA_FAULT_REPORT_TRACE,
    detect_live_persistence_isolation_status,
    make_synthetic_png_bytes,
    process_synthetic_fault_report,
)


def _capture_synthetic_telemetry_events_from_real_js() -> list[dict]:
    """Ejecuta `frontend/src/components/reporteFallos/telemetria.js` real en Node.js."""
    tel_path = REPO_ROOT / "frontend/src/components/reporteFallos/telemetria.js"
    node_code = f"""
    const fs = require('fs');
    const vm = require('vm');
    const raw = fs.readFileSync({json.dumps(str(tel_path))}, 'utf8')
      .replace(/export function createTelemetry/, 'function createTelemetry')
      + '\\nmodule.exports = {{ createTelemetry }};';
    const box = {{ module: {{ exports: {{}} }}, exports: {{}} }};
    vm.runInNewContext(raw, box, {{ filename: 'telemetria.js' }});
    let t = 10000;
    const tel = box.module.exports.createTelemetry(() => t);
    tel.record('js');
    t += 1500;
    tel.record('server');
    t += 500;
    console.log(JSON.stringify(tel.snapshot()));
    """
    proc = subprocess.run(["node", "-e", node_code], capture_output=True, text=True, check=True, timeout=15)
    events = json.loads(proc.stdout.strip())
    assert len(events) == 2
    assert events[0]["kind"] == "js" and events[0]["ageMs"] == 2000
    assert events[1]["kind"] == "server" and events[1]["ageMs"] == 500
    return events


def test_mb15_full_isolated_synthetic_e2e_from_screenshot_to_knowledge_loop(tmp_path):
    events = _capture_synthetic_telemetry_events_from_real_js()
    screenshot = make_synthetic_png_bytes(4, 4)
    lab_root = tmp_path / "accredited_synthetic_fault_lab"

    trace = process_synthetic_fault_report(
        {
            "action": "Iniciar sesión en Preview desde Safari",
            "actual": "Apareció TypeError isTransientError is not a function tras respuesta 520",
            "expected": "Mantener sesión o mostrar mensaje claro sin romper pantalla",
            "blocked": True,
            "events": events,
        },
        tester_id="SYNTH-TESTER-QA-001",
        trusted_scope={"user_id": 999001, "empresa_id": 1, "sucursal_id": 1},
        permitted=True,
        images=[screenshot],
        repo_root=REPO_ROOT,
        isolated_lab_root=lab_root,
        synthetic_only=True,
    )

    assert trace["schema"] == SCHEMA_FAULT_REPORT_TRACE
    assert trace["synthetic_only"] is True
    assert trace["production_touched"] is False
    assert trace["persistence_mode"] == "ISOLATED_SYNTHETIC_LAB_ONLY"
    assert trace["live_sql_persistence_skipped"] is True
    assert trace["screenshot_count"] == 1
    assert len(trace["screenshot_sha256s"][0]) == 64
    assert trace["event_count"] == 2
    assert trace["classification"]["ux_category"] == "AUTH_RECOVERY_FRONTEND"
    assert trace["classification"]["severity"] == "P0_BLOCKER"
    assert trace["diagnosis"]["known_pattern_matched"] is True
    matched_ids = {m["lesson_id"] for m in trace["knowledge_loop_matches"]}
    assert "LESSON-M3-PREVIEW-HMR-ISTRANSIENTERROR-SAFARI-REDIRECT" in matched_ids

    # Verify trace artifact persisted ONLY in isolated synthetic lab
    artifact_path = Path(trace["trace_artifact_path"])
    assert artifact_path.is_file()
    assert artifact_path.parent == lab_root.resolve()
    persisted = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert persisted["report_id"] == trace["report_id"]
    assert persisted["trace_id"] == trace["trace_id"]


def test_mb15_fail_closed_blocks_credentials_non_synthetic_and_repo_writes(tmp_path):
    screenshot = make_synthetic_png_bytes()
    lab_root = tmp_path / "isolated_lab"

    # 1. Credential leak rejected fail-closed
    with pytest.raises(ValueError, match="credenciales"):
        process_synthetic_fault_report(
            {
                "action": "Login",
                "actual": "Falló con token=abc123secret",
                "expected": "Acceso",
                "blocked": True,
                "events": [],
            },
            tester_id="SYNTH-TESTER-QA-002",
            trusted_scope={"user_id": 999001, "empresa_id": 1, "sucursal_id": 1},
            permitted=True,
            images=[screenshot],
            repo_root=REPO_ROOT,
            isolated_lab_root=lab_root,
        )

    # 2. Non-synthetic tester prefix rejected fail-closed
    with pytest.raises(ValueError, match="SYNTHETIC_TESTER_PREFIX_REQUIRED"):
        process_synthetic_fault_report(
            {
                "action": "Probar",
                "actual": "Error",
                "expected": "OK",
                "blocked": False,
                "events": [],
            },
            tester_id="REAL-USER-8",
            trusted_scope={"user_id": 8, "empresa_id": 1, "sucursal_id": 1},
            permitted=True,
            images=[],
            repo_root=REPO_ROOT,
            isolated_lab_root=lab_root,
        )

    # 3. Attempting to write inside /app operational repo rejected fail-closed
    with pytest.raises(PermissionError, match="ISOLATED_LAB_MUST_BE_OUTSIDE_REPO"):
        process_synthetic_fault_report(
            {
                "action": "Probar",
                "actual": "Error",
                "expected": "OK",
                "blocked": False,
                "events": [],
            },
            tester_id="SYNTH-TESTER-QA-003",
            trusted_scope={"user_id": 999001, "empresa_id": 1, "sucursal_id": 1},
            permitted=True,
            images=[],
            repo_root=REPO_ROOT,
            isolated_lab_root=REPO_ROOT / "tmp",
        )

    # 4. Live persistence audit honestly reports deferred state when no live SQL route/mount exists
    live_audit = detect_live_persistence_isolation_status(REPO_ROOT)
    assert live_audit["mode"] in {"ISOLATED_SYNTHETIC_LAB_ONLY", "LIVE_PERSISTENCE_ACTIVE"}
    if not live_audit["live_persistence_available"]:
        assert live_audit["stop_reason"] == "NO_ACCREDITED_SQL_WRITE_ISOLATION_OR_LIVE_ENDPOINT"
