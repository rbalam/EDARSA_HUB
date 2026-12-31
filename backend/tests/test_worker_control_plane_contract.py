from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTROL = ROOT / "tools" / "mirror_sync" / "worker_control_plane.py"
MIRROR = ROOT / "tools" / "mirror_sync" / "mirror_sync_worker.sh"


def test_control_plane_is_independent_and_supervised():
    control = CONTROL.read_text(encoding="utf-8")
    mirror = MIRROR.read_text(encoding="utf-8")

    assert "edarsahub.worker-control-plane.v1" in control

    # Supervisor owns the control-plane lifecycle independently.
    assert "start_control_plane" not in mirror
    assert "ensure_control_plane" not in mirror
    assert "stop_control_plane" not in mirror
    assert "CONTROL_PLANE_STARTED=YES" not in mirror


def test_orphan_claims_are_quarantined_not_deleted():
    from inspect import getsource
    from tools.mirror_sync import worker_control_plane as plane

    # The separate stale tmp-file cleanup is allowed to unlink empty runtime files.
    text = getsource(plane.reconcile_agent_guard_orphans)
    assert "AGENT_GUARD_ORPHAN_QUARANTINED" in text
    assert "shutil.move" in text
    assert "pid_alive" in text
    assert "CLAIM_GRACE" in text
    assert "unlink(" not in text


def test_quarantine_preserves_claim_bytes_and_leaves_active_claims_in_place(tmp_path, monkeypatch):
    import json
    import os
    from tools.mirror_sync import worker_control_plane as plane

    for name in ("GIT", "AGENT_GUARD", "AGENT_QUARANTINE", "RUNTIME"):
        directory = tmp_path / name
        directory.mkdir()
        monkeypatch.setattr(plane, name, directory)
    events = []
    monkeypatch.setattr(plane, "audit", lambda event, **fields: events.append(event))
    monkeypatch.setattr(plane, "epoch", lambda: 10000)
    monkeypatch.setattr(plane, "CLAIM_GRACE", 90)
    monkeypatch.setattr(plane, "pid_alive", lambda pid: pid == 1234)
    claims = plane.AGENT_GUARD / "claims"
    claims.mkdir()
    saved = {}
    for case, pid, stamp, state in (
        ("orphan", 4321, 9000, "ACTIVE"), ("live", 1234, 9000, "ACTIVE"),
        ("recent", 4321, 9999, "ACTIVE"), ("released", 4321, 9000, "RELEASED"),
    ):
        path = claims / ("worker-" + case + ".json")
        saved[case] = json.dumps({"pid": pid, "status": state, "case": case}).encode()
        path.write_bytes(saved[case])
        os.utime(path, (stamp, stamp))
    empty = plane.RUNTIME / "tmp-empty"
    keep = plane.RUNTIME / "tmp-nonempty"
    empty.touch()
    keep.write_bytes(b"keep")
    for item in (empty, keep):
        os.utime(item, (1, 1))
    result = plane.reconcile_agent_guard_orphans()
    assert result["quarantined"] == result["live"] == result["recent"] == 1
    assert events.count("AGENT_GUARD_ORPHAN_QUARANTINED") == 1
    assert not (claims / "worker-orphan.json").exists()
    moved = list(plane.AGENT_QUARANTINE.glob("*/claims/worker-orphan.json"))
    assert len(moved) == 1 and moved[0].read_bytes() == saved["orphan"]
    for case in ("live", "recent", "released"):
        assert (claims / ("worker-" + case + ".json")).read_bytes() == saved[case]
    assert not empty.exists() and keep.read_bytes() == b"keep"
    assert plane.reconcile_agent_guard_orphans()["quarantined"] == 0
    assert moved[0].read_bytes() == saved["orphan"]


def test_stale_processing_preserves_each_live_slot_and_requeues_only_once(tmp_path, monkeypatch):
    import json
    import os
    from tools.mirror_sync import worker_control_plane as plane

    for key in ("RUNTIME", "STATE", "PENDING", "PROCESSING", "REJECTED", "RESULTS"):
        location = tmp_path / key
        location.mkdir()
        monkeypatch.setattr(plane, key, location)
    monkeypatch.setattr(plane, "audit", lambda *args, **kw: None)
    monkeypatch.setattr(plane, "PROCESSING_GRACE", 120)
    monkeypatch.setattr(plane, "OPERATIONAL_PROCESSING_GRACE", 120)
    monkeypatch.setattr(plane, "epoch", lambda: 1000)
    slots = {}
    monkeypatch.setattr(plane, "load_slot", slots.get)
    monkeypatch.setattr(plane, "slot_is_live",
                        lambda slot, heartbeat_stale_seconds: slot["age"] <= heartbeat_stale_seconds)
    for slot_id, mode in (("readonly-1", "READ_ONLY"), ("mutation-1", "MUTATION")):
        job_id = "JOB-" + mode
        path = plane.PROCESSING / (job_id + ".json")
        path.write_text(json.dumps({"job": {"job_id": job_id, "mode": mode}}), encoding="utf-8")
        os.utime(path, (1, 1))
        slots[slot_id] = dict(slot_id=slot_id, job_id=job_id, state="RUNNING", age=20)
        assert not plane.active_execution_ownership("OTHER", heartbeat_stale_seconds=120)["active"]
        assert plane.requeue_stale_processing() == 0
        assert path.exists() and not (plane.PENDING / path.name).exists()
        slots[slot_id]["age"] = 121
        assert plane.requeue_stale_processing() == 1
        pending = plane.PENDING / path.name
        assert json.loads(pending.read_text())["_worker_stale_requeue_count"] == 1
        assert plane.requeue_stale_processing() == 0
        assert not (plane.RESULTS / path.name).exists()


