"""Pruebas deterministicas para M0 Scheduler Comercial Recovery R5 (MMB4-MMB5).

Valida:
1. Los 7 detectores permanentes de JARVIS (conciliacion_jarvis.evaluar_salud_scheduler_comercial).
2. Clasificacion Repair Planner + Knowledge Loop (worker_repair_auto_loop) fail-closed sin tocar Produccion.
3. Persistencia de vigilancia dentro de worker_autonomous_continuity (commercial_detail.surveillance).
4. Verificador MB14 fail-closed para HO-COMERCIALANALY-SCHEDULER-52156032A88F195A.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from modules.inteligencia_comercial.conciliacion_jarvis import (
    SCHEMA_COMMERCIAL_SURVEILLANCE,
    evaluar_salud_scheduler_comercial,
    observar_salud_scheduler_comercial,
)
from tools.mirror_sync import worker_autonomous_continuity as continuity
from tools.mirror_sync import worker_cross_domain_handoff as handoff_mod
from tools.mirror_sync import worker_repair_auto_loop as repair_loop


def _healthy_inputs():
    locks = [{
        "JobName": "preview_sync_comercial_abiertas_v2_wake_owner",
        "OwnerID": "runner-gh:1001",
        "hb_age_sec": 15,
        "ttl_sec": 105,
    }]
    ok_det = json.dumps({
        "status": "success",
        "metadata": {
            "result_summary": {
                "unidades_exitosas": 5,
                "unidades_fallidas": 0,
                "detalle_producto_fallidos": 0,
                "pagos_iscam_fallidos": 0,
            }
        },
    })
    runs = [
        {"JobName": "sync_comercial_v2", "RunID": f"c{i}", "Exito": True, "DetallesJSON": ok_det}
        for i in range(3)
    ] + [
        {"JobName": "sync_comercial_abiertas_v2", "RunID": f"o{i}", "Exito": True, "DetallesJSON": ok_det}
        for i in range(3)
    ]
    open_rows = [
        {
            "unidad_negocio_id": u,
            "fecha_operacion": "2026-12-28",
            "row_count": 1,
            "age_minutes": 3,
            "ventas_abiertas": "1000.00",
            "ventas_cerradas_dia": "500.00",
            "total_estimado_dia": "1500.00",
            "tickets_total": 10,
            "pax_total": 25,
        }
        for u in ("130MID", "CIENFUEGOS", "ESTELAR", "130QRO", "ORIGEN")
    ]
    kpi_rows = [
        {
            "unidad_negocio_id": u,
            "fecha_operacion": "2026-12-27",
            "row_count": 1,
            "min_ventas": "50000.00",
            "min_tickets": 20,
            "min_pax": 60,
            "min_propinas": "5000.00",
            "zero_closed_rows": 0,
        }
        for u in ("130MID", "CIENFUEGOS", "ESTELAR", "130QRO", "ORIGEN")
    ]
    detalle = {"estado": "CONCILIADO", "pendientes": [], "pares_sin_evidencia": 0}
    intradia = {"estado": "CONCILIADO", "diferencias": [], "activas": []}
    return locks, runs, open_rows, kpi_rows, detalle, intradia


def test_jarvis_surveillance_healthy_baseline():
    locks, runs, open_rows, kpi_rows, detalle, intradia = _healthy_inputs()
    res = evaluar_salud_scheduler_comercial(
        locks=locks,
        recent_runs=runs,
        open_rows=open_rows,
        kpi_rows=kpi_rows,
        detalle=detalle,
        intradia=intradia,
    )
    assert res["schema"] == SCHEMA_COMMERCIAL_SURVEILLANCE
    assert res["estado"] == "HEALTHY"
    assert res["detectors_total"] == 7
    assert res["anomalies_count"] == 0
    assert all(v is False for v in res["detectors"].values())
    assert res["production_touched"] is False


def test_jarvis_surveillance_detects_all_seven_anomaly_classes():
    partial_det = json.dumps({
        "status": "partial",
        "metadata": {
            "result_summary": {
                "unidades_exitosas": 2,
                "unidades_fallidas": 3,
                "detalle_producto_fallidos": 2,
                "pagos_iscam_fallidos": 0,
            }
        },
    })
    ok_det = json.dumps({
        "status": "success",
        "metadata": {
            "result_summary": {
                "unidades_exitosas": 5,
                "unidades_fallidas": 0,
                "detalle_producto_fallidos": 0,
                "pagos_iscam_fallidos": 0,
            }
        },
    })
    locks = [
        {"JobName": "sync_comercial_abiertas_v2_wake_owner", "OwnerID": "prod-pod:22", "hb_age_sec": 20, "ttl_sec": 100},
        {"JobName": "preview_sync_comercial_abiertas_v2_wake_owner", "OwnerID": "gh-runner:1", "hb_age_sec": 10, "ttl_sec": 110},
        {"JobName": "sync_comercial_v2", "OwnerID": "stuck-pod:99", "hb_age_sec": 450, "ttl_sec": -30},
    ]
    runs = [
        {"JobName": "sync_comercial_abiertas_v2", "RunID": "o1", "Exito": False, "DetallesJSON": partial_det},
        {"JobName": "sync_comercial_abiertas_v2", "RunID": "o2", "Exito": True, "DetallesJSON": ok_det},
        {"JobName": "sync_comercial_abiertas_v2", "RunID": "o3", "Exito": False, "DetallesJSON": partial_det},
        {"JobName": "sync_comercial_abiertas_v2", "RunID": "o4", "Exito": False, "DetallesJSON": partial_det},
        {"JobName": "sync_comercial_v2", "RunID": "c1", "Exito": False, "DetallesJSON": partial_det},
    ]
    open_rows = [
        {
            "unidad_negocio_id": "130MID",
            "fecha_operacion": "2026-12-28",
            "row_count": 1,
            "age_minutes": 45,
            "ventas_abiertas": "100.00",
            "ventas_cerradas_dia": "50.00",
            "total_estimado_dia": "999.00",
            "tickets_total": 5,
            "pax_total": 10,
        },
    ]
    kpi_rows = [
        {
            "unidad_negocio_id": "130MID",
            "fecha_operacion": "2026-12-28",
            "row_count": 2,
            "min_ventas": "0.00",
            "min_tickets": 0,
            "min_pax": 0,
            "min_propinas": "0.00",
            "zero_closed_rows": 1,
        },
    ]
    detalle = {
        "estado": "ESCALAR",
        "pendientes": [{"unidad": "130QRO", "fecha": "2026-12-28", "delta_tickets": 3}],
        "pares_sin_evidencia": 1,
    }
    intradia = {"estado": "DIFERENCIA", "diferencias": [["130MID", "2026-12-28", "venta_runtime"]]}

    res = evaluar_salud_scheduler_comercial(
        locks=locks,
        recent_runs=runs,
        open_rows=open_rows,
        kpi_rows=kpi_rows,
        detalle=detalle,
        intradia=intradia,
    )
    assert res["estado"] == "ESCALAR"
    assert all(res["detectors"].values()), f"Expected all 7 detectors True, got {res['detectors']}"
    codes = {a["code"] for a in res["anomalies"]}
    assert codes == {
        "DUAL_OWNER_DETECTED",
        "ORPHAN_SCHEDULER_LOCK_DETECTED",
        "PARTIAL_SYNC_DETECTED",
        "STALE_COMMERCIAL_DATA_DETECTED",
        "RECONCILIATION_DRIFT_DETECTED",
        "KPI_REGRESSION_DETECTED",
        "RECURRENT_SYNC_FAILURE_DETECTED",
    }

    # Verify Repair Planner + Knowledge Loop classifies every anomaly fail-closed without auto-mutating Production
    for anomaly in res["anomalies"]:
        kl = repair_loop.assess_knowledge_loop_cycle(
            incident_id=f"TEST-{anomaly['code']}",
            status=res["estado"],
            blockers=[anomaly["error_code"]],
            error_code=anomaly["error_code"],
            source_job_id="HO-COMERCIALANALY-SCHEDULER-52156032A88F195A",
            causal_evidence={"metrics": anomaly["metrics"]},
        )
        assert kl["production_touched"] is False
        assert kl["classification"]["human_approval_required"] is True
        assert kl["classification"]["auto_repair_allowed"] is False
        assert kl["next_step"] == "HUMAN_APPROVAL_REQUIRED"


def test_observar_salud_scheduler_comercial_calls_four_readonly_queries():
    locks, runs, open_rows, kpi_rows, detalle, intradia = _healthy_inputs()
    replies = iter([locks, runs, open_rows, kpi_rows])
    res = observar_salud_scheduler_comercial(
        lambda sql: next(replies),
        detalle=detalle,
        intradia=intradia,
    )
    assert res["estado"] == "HEALTHY"
    assert res["detectors_total"] == 7


def test_continuity_persists_surveillance_and_knowledge_loop_lesson_has_certified_sha(tmp_path):
    lessons = {item["lesson_id"]: item for item in repair_loop.list_knowledge_lessons()}
    lesson = lessons["LESSON-P0-COMERCIAL-SCHEDULER-DUAL-OWNER-AND-HOLIDAY-HOMOLOGATION-20261229"]
    assert lesson["certified_commit_sha"] == "f3905829dcf72fab5eeb2b8e437b543d493cd1d2"
    assert lesson["certification"] == "CERTIFIED"
    assert lesson["production_touched"] is False

    locks, runs, open_rows, kpi_rows, detalle, intradia = _healthy_inputs()
    surv = evaluar_salud_scheduler_comercial(
        locks=locks,
        recent_runs=runs,
        open_rows=open_rows,
        kpi_rows=kpi_rows,
        detalle=detalle,
        intradia=intradia,
    )
    state = {}
    sample_payload = {
        "estado": "CONCILIADO",
        "cobertura_completa": True,
        "run_id": "run-r5-1",
        "pendientes": [],
        "escalados_ahora": [],
        "resueltos": [],
        "checked_at_utc": "2026-12-29T03:15:00Z",
        "intradia": {
            "estado": "CONCILIADO",
            "run_id": "run-r5-1",
            "diferencias": [],
            "pendientes": [],
            "verificados": [["130MID", "2026-12-28"]],
            "unidades_sin_par_abierto": [],
            "cobertura_completa": True,
        },
        "surveillance": surv,
    }
    summary = continuity._record_commercial_detail(state, (None, sample_payload))
    assert summary["surveillance"]["estado"] == "HEALTHY"
    assert state["commercial_detail"]["surveillance"]["detectors_total"] == 7


def test_mb14_domain_verifier_validates_scheduler_handoff_criteria_fail_closed(tmp_path):
    state_root = tmp_path / "universal-worker-queue"
    att_dir = tmp_path / "mirror-sync" / "reporting" / "test_attestations"
    state_root.mkdir(parents=True)
    att_dir.mkdir(parents=True)
    sha = "f3905829dcf72fab5eeb2b8e437b543d493cd1d2"
    (att_dir / f"{sha}.json").write_text(json.dumps({
        "schema": "edarsahub.test-attestation.v1",
        "job_id": "M0-SCHEDULER-COMERCIAL-RECOVERY-R4-20261229",
        "source_sha": sha,
        "tests": "PASS",
        "quality_gate": "PASS",
        "production_touched": False,
    }), encoding="utf-8")

    handoff = {
        "handoff_id": "HO-COMERCIALANALY-SCHEDULER-52156032A88F195A",
        "acceptance_criteria": [
            "scheduler_failure_evidence",
            "affected_operating_dates_verified",
            "idempotent_recovery_plan",
            "production_touched_false",
        ],
    }
    certified_evidence = {
        "job_id": "M0-SCHEDULER-COMERCIAL-RECOVERY-R4-20261229",
        "commit_sha": sha,
        "certification": "CERTIFIED",
        "status": "INTEGRATED",
        "tests": "PASS",
        "quality_gate": "PASS",
        "production_touched": False,
    }
    assessment = handoff_mod.verify_domain_acceptance_criteria_from_evidence(
        handoff,
        certified_evidence,
        repo_root=ROOT,
        state_root=state_root,
    )
    assert assessment is not None
    assert assessment["satisfied"] is True
    assert assessment["unmet_criteria"] == []

    # Fail-closed when attestation is missing
    (att_dir / f"{sha}.json").unlink()
    failed = handoff_mod.verify_domain_acceptance_criteria_from_evidence(
        handoff,
        certified_evidence,
        repo_root=ROOT,
        state_root=state_root,
    )
    assert failed is not None
    assert failed["satisfied"] is False
    assert len(failed["unmet_criteria"]) == 3
