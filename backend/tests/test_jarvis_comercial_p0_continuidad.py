"""Continuidad de dependencias comerciales sin aceptar evidencia genérica."""
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tools.mirror_sync import worker_cross_domain_handoff as ho
from tools.mirror_sync import worker_autonomous_continuity as continuity


class CommercialObservationTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "results").mkdir()
        self.at = datetime.now(timezone.utc).replace(microsecond=0)

    def record(self, target):
        jid = "JOB-TEST-" + target
        criteria = sorted(ho._COMMERCIAL_OBSERVATION_CRITERIA[target])
        actor = "universal-worker-v4:" + target + ":SEMANTIC_RESOLUTION_OWNER"
        cap = "REPOSITORY_CONTRACT_AUDIT_BOUNDED"
        result = dict(schema="edarsahub.worker-result.v2", job_id=jid, quality_gate="PASS",
                      tests="PASS", blockers=[], files_changed=[], status="READ_ONLY_COMPLETE",
                      production_touched=False, certification="CERTIFIED_READ_ONLY",
                      completed_at_utc=ho.utc_now(), scheduling={"bounded_context": target})
        (self.root / "results" / (jid + ".json")).write_text(json.dumps(result))
        ev = dict(ho._verify_terminal_result_certification(jid, state_root=self.root),
                  acceptance_criteria_verified=False, resolution_job_id=jid)
        return dict(schema=ho.SCHEMA_HANDOFF, source_domain="COMERCIAL_ANALYTICS",
                    target_domain=target, owner_domain=target, handoff_id="HO-TEST-" + target,
                    dependency_id="DEP-TEST-" + target, resolution_job_id=jid, payload_fingerprint="4"*64,
                    handoff_mode="READ_ONLY", production_allowed=False, production_touched=False,
                    grants_target_permissions=False, dependency_satisfied=False, source_resumed=False,
                    has_executor=True, assigned_executor=actor, assigned_capability=cap,
                    requested_capability=cap, acceptance_criteria=criteria, evidence_link=ev,
                    lifecycle_state="ESCALATED_HUMAN_REQUIRED", executor_status="ASSIGNED_PENDING_TARGET_DELIVERY",
                    exception_code="HANDOFF_SEMANTIC_CRITERIA_UNMET", requires_human_intervention=True,
                    semantic_validation=dict(satisfied=False, unmet_criteria=criteria,
                                             blockers=["DOMAIN_CRITERION_EVIDENCE_REQUIRED"]),
                    history=[dict(event="SEMANTIC_BLOCKER_OWNER_ASSIGNED",
                                  resolution_job_id=jid, at_utc=ho.utc_now())])

    def key(self, record):
        return ho._jarvis_monitor_key(record, state_root=self.root)

    def test_two_independent_observations_without_closure(self):
        a, b = [self.record(t) for t in ("WORKER_CONTROL_PLANE", "SCHEDULER")]
        keys = [self.key(a), self.key(b)]
        self.assertTrue(all(keys))
        self.assertNotEqual(*keys)
        report = dict(schema=ho.SCHEMA_HANDOFF_RECONCILE, production_touched=False,
                      jarvis_observation_keys=keys)
        state = continuity.load_continuity_state(self.root)
        state.update(cycle_count=1, last_trigger_source="scheduler_jarvis_worker_continuity_watchdog")
        continuity._record_assignment_observations(state, report, now_dt=self.at,
                                                   healthy=True, native_reconcile=True)
        continuity._atomic_write_json(continuity.continuity_state_path(self.root), state)
        for record in (a, b):
            view = ho._jarvis_monitor_view(self.key(record), self.root, self.at)
            self.assertEqual("OBSERVED", view["status"])
            self.assertFalse(view["certified"])
            self.assertFalse(record["dependency_satisfied"])
            self.assertFalse(record["source_resumed"])
            self.assertEqual("ASSIGNED_PENDING_TARGET_DELIVERY", record["executor_status"])

    def test_published_evidence_and_change_of_binding(self):
        record = self.record("WORKER_CONTROL_PLANE")
        updated = dict(record["evidence_link"], published_result_commit="8"*40,
                       certification_source="PUBLISHED_MARKER")
        record["evidence_link"] = updated
        self.assertIsNone(self.key(record))
        jid = record["resolution_job_id"]
        (self.root / "published").mkdir()
        (self.root / "published" / (jid + ".json")).write_text(json.dumps(dict(
            job_id=jid, status="PUBLISHED", certification="CERTIFIED_READ_ONLY", commit="8"*40,
        )))
        key = self.key(record)
        self.assertTrue(key)
        self.assertNotEqual(key, self.key(dict(record, dependency_id="DEP-OTHER")))
        record["evidence_link"] = dict(updated, published_result_commit="0"*40)
        self.assertIsNone(self.key(record))

    def test_no_rights_or_feedback_from_bad_evidence(self):
        record = self.record("SCHEDULER")
        for changes in (dict(grants_target_permissions=True), dict(production_touched=True),
                        dict(has_executor=False), dict(source_domain="OTHER"), dict(history=[]),
                        dict(acceptance_criteria=["production_touched_false"]), dict(successor_spec={}),
                        dict(assigned_executor="OTHER"), dict(dependency_satisfied=True),
                        dict(semantic_validation={"satisfied": True}), dict(source_resumed=True)):
            with self.subTest(changes=changes):
                self.assertIsNone(self.key(dict(record, **changes)))
        path = self.root / "results" / (record["resolution_job_id"] + ".json")
        result = json.loads(path.read_text())
        for change in (dict(scheduling={"bounded_context": "FOREIGN"}),
                       dict(blockers=["blocked"]), dict(tests="FAIL"), dict(production_touched=True)):
            path.write_text(json.dumps(dict(result, **change)))
            self.assertIsNone(self.key(record))
        path.unlink()
        self.assertIsNone(self.key(record))