def test_runtime_self_heal_detects_generation_heartbeat_and_pid():
    text = CONTROL.read_text(encoding="utf-8")
    assert "GENERATION_STALE" in text
    assert "HEARTBEAT_STALE" in text
    assert "PID_DEAD" in text
    assert "request_universal_restart" in text
    assert 'cycle = read_text(RUNTIME / "last_cycle_utc")' in text
    assert "heartbeat_stale = cycle_age is None" in text
    assert "last_receive_utc" in text
    assert '"last_cycle_age_seconds": cycle_age' in text
    assert "current_job_id" in text
    assert "active_execution_ownership" in text
    assert "heartbeat_deferred_for_active_job" in text
    assert "WORKER_HEARTBEAT_STALE_DEFERRED_ACTIVE_JOB" in text


def test_runtime_self_heal_does_not_restart_idle_worker_with_fresh_cycle(
    monkeypatch,
):
    from tools.mirror_sync import worker_control_plane as control

    fresh_cycle = datetime.now(timezone.utc).isoformat()
    values = {
        "generation": "test-generation",
        "pid": "4242",
        "last_cycle_utc": fresh_cycle,
        "last_receive_utc": "2000-01-01T00:00:00+00:00",
        "current_job_id": "",
    }

    monkeypatch.setattr(
        control,
        "expected_generation",
        lambda: "test-generation",
    )
    monkeypatch.setattr(
        control,
        "read_text",
        lambda path: values.get(path.name, ""),
    )
    monkeypatch.setattr(control, "pid_alive", lambda pid: pid == 4242)
    restarts = []
    monkeypatch.setattr(
        control,
        "request_universal_restart",
        lambda reason: restarts.append(reason) or True,
    )

    state = control.heal_runtime_generation_and_heartbeat()
    assert state["runtime_repair_needed"] is False
    assert state["last_cycle_age_seconds"] <= control.HEARTBEAT_STALE
    assert state["last_receive_age_seconds"] > control.HEARTBEAT_STALE
    assert restarts == []


def test_worktree_recovery_is_preserving_and_fast_forward_only():
    text = CONTROL.read_text(encoding="utf-8")

    # El contrato FF autoritativo usa rev-list para comprobar
    # que local no tenga commits exclusivos y que remoto esté adelante.
    assert '"rev-list", "--left-right", "--count"' in text
    assert "local_ahead != 0 or remote_ahead <= 0" in text

    assert "DEFER_LOCAL_DIRTY" in text
    assert "FAST_FORWARD_DEFERRED_LOCAL_DIRTY" in text

    assert '"stash", "push", "--include-untracked"' not in text
    assert '"reset"' not in text
    assert '"clean"' not in text
    assert '"rebase"' not in text

    assert "FAST_FORWARD_APPLIED" in text
    assert "SKIP_NON_FF" in text


def test_stale_processing_is_idempotently_requeued():
    text = CONTROL.read_text(encoding="utf-8")
    assert "STALE_PROCESSING_REQUEUED" in text
    assert "if target.exists()" in text
    assert "os.replace(path, target)" in text


def test_stale_processing_defers_only_for_live_canonical_ownership():
    text = CONTROL.read_text(encoding="utf-8")
    assert "active_execution_ownership" in text
    assert "STALE_PROCESSING_DEFERRED_ACTIVE_OWNERSHIP" in text
    assert "load_slot" in text
    assert "slot_is_live" in text
    assert "reconciler_fresh" in text
    assert "owner_pid_alive" in text


def test_known_worker_blocker_routes_through_learned_capability():
    text = CONTROL.read_text(encoding="utf-8")
    assert "learned_registry.iter_learned_capabilities()" in text
    assert "blocker_signature" in text
    assert "learned_capability.required_paths" in text
    assert "KNOWN_BLOCKER_CAPABILITY_AMBIGUOUS" in text


def test_production_is_explicitly_out_of_scope():
    text = CONTROL.read_text(encoding="utf-8")
    assert '"production_touched": False' in text
    assert "Edarsahub_Produccion" not in text
