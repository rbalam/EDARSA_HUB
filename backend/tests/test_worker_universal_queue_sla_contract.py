from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BRIDGE = ROOT / 'tools/mirror_sync/universal_job_bridge.py'
DISPATCHER = ROOT / 'tools/mirror_sync/universal_job_dispatcher.py'
CONTROL = ROOT / 'tools/mirror_sync/worker_control_plane.py'
HEALTH = ROOT / 'tools/mirror_sync/runtime_health_publisher.py'


def test_inbox_is_history_and_results_deduplicate_jobs():
    text = BRIDGE.read_text(encoding='utf-8')
    assert 'for folder in (PENDING, PROCESSING, DONE)' in text
    assert 'result_retry = preexecution_infrastructure_retry_decision(name)' in text
    assert 'worker_queue/inbox is immutable audit history' in text
    assert 'retry_decision = rejected_correction_retry_decision(name, raw, job)' in text
    assert 'REJECTED_REASON_NOT_CORRECTABLE' in text


def test_dispatcher_tracks_runtime_and_only_releases_created_claims():
    text = DISPATCHER.read_text(encoding='utf-8')
    assert 'agent_guard_claim_created = False' in text
    assert 'agent_guard_claim_created = True' in text
    assert 'if agent_guard_claim_created:' in text
    assert 'agent_guard_release"] = "NOT_REQUIRED"' in text
    assert 'current_job_id' in text
    assert 'last_terminal_utc' in text


def test_dispatcher_uses_serial_slot_runtime_without_parallel_execution():
    text = DISPATCHER.read_text(encoding='utf-8')
    assert "heartbeat_slot" in text
    assert "load_slot" in text
    assert "create_slot" in text
    assert "reclaim_stale_slot" in text
    assert "release_slot" in text
    assert "update_slot_state" in text
    assert 'slot_id = "readonly-1" if slot_class == "READ_ONLY" else "mutation-1"' in text
    assert 'result["slot_recovery"] = reclaim_stale_slot(' in text
    assert 'heartbeat_stale_seconds=90' in text
    assert text.index('reclaim_stale_slot(') < text.index('create_slot(')
    assert 'create_slot(' in text
    assert 'update_slot_state(slot_id, "RUNNING"' in text
    assert 'update_slot_state(slot_id, "TERMINALIZING"' in text
    assert 'release_slot(slot_id)' in text
    assert 'result["parallel_execution_enabled"] = False' in text


def test_dispatcher_claim_is_atomic_and_execution_is_outside_lock():
    text = DISPATCHER.read_text(encoding='utf-8')
    assert 'def claim_one() -> Path | None:' in text
    assert 'with LOCK_FILE.open("a+") as lock:' in text
    assert 'os.replace(selected, processing)' in text
    assert 'return process_one(claimed, already_claimed=True)' in text
    claim_start = text.index('def claim_one() -> Path | None:')
    dispatch_start = text.index('def dispatch() -> int:')
    claim_block = text[claim_start:dispatch_start]
    assert 'process_one(' not in claim_block


def test_preferred_job_is_boost_not_global_freeze():
    text = DISPATCHER.read_text(encoding='utf-8')
    assert 'PREFERRED_JOB_STALE_IGNORED' in text
    assert 'WAITING_PREFERRED_JOB' not in text
    assert 'return jobs[0], False' in text


def test_stale_processing_is_requeued_once_then_terminal():
    text = CONTROL.read_text(encoding='utf-8')
    assert '_worker_stale_requeue_count' in text
    assert 'retry_count >= 1' in text
    assert 'processing_stale_after_single_requeue' in text


def test_long_check_renews_only_the_owning_slot_past_the_processing_grace(tmp_path, monkeypatch):
    import importlib.util
    import os
    import subprocess
    from types import SimpleNamespace

    monkeypatch.syspath_prepend(str(DISPATCHER.parent))
    spec = importlib.util.spec_from_file_location("sla_dispatcher_validation", DISPATCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    clock = [0.0]
    events = []
    pid = os.getpid()
    claim = dict(job_id="TEST-LONG", slot_id="mutation-1", worker_pid=pid,
                 execution_pid=pid, state="RUNNING", claimed_at_utc="initial")
    current = dict(claim)
    monkeypatch.setattr(module, "LOCK_FILE", tmp_path / "dispatcher.lock")
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(module, "load_slot", lambda name: current)
    monkeypatch.setattr(module, "heartbeat_slot",
                        lambda name, execution_pid: events.append((name, execution_pid, clock[0])))

    class TimedProcess:
        def wait(self, timeout):
            assert 0 < timeout <= 20
            clock[0] += timeout
            if clock[0] <= 140:
                raise subprocess.TimeoutExpired("simulated", timeout)
            return 0

    monkeypatch.setattr(module, "subprocess", SimpleNamespace(
        STDOUT=subprocess.STDOUT, TimeoutExpired=subprocess.TimeoutExpired,
        CompletedProcess=subprocess.CompletedProcess, Popen=lambda *args, **kw: TimedProcess()
    ))
    token = module._ACTIVE_SLOT.set(claim)
    try:
        result = module.run_check_process(["simulated"], cwd=tmp_path, timeout=200)
        assert result.returncode == 0
        assert events == [("mutation-1", pid, moment) for moment in range(0, 161, 20)]
        current["job_id"] = "OTHER-JOB"
        assert not module.heartbeat_active_slot()
        assert len(events) == 9
    finally:
        module._ACTIVE_SLOT.reset(token)


def test_long_checks_refresh_existing_slot_ownership():
    text = DISPATCHER.read_text(encoding='utf-8')
    assert 'heartbeat_active_slot' in text
    assert 'run_check_process' in text
    assert 'heartbeat_slot(' in text
    assert 'time.monotonic()' in text
    assert 'subprocess.Popen(' in text


def test_health_exposes_sla_metrics():
    text = HEALTH.read_text(encoding='utf-8')
    for token in ('queue_depth','oldest_pending_age_seconds','intake_sla_seconds','intake_sla_breached','current_job_id','last_terminal_utc'):
        assert token in text


def test_dispatcher_treats_missing_slot_as_already_released_only_during_cleanup():
    text = DISPATCHER.read_text(encoding='utf-8')
    assert "heartbeat_slot" in text
    assert "load_slot" in text
    assert "create_slot" in text
    assert "reclaim_stale_slot" in text
    assert "release_slot" in text
    assert "update_slot_state" in text
    assert 'from worker_slot_runtime import SlotRuntimeError' in text
    assert 'except SlotRuntimeError as exc:' in text
    assert 'if str(exc) == "SLOT_NOT_FOUND":' in text
    assert 'result["slot_release"] = "ALREADY_RELEASED"' in text
    assert 'slot_release_failed:{type(exc).__name__}:{exc}' in text
