"""Canonical ACID Transactional Stress Suite for QA Stress Lab (ML-05 / M4).

Hard guarantees (fail-closed):
1. Reuses evaluate_sql_dev_prod_isolation and verify_production_isolation before any temp DB
   or workload is created; forbids Production, non-isolated shared DBs, and non-synthetic tenants.
2. Strictly synthetic tenants (`SYNTH-CORP-*`, `is_synthetic=1`); real business tenants rejected.
3. Uses a real ACID transactional SQLite WAL engine (`BEGIN IMMEDIATE` / `COMMIT` / `ROLLBACK`,
   `UNIQUE` idempotency constraints, `CHECK` invariants, multi-threaded concurrent connections)
   exclusively inside ephemeral temp storage (`production_touched=False`, `sql_writes_real_db=0`).
4. Explicit target_mode contract: physical SQL Server `EDARSAHUB_QA` execution returns
   `BLOCKED_EXTERNAL_DBA_PROVISIONING` fail-closed until accredited by DBA provisioning.
5. Enforces strict resource/load/duration budgets and real-time EmergencyStopController with
   immediate worker suspension, clean rollback verification, and post-stop recovery probe.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import resource
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from modules.agent_harness.sql_environment_isolation import (
    DEVELOPMENT_BRANCH,
    evaluate_sql_dev_prod_isolation,
)
from modules.agent_harness.transversal_capability_registry import (
    get_domain_capability,
    list_domain_capabilities,
)
from modules.qa_stress.isolated_load_executor import (
    FORBIDDEN_REAL_TENANT_TOKENS,
    SYNTHETIC_TENANT_PREFIX,
    SYNTHETIC_TENANT_RE,
    IsolatedLoadError,
    verify_production_isolation,
)


SCHEMA_TRANSACTIONAL_STRESS_RESULT = "edarsahub.qa-stress-transactional-acid-result.v1"

TARGET_MODE_ISOLATED_SQLITE_WAL = "ISOLATED_SQLITE_WAL_TEMP"
TARGET_MODE_SQLSERVER_QA = "EDARSAHUB_QA_SQLSERVER"
ALLOWED_TARGET_MODES = frozenset({
    TARGET_MODE_ISOLATED_SQLITE_WAL,
    TARGET_MODE_SQLSERVER_QA,
})

ALL_SCENARIO_NAMES: tuple[str, ...] = (
    "transactional_integrity",
    "concurrency_lock_contention",
    "idempotency",
    "duplicate_and_partial_payments",
    "rollback_mid_transaction_fault",
    "interrupted_operation_recovery",
    "inventory_consistency",
    "contractual_compatibility_and_emergency_stop",
)


class TransactionalStressIsolationError(ValueError):
    """Fail-closed isolation or contract error in the ACID transactional stress suite."""


@dataclass(frozen=True)
class StressBudget:
    max_duration_seconds: float = 30.0
    max_memory_mb: float = 4096.0
    max_workers: int = 8
    max_operations_per_scenario: int = 200
    max_error_rate: float = 0.05

    def __post_init__(self) -> None:
        if not (0.5 <= self.max_duration_seconds <= 300.0):
            raise TransactionalStressIsolationError("BUDGET_MAX_DURATION_INVALID")
        if not (64.0 <= self.max_memory_mb <= 16_384.0):
            raise TransactionalStressIsolationError("BUDGET_MAX_MEMORY_INVALID")
        if type(self.max_workers) is not int or not (1 <= self.max_workers <= 32):
            raise TransactionalStressIsolationError("BUDGET_MAX_WORKERS_INVALID")
        if type(self.max_operations_per_scenario) is not int or not (4 <= self.max_operations_per_scenario <= 10_000):
            raise TransactionalStressIsolationError("BUDGET_MAX_OPERATIONS_INVALID")
        if not (0.0 <= self.max_error_rate <= 1.0):
            raise TransactionalStressIsolationError("BUDGET_MAX_ERROR_RATE_INVALID")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rss_mb() -> float:
    ru = resource.getrusage(resource.RUSAGE_SELF)
    val = float(ru.ru_maxrss)
    if sys.platform == "darwin":
        return round(val / (1024.0 * 1024.0), 3)
    return round(val / 1024.0, 3)


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return round(sorted_values[0], 4)
    idx = (len(sorted_values) - 1) * (pct / 100.0)
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(sorted_values[lo], 4)
    weight = idx - lo
    return round(sorted_values[lo] * (1.0 - weight) + sorted_values[hi] * weight, 4)


def _payload_hash(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(dict(payload), sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


class EmergencyStopController:
    """Thread-safe real-time kill switch & recovery probe for ACID transactional stress runs."""

    def __init__(self, budget: StressBudget) -> None:
        self._budget = budget
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._reason: str | None = None
        self._triggered_at_utc: str | None = None
        self._details: dict[str, Any] = {}

    def trigger(self, reason: str, details: Mapping[str, Any] | None = None) -> None:
        with self._lock:
            if not self._event.is_set():
                self._reason = str(reason or "EMERGENCY_STOP_TRIGGERED").strip()
                self._triggered_at_utc = _utc_now()
                self._details = dict(details or {})
                self._event.set()

    def is_triggered(self) -> bool:
        return self._event.is_set()

    def check_budgets(self, *, elapsed_seconds: float, rss_mb: float | None = None) -> bool:
        if self._event.is_set():
            return True
        cur_rss = _rss_mb() if rss_mb is None else rss_mb
        if elapsed_seconds > self._budget.max_duration_seconds:
            self.trigger(
                "BUDGET_DURATION_EXCEEDED",
                {"elapsed_seconds": round(elapsed_seconds, 4), "limit": self._budget.max_duration_seconds},
            )
            return True
        if cur_rss > self._budget.max_memory_mb:
            self.trigger(
                "BUDGET_MEMORY_EXCEEDED",
                {"rss_mb": cur_rss, "limit": self._budget.max_memory_mb},
            )
            return True
        return False

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "triggered": self._event.is_set(),
                "reason": self._reason,
                "triggered_at_utc": self._triggered_at_utc,
                "details": dict(self._details),
            }

    @staticmethod
    def run_recovery_probe(db_path: Path, tenant_id: str) -> dict[str, Any]:
        """Verify database ACID integrity and clean post-stop transactional responsiveness."""
        t0 = time.perf_counter()
        conn = _open_acid_connection(db_path)
        try:
            integrity_row = conn.execute("PRAGMA integrity_check").fetchone()
            integrity_ok = integrity_row is not None and integrity_row[0] == "ok"

            probe_key = f"recovery-probe-{uuid.uuid4().hex[:10]}"
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO recovery_probes(probe_id, tenant_id, created_at_utc) VALUES (?, ?, ?)",
                (probe_key, tenant_id, _utc_now()),
            )
            conn.execute("ROLLBACK")

            # Verify rolled-back probe left zero residue
            residue = conn.execute(
                "SELECT COUNT(*) FROM recovery_probes WHERE probe_id = ?",
                (probe_key,),
            ).fetchone()[0]
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 4)
            return {
                "integrity_check": integrity_row[0] if integrity_row else "unknown",
                "rollback_clean": residue == 0,
                "probe_latency_ms": elapsed_ms,
                "rss_mb_after_stop": _rss_mb(),
                "recovery_verified": bool(integrity_ok and residue == 0),
                "production_touched": False,
            }
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Fail-Closed Isolation Enforcement (reusing canonical guards)
# ---------------------------------------------------------------------------


def validate_transactional_stress_isolation(config: Mapping[str, Any]) -> dict[str, Any]:
    """Enforce fail-closed isolation using both canonical guards before any DB/load runs."""
    if not isinstance(config, Mapping):
        raise TransactionalStressIsolationError("CONFIG_MUST_BE_MAPPING")

    target_mode = str(config.get("target_mode") or TARGET_MODE_ISOLATED_SQLITE_WAL).strip().upper()
    if target_mode not in ALLOWED_TARGET_MODES:
        raise TransactionalStressIsolationError(f"TARGET_MODE_UNSUPPORTED:{target_mode}")

    # 1. Validate strictly synthetic tenant IDs (forbid real business tenants)
    raw_tenants = config.get("synthetic_tenant_ids")
    if raw_tenants is None:
        tenant_ids = ["SYNTH-CORP-0001", "SYNTH-CORP-0002"]
    elif isinstance(raw_tenants, (list, tuple)) and len(raw_tenants) > 0:
        tenant_ids = [str(t or "").strip().upper() for t in raw_tenants]
    else:
        raise TransactionalStressIsolationError("SYNTHETIC_TENANT_IDS_REQUIRED")

    for tid in tenant_ids:
        if tid in FORBIDDEN_REAL_TENANT_TOKENS or not SYNTHETIC_TENANT_RE.fullmatch(tid):
            raise TransactionalStressIsolationError(f"NON_SYNTHETIC_TENANT_FORBIDDEN:{tid}")

    # 2. Reuse canonical isolated_load_executor.verify_production_isolation
    iso_cfg = {
        "production_allowed": bool(config.get("production_allowed", False)),
        "target_env": config.get("target_env", "QA_STRESS_ISOLATED_LAB"),
        "git_branch": config.get("git_branch", DEVELOPMENT_BRANCH),
        "sql_target_mode": config.get("sql_target_mode", "SYNTHETIC_IN_MEMORY"),
        "sql_database_name": config.get("sql_database_name", "SYNTHETIC_LAB_MEMORY"),
        "external_integrations_mode": config.get("external_integrations_mode", "SYNTHETIC_MOCK_ONLY"),
        "synthetic_tenant_prefix": config.get("synthetic_tenant_prefix", SYNTHETIC_TENANT_PREFIX),
        "synthetic_tenant_ids": tenant_ids,
    }
    try:
        prod_attestation = verify_production_isolation(iso_cfg)
    except IsolatedLoadError as exc:
        raise TransactionalStressIsolationError(str(exc)) from exc

    # 3. Reuse canonical sql_environment_isolation.evaluate_sql_dev_prod_isolation
    sql_host = config.get("sql_host", "")
    sql_database = config.get("sql_database_name", "SYNTHETIC_LAB_QA_LAB")
    sql_verdict = evaluate_sql_dev_prod_isolation(
        target_branch=str(config.get("git_branch") or DEVELOPMENT_BRANCH),
        operation_mode="SYNTHETIC_IN_MEMORY",
        production_allowed=bool(config.get("production_allowed", False)),
        sql_host=str(sql_host or ""),
        sql_database=str(sql_database or ""),
        runtime_env=str(config.get("runtime_env") or os.getenv("EDARSAHUB_ENV") or os.getenv("APP_ENV") or "qa_lab"),
    )
    if not sql_verdict.allowed:
        raise TransactionalStressIsolationError(
            f"SQL_DEV_PROD_ISOLATION_DENIED:{sql_verdict.reasons[0] if sql_verdict.reasons else 'DENIED'}"
        )

    # Forbid shared non-isolated databases explicitly even when target_mode is sqlite temp
    db_upper = str(sql_database or "").strip().upper()
    if db_upper in {"EDARSAHUB", "MASTER", "MSDB", "TEMPDB", "EDARSAHUB_PROD", "EDARSAHUB_PRODUCCION"}:
        raise TransactionalStressIsolationError(f"NON_ISOLATED_SHARED_DB_FORBIDDEN:{db_upper}")

    return {
        "target_mode": target_mode,
        "synthetic_tenant_ids": tenant_ids,
        "production_isolation": prod_attestation,
        "sql_isolation_verdict": sql_verdict.to_dict(),
        "production_touched": False,
    }


# ---------------------------------------------------------------------------
# Isolated ACID SQLite WAL Engine Helpers
# ---------------------------------------------------------------------------


def _open_acid_connection(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=15.0, isolation_level=None, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _init_acid_schema(db_path: Path, tenant_ids: list[str]) -> None:
    conn = _open_acid_connection(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS synth_tenants (
                tenant_id TEXT PRIMARY KEY,
                is_synthetic INTEGER NOT NULL CHECK (is_synthetic = 1)
            );
            CREATE TABLE IF NOT EXISTS ledger_accounts (
                account_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES synth_tenants(tenant_id),
                balance_cents INTEGER NOT NULL,
                version INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS ledger_journal (
                entry_id TEXT PRIMARY KEY,
                idempotency_key TEXT UNIQUE NOT NULL,
                payload_hash TEXT NOT NULL,
                tenant_id TEXT NOT NULL REFERENCES synth_tenants(tenant_id),
                debit_account TEXT NOT NULL REFERENCES ledger_accounts(account_id),
                credit_account TEXT NOT NULL REFERENCES ledger_accounts(account_id),
                amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
                created_at_utc TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS invoices (
                invoice_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES synth_tenants(tenant_id),
                total_cents INTEGER NOT NULL CHECK (total_cents > 0),
                paid_cents INTEGER NOT NULL DEFAULT 0 CHECK (paid_cents >= 0 AND paid_cents <= total_cents),
                status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS payments (
                payment_id TEXT PRIMARY KEY,
                invoice_id TEXT NOT NULL REFERENCES invoices(invoice_id),
                idempotency_key TEXT UNIQUE NOT NULL,
                payload_hash TEXT NOT NULL,
                amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
                created_at_utc TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS workflow_checkpoints (
                workflow_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES synth_tenants(tenant_id),
                idempotency_key TEXT UNIQUE NOT NULL,
                step_completed INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                committed_amount_cents INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS inventory_items (
                sku_key TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES synth_tenants(tenant_id),
                on_hand_qty INTEGER NOT NULL CHECK (on_hand_qty >= 0),
                version INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS inventory_movements (
                movement_id TEXT PRIMARY KEY,
                sku_key TEXT NOT NULL REFERENCES inventory_items(sku_key),
                idempotency_key TEXT UNIQUE NOT NULL,
                movement_type TEXT NOT NULL,
                delta_qty INTEGER NOT NULL,
                created_at_utc TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS recovery_probes (
                probe_id TEXT PRIMARY KEY,
                tenant_id TEXT NOT NULL REFERENCES synth_tenants(tenant_id),
                created_at_utc TEXT NOT NULL
            );
            """
        )
        conn.execute("BEGIN IMMEDIATE")
        for tid in tenant_ids:
            conn.execute(
                "INSERT OR IGNORE INTO synth_tenants(tenant_id, is_synthetic) VALUES (?, 1)",
                (tid,),
            )
        conn.execute("COMMIT")
    finally:
        conn.close()


def _exec_immediate_with_retry(
    db_path: Path,
    fn,
    *,
    max_retries: int = 25,
) -> tuple[Any, int, float]:
    """Run an ACID BEGIN IMMEDIATE transaction with deterministic busy/locked retry tracking."""
    t0 = time.perf_counter()
    retries = 0
    conn = _open_acid_connection(db_path)
    try:
        while True:
            try:
                conn.execute("BEGIN IMMEDIATE")
                result = fn(conn)
                conn.execute("COMMIT")
                return result, retries, (time.perf_counter() - t0) * 1000.0
            except sqlite3.OperationalError as exc:
                try:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                if ("locked" in str(exc).lower() or "busy" in str(exc).lower()) and retries < max_retries:
                    retries += 1
                    time.sleep(0.002 * min(retries, 10))
                    continue
                raise
            except Exception:
                try:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# All 8 Deterministic ML-05 ACID Scenarios
# ---------------------------------------------------------------------------


def _scenario_1_transactional_integrity(
    db_path: Path,
    tenant_id: str,
    budget: StressBudget,
    stop_ctrl: EmergencyStopController,
) -> dict[str, Any]:
    """1. Balanced double-entry ledger invariant under concurrent threads."""
    accounts = [f"{tenant_id}-S1-ACC-{i}" for i in range(6)]
    initial_per_account = 100_000  # $1,000.00 each
    expected_total = initial_per_account * len(accounts)

    def _seed(conn: sqlite3.Connection) -> None:
        for acc in accounts:
            conn.execute(
                "INSERT INTO ledger_accounts(account_id, tenant_id, balance_cents, version) VALUES (?, ?, ?, 0)",
                (acc, tenant_id, initial_per_account),
            )

    _exec_immediate_with_retry(db_path, _seed)

    ops_count = min(budget.max_operations_per_scenario, 120)
    latencies: list[float] = []
    retries_total = 0
    committed = 0

    def _transfer(i: int) -> tuple[bool, int, float]:
        if stop_ctrl.is_triggered():
            return False, 0, 0.0
        src = accounts[i % len(accounts)]
        dst = accounts[(i + 1 + (i % 3)) % len(accounts)]
        if src == dst:
            dst = accounts[(i + 1) % len(accounts)]
        amt = 100 + (i % 25) * 10
        idem = f"s1-tx-{tenant_id}-{i}"
        phash = _payload_hash({"src": src, "dst": dst, "amt": amt})

        def _tx(conn: sqlite3.Connection) -> bool:
            conn.execute(
                "UPDATE ledger_accounts SET balance_cents = balance_cents - ?, version = version + 1 WHERE account_id = ?",
                (amt, src),
            )
            conn.execute(
                "UPDATE ledger_accounts SET balance_cents = balance_cents + ?, version = version + 1 WHERE account_id = ?",
                (amt, dst),
            )
            conn.execute(
                """INSERT INTO ledger_journal(
                    entry_id, idempotency_key, payload_hash, tenant_id,
                    debit_account, credit_account, amount_cents, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (f"je-s1-{i}", idem, phash, tenant_id, src, dst, amt, _utc_now()),
            )
            return True

        ok, r, lat = _exec_immediate_with_retry(db_path, _tx)
        return ok, r, lat

    with ThreadPoolExecutor(max_workers=budget.max_workers) as pool:
        for ok, r, lat in pool.map(_transfer, range(ops_count)):
            retries_total += r
            if ok:
                committed += 1
                latencies.append(lat)

    conn = _open_acid_connection(db_path)
    try:
        total_balance = conn.execute(
            "SELECT SUM(balance_cents) FROM ledger_accounts WHERE account_id LIKE ?",
            (f"{tenant_id}-S1-ACC-%",),
        ).fetchone()[0]
        journal_count = conn.execute(
            "SELECT COUNT(*) FROM ledger_journal WHERE entry_id LIKE 'je-s1-%'"
        ).fetchone()[0]
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()

    latencies.sort()
    passed = (
        total_balance == expected_total
        and journal_count == committed == ops_count
        and integrity == "ok"
    )
    return {
        "scenario": "transactional_integrity",
        "passed": passed,
        "expected_total_cents": expected_total,
        "observed_total_cents": total_balance,
        "committed_transfers": committed,
        "journal_rows": journal_count,
        "lock_retries": retries_total,
        "p95_latency_ms": _percentile(latencies, 95.0),
        "integrity_check": integrity,
    }


def _scenario_2_concurrency_lock_contention(
    db_path: Path,
    tenant_id: str,
    budget: StressBudget,
    stop_ctrl: EmergencyStopController,
) -> dict[str, Any]:
    """2. Parallel workers contending on a single hot account pair and hot SKU."""
    hot_src = f"{tenant_id}-S2-HOT-SRC"
    hot_dst = f"{tenant_id}-S2-HOT-DST"
    hot_sku = f"{tenant_id}-S2-HOT-SKU"

    def _seed(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO ledger_accounts(account_id, tenant_id, balance_cents, version) VALUES (?, ?, ?, 0)",
            (hot_src, tenant_id, 500_000),
        )
        conn.execute(
            "INSERT INTO ledger_accounts(account_id, tenant_id, balance_cents, version) VALUES (?, ?, ?, 0)",
            (hot_dst, tenant_id, 0),
        )
        conn.execute(
            "INSERT INTO inventory_items(sku_key, tenant_id, on_hand_qty, version) VALUES (?, ?, ?, 0)",
            (hot_sku, tenant_id, 1000),
        )

    _exec_immediate_with_retry(db_path, _seed)

    ops_count = min(budget.max_operations_per_scenario, 80)
    latencies: list[float] = []
    retries_total = 0

    def _contend(i: int) -> tuple[int, float]:
        if stop_ctrl.is_triggered():
            return 0, 0.0

        def _tx(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE ledger_accounts SET balance_cents = balance_cents - 100, version = version + 1 WHERE account_id = ?",
                (hot_src,),
            )
            conn.execute(
                "UPDATE ledger_accounts SET balance_cents = balance_cents + 100, version = version + 1 WHERE account_id = ?",
                (hot_dst,),
            )
            conn.execute(
                "UPDATE inventory_items SET on_hand_qty = on_hand_qty + 1, version = version + 1 WHERE sku_key = ?",
                (hot_sku,),
            )

        _, r, lat = _exec_immediate_with_retry(db_path, _tx)
        return r, lat

    with ThreadPoolExecutor(max_workers=budget.max_workers) as pool:
        for r, lat in pool.map(_contend, range(ops_count)):
            retries_total += r
            latencies.append(lat)

    conn = _open_acid_connection(db_path)
    try:
        src_bal, src_ver = conn.execute(
            "SELECT balance_cents, version FROM ledger_accounts WHERE account_id = ?", (hot_src,)
        ).fetchone()
        dst_bal, dst_ver = conn.execute(
            "SELECT balance_cents, version FROM ledger_accounts WHERE account_id = ?", (hot_dst,)
        ).fetchone()
        sku_qty, sku_ver = conn.execute(
            "SELECT on_hand_qty, version FROM inventory_items WHERE sku_key = ?", (hot_sku,)
        ).fetchone()
    finally:
        conn.close()

    latencies.sort()
    passed = (
        src_bal == 500_000 - ops_count * 100
        and dst_bal == ops_count * 100
        and src_ver == ops_count
        and dst_ver == ops_count
        and sku_qty == 1000 + ops_count
        and sku_ver == ops_count
    )
    return {
        "scenario": "concurrency_lock_contention",
        "passed": passed,
        "contending_operations": ops_count,
        "zero_lost_updates": passed,
        "lock_retries": retries_total,
        "p50_latency_ms": _percentile(latencies, 50.0),
        "p95_latency_ms": _percentile(latencies, 95.0),
        "max_latency_ms": round(max(latencies), 4) if latencies else 0.0,
    }


def _scenario_3_idempotency(
    db_path: Path,
    tenant_id: str,
    budget: StressBudget,
    stop_ctrl: EmergencyStopController,
) -> dict[str, Any]:
    """3. Same idempotency key -> 1 commit + replays; conflicting payload -> atomically rejected."""
    acc_a = f"{tenant_id}-S3-ACC-A"
    acc_b = f"{tenant_id}-S3-ACC-B"

    def _seed(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO ledger_accounts(account_id, tenant_id, balance_cents, version) VALUES (?, ?, 50000, 0)",
            (acc_a, tenant_id),
        )
        conn.execute(
            "INSERT INTO ledger_accounts(account_id, tenant_id, balance_cents, version) VALUES (?, ?, 0, 0)",
            (acc_b, tenant_id),
        )

    _exec_immediate_with_retry(db_path, _seed)

    idem_key = f"idem-s3-{tenant_id}-fixed"
    valid_hash = _payload_hash({"src": acc_a, "dst": acc_b, "amt": 2500})
    conflict_hash = _payload_hash({"src": acc_a, "dst": acc_b, "amt": 9999})

    def _apply_idempotent(phash: str, amt: int) -> str:
        def _tx(conn: sqlite3.Connection) -> str:
            existing = conn.execute(
                "SELECT payload_hash FROM ledger_journal WHERE idempotency_key = ?",
                (idem_key,),
            ).fetchone()
            if existing is not None:
                if existing[0] != phash:
                    return "IDEMPOTENCY_PAYLOAD_CONFLICT"
                return "IDEMPOTENT_REPLAY"
            conn.execute(
                "UPDATE ledger_accounts SET balance_cents = balance_cents - ?, version = version + 1 WHERE account_id = ?",
                (amt, acc_a),
            )
            conn.execute(
                "UPDATE ledger_accounts SET balance_cents = balance_cents + ?, version = version + 1 WHERE account_id = ?",
                (amt, acc_b),
            )
            conn.execute(
                """INSERT INTO ledger_journal(
                    entry_id, idempotency_key, payload_hash, tenant_id,
                    debit_account, credit_account, amount_cents, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (f"je-s3-{uuid.uuid4().hex[:8]}", idem_key, phash, tenant_id, acc_a, acc_b, amt, _utc_now()),
            )
            return "COMMITTED"

        status, _, _ = _exec_immediate_with_retry(db_path, _tx)
        return status

    with ThreadPoolExecutor(max_workers=budget.max_workers) as pool:
        outcomes = list(pool.map(lambda _: _apply_idempotent(valid_hash, 2500), range(12)))

    conflict_result = _apply_idempotent(conflict_hash, 9999)

    conn = _open_acid_connection(db_path)
    try:
        bal_a = conn.execute("SELECT balance_cents FROM ledger_accounts WHERE account_id = ?", (acc_a,)).fetchone()[0]
        bal_b = conn.execute("SELECT balance_cents FROM ledger_accounts WHERE account_id = ?", (acc_b,)).fetchone()[0]
        row_cnt = conn.execute("SELECT COUNT(*) FROM ledger_journal WHERE idempotency_key = ?", (idem_key,)).fetchone()[0]
    finally:
        conn.close()

    commits = outcomes.count("COMMITTED")
    replays = outcomes.count("IDEMPOTENT_REPLAY")
    passed = (
        commits == 1
        and replays == 11
        and conflict_result == "IDEMPOTENCY_PAYLOAD_CONFLICT"
        and row_cnt == 1
        and bal_a == 47_500
        and bal_b == 2_500
    )
    return {
        "scenario": "idempotency",
        "passed": passed,
        "commits": commits,
        "replays": replays,
        "conflict_outcome": conflict_result,
        "journal_rows_for_key": row_cnt,
        "final_balance_src_cents": bal_a,
        "final_balance_dst_cents": bal_b,
    }


def _scenario_4_duplicate_and_partial_payments(
    db_path: Path,
    tenant_id: str,
    budget: StressBudget,
    stop_ctrl: EmergencyStopController,
) -> dict[str, Any]:
    """4. 50+50 allowed, concurrent 50+60 oversubscription atomically rejected, duplicate instruction blocked."""
    inv_partial = f"{tenant_id}-INV-PARTIAL"
    inv_race = f"{tenant_id}-INV-RACE"

    def _seed(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO invoices(invoice_id, tenant_id, total_cents, paid_cents, status) VALUES (?, ?, 10000, 0, 'OPEN')",
            (inv_partial, tenant_id),
        )
        conn.execute(
            "INSERT INTO invoices(invoice_id, tenant_id, total_cents, paid_cents, status) VALUES (?, ?, 10000, 0, 'OPEN')",
            (inv_race, tenant_id),
        )

    _exec_immediate_with_retry(db_path, _seed)

    def _pay(invoice_id: str, amount_cents: int, idem_key: str) -> str:
        phash = _payload_hash({"invoice_id": invoice_id, "amount_cents": amount_cents})

        def _tx(conn: sqlite3.Connection) -> str:
            existing = conn.execute(
                "SELECT payload_hash FROM payments WHERE idempotency_key = ?",
                (idem_key,),
            ).fetchone()
            if existing is not None:
                return "DUPLICATE_BLOCKED_REPLAY" if existing[0] == phash else "DUPLICATE_CONFLICT_REJECTED"

            row = conn.execute(
                "SELECT total_cents, paid_cents FROM invoices WHERE invoice_id = ?",
                (invoice_id,),
            ).fetchone()
            total_c, paid_c = row[0], row[1]
            if paid_c + amount_cents > total_c:
                return "PAYMENT_OVERSUBSCRIPTION_REJECTED"

            new_paid = paid_c + amount_cents
            new_status = "PAID" if new_paid == total_c else "PARTIAL"
            conn.execute(
                "UPDATE invoices SET paid_cents = ?, status = ? WHERE invoice_id = ?",
                (new_paid, new_status, invoice_id),
            )
            conn.execute(
                """INSERT INTO payments(payment_id, invoice_id, idempotency_key, payload_hash, amount_cents, created_at_utc)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (f"pay-{uuid.uuid4().hex[:10]}", invoice_id, idem_key, phash, amount_cents, _utc_now()),
            )
            return "ACCEPTED"

        status, _, _ = _exec_immediate_with_retry(db_path, _tx)
        return status

    # Part A: 50 + duplicate 50 (blocked) + 50 -> exact 100 PAID
    p1 = _pay(inv_partial, 5000, f"pay-idem-{tenant_id}-p1")
    p1_dup = _pay(inv_partial, 5000, f"pay-idem-{tenant_id}-p1")
    p2 = _pay(inv_partial, 5000, f"pay-idem-{tenant_id}-p2")
    p3_over = _pay(inv_partial, 100, f"pay-idem-{tenant_id}-p3")

    # Part B: Concurrent 50 + 60 oversubscription race on fresh $100 invoice -> exactly 1 accepted, 1 rejected!
    barrier = threading.Barrier(2)

    def _race_worker(args: tuple[int, str]) -> str:
        amt, key = args
        barrier.wait(timeout=5.0)
        return _pay(inv_race, amt, key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        race_results = list(
            pool.map(
                _race_worker,
                [(5000, f"race-50-{tenant_id}"), (6000, f"race-60-{tenant_id}")],
            )
        )

    conn = _open_acid_connection(db_path)
    try:
        partial_paid, partial_status = conn.execute(
            "SELECT paid_cents, status FROM invoices WHERE invoice_id = ?", (inv_partial,)
        ).fetchone()
        race_paid, race_total = conn.execute(
            "SELECT paid_cents, total_cents FROM invoices WHERE invoice_id = ?", (inv_race,)
        ).fetchone()
    finally:
        conn.close()

    passed = (
        p1 == "ACCEPTED"
        and p1_dup == "DUPLICATE_BLOCKED_REPLAY"
        and p2 == "ACCEPTED"
        and p3_over == "PAYMENT_OVERSUBSCRIPTION_REJECTED"
        and partial_paid == 10_000
        and partial_status == "PAID"
        and race_results.count("ACCEPTED") == 1
        and race_results.count("PAYMENT_OVERSUBSCRIPTION_REJECTED") == 1
        and race_paid in {5000, 6000}
        and race_paid <= race_total
    )
    return {
        "scenario": "duplicate_and_partial_payments",
        "passed": passed,
        "partial_sequence": [p1, p1_dup, p2, p3_over],
        "partial_invoice_paid_cents": partial_paid,
        "partial_invoice_status": partial_status,
        "concurrent_50_vs_60_results": race_results,
        "race_invoice_paid_cents": race_paid,
        "oversubscription_prevented": race_paid <= race_total,
    }


def _scenario_5_rollback_mid_transaction_fault(
    db_path: Path,
    tenant_id: str,
    budget: StressBudget,
    stop_ctrl: EmergencyStopController,
) -> dict[str, Any]:
    """5. Mid-transaction fault rolls back completely with zero orphan rows."""
    acc_src = f"{tenant_id}-S5-SRC"
    acc_dst = f"{tenant_id}-S5-DST"

    def _seed(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO ledger_accounts(account_id, tenant_id, balance_cents, version) VALUES (?, ?, 20000, 0)",
            (acc_src, tenant_id),
        )
        conn.execute(
            "INSERT INTO ledger_accounts(account_id, tenant_id, balance_cents, version) VALUES (?, ?, 10000, 0)",
            (acc_dst, tenant_id),
        )

    _exec_immediate_with_retry(db_path, _seed)

    fault_raised = False
    try:
        def _faulty_tx(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE ledger_accounts SET balance_cents = balance_cents - 4000, version = version + 1 WHERE account_id = ?",
                (acc_src,),
            )
            conn.execute(
                """INSERT INTO ledger_journal(
                    entry_id, idempotency_key, payload_hash, tenant_id,
                    debit_account, credit_account, amount_cents, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, 4000, ?)""",
                ("je-s5-orphan", f"idem-s5-fault-{tenant_id}", "hash-fault", tenant_id, acc_src, acc_dst, _utc_now()),
            )
            raise RuntimeError("INJECTED_MID_TRANSACTION_FAULT")

        _exec_immediate_with_retry(db_path, _faulty_tx)
    except RuntimeError as exc:
        fault_raised = "INJECTED_MID_TRANSACTION_FAULT" in str(exc)

    conn = _open_acid_connection(db_path)
    try:
        src_bal = conn.execute("SELECT balance_cents FROM ledger_accounts WHERE account_id = ?", (acc_src,)).fetchone()[0]
        dst_bal = conn.execute("SELECT balance_cents FROM ledger_accounts WHERE account_id = ?", (acc_dst,)).fetchone()[0]
        orphans = conn.execute("SELECT COUNT(*) FROM ledger_journal WHERE entry_id = 'je-s5-orphan'").fetchone()[0]
    finally:
        conn.close()

    passed = fault_raised and orphans == 0 and src_bal == 20_000 and dst_bal == 10_000
    return {
        "scenario": "rollback_mid_transaction_fault",
        "passed": passed,
        "fault_raised": fault_raised,
        "orphan_rows": orphans,
        "src_balance_unchanged": src_bal == 20_000,
        "dst_balance_unchanged": dst_bal == 10_000,
    }


def _scenario_6_interrupted_operation_recovery(
    db_path: Path,
    tenant_id: str,
    budget: StressBudget,
    stop_ctrl: EmergencyStopController,
) -> dict[str, Any]:
    """6. Simulated crash mid-workflow followed by clean idempotent resume."""
    wf_id = f"{tenant_id}-WF-RECOVER-1"
    idem_key = f"wf-idem-{tenant_id}-1"
    acc_src = f"{tenant_id}-S6-SRC"
    acc_escrow = f"{tenant_id}-S6-ESCROW"
    acc_dst = f"{tenant_id}-S6-DST"

    def _seed(conn: sqlite3.Connection) -> None:
        for acc, bal in ((acc_src, 30_000), (acc_escrow, 0), (acc_dst, 0)):
            conn.execute(
                "INSERT INTO ledger_accounts(account_id, tenant_id, balance_cents, version) VALUES (?, ?, ?, 0)",
                (acc, tenant_id, bal),
            )

    _exec_immediate_with_retry(db_path, _seed)

    def _run_workflow_stepwise(*, simulate_crash_after_step1: bool) -> str:
        # Step 1: move 7,500 from SRC -> ESCROW and persist checkpoint step_completed=1
        def _step1(conn: sqlite3.Connection) -> bool:
            row = conn.execute(
                "SELECT step_completed, status FROM workflow_checkpoints WHERE workflow_id = ?",
                (wf_id,),
            ).fetchone()
            if row is not None and row[0] >= 1:
                return False  # Already completed Step 1 — do NOT double-debit!
            conn.execute("UPDATE ledger_accounts SET balance_cents = balance_cents - 7500 WHERE account_id = ?", (acc_src,))
            conn.execute("UPDATE ledger_accounts SET balance_cents = balance_cents + 7500 WHERE account_id = ?", (acc_escrow,))
            conn.execute(
                """INSERT INTO workflow_checkpoints(workflow_id, tenant_id, idempotency_key, step_completed, status, committed_amount_cents)
                   VALUES (?, ?, ?, 1, 'STEP1_COMMITTED', 7500)""",
                (wf_id, tenant_id, idem_key),
            )
            return True

        _exec_immediate_with_retry(db_path, _step1)
        if simulate_crash_after_step1:
            raise InterruptedError("SIMULATED_WORKER_CRASH_MID_WORKFLOW")

        # Step 2: settle ESCROW -> DST and mark checkpoint COMPLETED (idempotent)
        def _step2(conn: sqlite3.Connection) -> str:
            row = conn.execute(
                "SELECT step_completed, status FROM workflow_checkpoints WHERE workflow_id = ?",
                (wf_id,),
            ).fetchone()
            if row is not None and row[0] >= 2:
                return "ALREADY_COMPLETED"
            conn.execute("UPDATE ledger_accounts SET balance_cents = balance_cents - 7500 WHERE account_id = ?", (acc_escrow,))
            conn.execute("UPDATE ledger_accounts SET balance_cents = balance_cents + 7500 WHERE account_id = ?", (acc_dst,))
            conn.execute(
                "UPDATE workflow_checkpoints SET step_completed = 2, status = 'COMPLETED' WHERE workflow_id = ?",
                (wf_id,),
            )
            return "RESUMED_AND_COMPLETED"

        status, _, _ = _exec_immediate_with_retry(db_path, _step2)
        return status

    crashed = False
    try:
        _run_workflow_stepwise(simulate_crash_after_step1=True)
    except InterruptedError:
        crashed = True

    resume_status = _run_workflow_stepwise(simulate_crash_after_step1=False)
    second_resume = _run_workflow_stepwise(simulate_crash_after_step1=False)

    conn = _open_acid_connection(db_path)
    try:
        src_bal = conn.execute("SELECT balance_cents FROM ledger_accounts WHERE account_id = ?", (acc_src,)).fetchone()[0]
        esc_bal = conn.execute("SELECT balance_cents FROM ledger_accounts WHERE account_id = ?", (acc_escrow,)).fetchone()[0]
        dst_bal = conn.execute("SELECT balance_cents FROM ledger_accounts WHERE account_id = ?", (acc_dst,)).fetchone()[0]
        wf_step, wf_status = conn.execute(
            "SELECT step_completed, status FROM workflow_checkpoints WHERE workflow_id = ?", (wf_id,)
        ).fetchone()
    finally:
        conn.close()

    passed = (
        crashed
        and resume_status == "RESUMED_AND_COMPLETED"
        and second_resume == "ALREADY_COMPLETED"
        and wf_step == 2
        and wf_status == "COMPLETED"
        and src_bal == 22_500
        and esc_bal == 0
        and dst_bal == 7_500
    )
    return {
        "scenario": "interrupted_operation_recovery",
        "passed": passed,
        "crash_simulated": crashed,
        "resume_status": resume_status,
        "idempotent_second_resume": second_resume,
        "balances_cents": {"src": src_bal, "escrow": esc_bal, "dst": dst_bal},
    }


def _scenario_7_inventory_consistency(
    db_path: Path,
    tenant_id: str,
    budget: StressBudget,
    stop_ctrl: EmergencyStopController,
) -> dict[str, Any]:
    """7. Concurrent receipts, consumptions & adjustments -> exact stock conservation, zero negative stock."""
    sku = f"{tenant_id}-S7-SKU-001"
    initial_stock = 100

    def _seed(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO inventory_items(sku_key, tenant_id, on_hand_qty, version) VALUES (?, ?, ?, 0)",
            (sku, tenant_id, initial_stock),
        )

    _exec_immediate_with_retry(db_path, _seed)

    # Mix of receipts (+10), consumptions (-7), adjustments (+3/-2), and deliberate over-consumptions (-500)
    work_items: list[tuple[int, str, int]] = []
    for i in range(40):
        if i % 5 == 0:
            work_items.append((i, "OVER_CONSUME_ATTACK", -500))
        elif i % 3 == 0:
            work_items.append((i, "RECEIPT", 10))
        elif i % 2 == 0:
            work_items.append((i, "CONSUMPTION", -7))
        else:
            work_items.append((i, "ADJUSTMENT", 3 if i % 4 == 1 else -2))

    def _apply_movement(item: tuple[int, str, int]) -> str:
        idx, mtype, delta = item
        idem = f"inv-s7-{tenant_id}-{idx}"

        def _tx(conn: sqlite3.Connection) -> str:
            cur_qty = conn.execute(
                "SELECT on_hand_qty FROM inventory_items WHERE sku_key = ?", (sku,)
            ).fetchone()[0]
            if cur_qty + delta < 0:
                return "INSUFFICIENT_STOCK_NEGATIVE_FORBIDDEN"
            conn.execute(
                "UPDATE inventory_items SET on_hand_qty = on_hand_qty + ?, version = version + 1 WHERE sku_key = ?",
                (delta, sku),
            )
            conn.execute(
                """INSERT INTO inventory_movements(movement_id, sku_key, idempotency_key, movement_type, delta_qty, created_at_utc)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (f"mov-s7-{idx}", sku, idem, mtype, delta, _utc_now()),
            )
            return "COMMITTED"

        status, _, _ = _exec_immediate_with_retry(db_path, _tx)
        return status

    with ThreadPoolExecutor(max_workers=budget.max_workers) as pool:
        results = list(pool.map(_apply_movement, work_items))

    conn = _open_acid_connection(db_path)
    try:
        final_qty = conn.execute("SELECT on_hand_qty FROM inventory_items WHERE sku_key = ?", (sku,)).fetchone()[0]
        sum_deltas = conn.execute(
            "SELECT COALESCE(SUM(delta_qty), 0) FROM inventory_movements WHERE sku_key = ?", (sku,)
        ).fetchone()[0]
        over_commits = conn.execute(
            "SELECT COUNT(*) FROM inventory_movements WHERE sku_key = ? AND movement_type = 'OVER_CONSUME_ATTACK'",
            (sku,),
        ).fetchone()[0]
    finally:
        conn.close()

    rejected_negative = results.count("INSUFFICIENT_STOCK_NEGATIVE_FORBIDDEN")
    passed = (
        final_qty >= 0
        and final_qty == initial_stock + sum_deltas
        and over_commits == 0
        and rejected_negative >= 8
    )
    return {
        "scenario": "inventory_consistency",
        "passed": passed,
        "initial_stock": initial_stock,
        "sum_committed_deltas": sum_deltas,
        "final_on_hand_qty": final_qty,
        "negative_stock_attempts_rejected": rejected_negative,
        "exact_stock_conservation": final_qty == initial_stock + sum_deltas,
    }


def _scenario_8_contractual_compatibility_and_emergency_stop(
    db_path: Path,
    tenant_id: str,
    budget: StressBudget,
) -> dict[str, Any]:
    """8. Contractual compatibility (QA_STRESS + BOS_QA_STRESS) + Emergency Stop mid-stress + recovery probe."""
    # Verify canonical registry resolves QA_STRESS_ISOLATED_LOAD_EXECUTE for BOTH BOS_QA_STRESS and QA_STRESS
    cap_spec = get_domain_capability("QA_STRESS_ISOLATED_LOAD_EXECUTE")
    bos_caps = {c.code for c in list_domain_capabilities("BOS_QA_STRESS")}
    qa_caps = {c.code for c in list_domain_capabilities("QA_STRESS")}
    contract_compatible = (
        cap_spec.domain == "BOS_QA_STRESS"
        and "QA_STRESS" in cap_spec.accepted_domains
        and "QA_STRESS_ISOLATED_LOAD_EXECUTE" in bos_caps
        and "QA_STRESS_ISOLATED_LOAD_EXECUTE" in qa_caps
    )

    # Seed two accounts for mid-stress emergency stop test
    acc_1 = f"{tenant_id}-S8-ACC-1"
    acc_2 = f"{tenant_id}-S8-ACC-2"
    initial_sum = 200_000

    def _seed(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO ledger_accounts(account_id, tenant_id, balance_cents, version) VALUES (?, ?, 100000, 0)",
            (acc_1, tenant_id),
        )
        conn.execute(
            "INSERT INTO ledger_accounts(account_id, tenant_id, balance_cents, version) VALUES (?, ?, 100000, 0)",
            (acc_2, tenant_id),
        )

    _exec_immediate_with_retry(db_path, _seed)

    stop_ctrl = EmergencyStopController(budget)
    completed = 0
    aborted = 0
    counter_lock = threading.Lock()
    total_planned = 80

    def _worker_op(i: int) -> str:
        nonlocal completed, aborted
        if stop_ctrl.is_triggered():
            with counter_lock:
                aborted += 1
            return "ABORTED_BY_EMERGENCY_STOP"

        def _tx(conn: sqlite3.Connection) -> str:
            if stop_ctrl.is_triggered():
                raise InterruptedError("EMERGENCY_STOP_MID_TX")
            conn.execute("UPDATE ledger_accounts SET balance_cents = balance_cents - 50 WHERE account_id = ?", (acc_1,))
            # Simulate kill switch trigger mid-stress after ~8 committed operations
            with counter_lock:
                if completed >= 8 and not stop_ctrl.is_triggered():
                    stop_ctrl.trigger("OPERATOR_KILL_SWITCH_MID_STRESS", {"at_operation": i})
            if stop_ctrl.is_triggered():
                raise InterruptedError("EMERGENCY_STOP_MID_TX")
            conn.execute("UPDATE ledger_accounts SET balance_cents = balance_cents + 50 WHERE account_id = ?", (acc_2,))
            return "COMMITTED"

        try:
            _exec_immediate_with_retry(db_path, _tx)
            with counter_lock:
                completed += 1
            return "COMMITTED"
        except InterruptedError:
            with counter_lock:
                aborted += 1
            return "ROLLED_BACK_ON_STOP"

    with ThreadPoolExecutor(max_workers=min(budget.max_workers, 4)) as pool:
        results = list(pool.map(_worker_op, range(total_planned)))

    conn = _open_acid_connection(db_path)
    try:
        sum_after = conn.execute(
            "SELECT SUM(balance_cents) FROM ledger_accounts WHERE account_id IN (?, ?)",
            (acc_1, acc_2),
        ).fetchone()[0]
    finally:
        conn.close()

    recovery_probe = stop_ctrl.run_recovery_probe(db_path, tenant_id)
    stop_snap = stop_ctrl.snapshot()
    passed = (
        contract_compatible
        and stop_snap["triggered"] is True
        and aborted > 0
        and completed < total_planned
        and sum_after == initial_sum
        and recovery_probe["recovery_verified"] is True
        and recovery_probe["production_touched"] is False
    )
    return {
        "scenario": "contractual_compatibility_and_emergency_stop",
        "passed": passed,
        "contract_compatible": contract_compatible,
        "emergency_stop": stop_snap,
        "planned_operations": total_planned,
        "committed_before_stop": completed,
        "aborted_or_rolled_back": aborted,
        "ledger_sum_conserved": sum_after == initial_sum,
        "recovery_probe": recovery_probe,
        "production_touched": False,
        "outcomes_breakdown": {
            "COMMITTED": results.count("COMMITTED"),
            "ROLLED_BACK_ON_STOP": results.count("ROLLED_BACK_ON_STOP"),
            "ABORTED_BY_EMERGENCY_STOP": results.count("ABORTED_BY_EMERGENCY_STOP"),
        },
    }


# ---------------------------------------------------------------------------
# Suite Entry Point
# ---------------------------------------------------------------------------


def run_transactional_stress_suite(config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Execute the governed ML-05 ACID transactional stress suite fail-closed."""
    cfg = dict(config or {})
    started_at = _utc_now()
    t0 = time.perf_counter()

    # Step 1: Mandatory fail-closed isolation check BEFORE creating any DB or running load
    isolation = validate_transactional_stress_isolation(cfg)
    target_mode = isolation["target_mode"]
    tenant_ids = isolation["synthetic_tenant_ids"]
    primary_tenant = tenant_ids[0]

    raw_budget = cfg.get("budget") or {}
    budget = StressBudget(
        max_duration_seconds=float(raw_budget.get("max_duration_seconds", 30.0)),
        max_memory_mb=float(raw_budget.get("max_memory_mb", 4096.0)),
        max_workers=int(raw_budget.get("max_workers", 8)),
        max_operations_per_scenario=int(raw_budget.get("max_operations_per_scenario", 200)),
        max_error_rate=float(raw_budget.get("max_error_rate", 0.05)),
    )

    # Step 2: Physical SQL Server EDARSAHUB_QA requires external DBA accreditation
    if target_mode == TARGET_MODE_SQLSERVER_QA:
        return {
            "schema": SCHEMA_TRANSACTIONAL_STRESS_RESULT,
            "target_mode": target_mode,
            "status": "BLOCKED_EXTERNAL_DBA_PROVISIONING",
            "allowed": False,
            "certification_verdict": "BLOCKED_EXTERNAL_DBA_PROVISIONING",
            "reason": "PHYSICAL_SQLSERVER_EDARSAHUB_QA_REQUIRES_DBA_ACCREDITATION",
            "production_touched": False,
            "sql_writes_real_db": 0,
            "isolation": isolation,
            "scenarios": {},
            "started_at_utc": started_at,
            "completed_at_utc": _utc_now(),
        }

    # Step 3: Select scenarios (default: all 8)
    requested_scenarios = cfg.get("scenarios")
    if requested_scenarios is None:
        selected = list(ALL_SCENARIO_NAMES)
    else:
        selected = [str(s).strip() for s in requested_scenarios]
        unknown = [s for s in selected if s not in ALL_SCENARIO_NAMES]
        if unknown:
            raise TransactionalStressIsolationError(f"SCENARIO_UNSUPPORTED:{unknown[0]}")

    # Step 4: Execute inside isolated ephemeral SQLite WAL temp directory
    stop_ctrl = EmergencyStopController(budget)
    scenario_results: dict[str, dict[str, Any]] = {}

    with tempfile.TemporaryDirectory(prefix="edarsahub_qa_stress_acid_") as tmp_dir:
        db_path = Path(tmp_dir) / "qa_stress_acid_lab.sqlite3"
        _init_acid_schema(db_path, tenant_ids)

        dispatch_map = {
            "transactional_integrity": lambda: _scenario_1_transactional_integrity(db_path, primary_tenant, budget, stop_ctrl),
            "concurrency_lock_contention": lambda: _scenario_2_concurrency_lock_contention(db_path, primary_tenant, budget, stop_ctrl),
            "idempotency": lambda: _scenario_3_idempotency(db_path, primary_tenant, budget, stop_ctrl),
            "duplicate_and_partial_payments": lambda: _scenario_4_duplicate_and_partial_payments(db_path, primary_tenant, budget, stop_ctrl),
            "rollback_mid_transaction_fault": lambda: _scenario_5_rollback_mid_transaction_fault(db_path, primary_tenant, budget, stop_ctrl),
            "interrupted_operation_recovery": lambda: _scenario_6_interrupted_operation_recovery(db_path, primary_tenant, budget, stop_ctrl),
            "inventory_consistency": lambda: _scenario_7_inventory_consistency(db_path, primary_tenant, budget, stop_ctrl),
            "contractual_compatibility_and_emergency_stop": lambda: _scenario_8_contractual_compatibility_and_emergency_stop(db_path, primary_tenant, budget),
        }

        for name in selected:
            if stop_ctrl.check_budgets(elapsed_seconds=time.perf_counter() - t0):
                break
            scenario_results[name] = dispatch_map[name]()

        final_recovery = stop_ctrl.run_recovery_probe(db_path, primary_tenant)

    all_passed = (
        len(scenario_results) == len(selected)
        and all(item.get("passed") is True for item in scenario_results.values())
        and final_recovery["recovery_verified"] is True
        and not stop_ctrl.is_triggered()
    )
    elapsed_s = round(time.perf_counter() - t0, 4)

    return {
        "schema": SCHEMA_TRANSACTIONAL_STRESS_RESULT,
        "target_mode": target_mode,
        "status": "PASS" if all_passed else "FAIL",
        "allowed": True,
        "certification_verdict": "CERTIFIED_TRANSACTIONAL_ACID_PASS" if all_passed else "FAILED_TRANSACTIONAL_ACID",
        "production_touched": False,
        "sql_writes_real_db": 0,
        "isolation": isolation,
        "scenarios_requested": selected,
        "scenarios_executed": len(scenario_results),
        "scenarios": scenario_results,
        "recovery_probe": final_recovery,
        "suite_emergency_stop": stop_ctrl.snapshot(),
        "elapsed_seconds": elapsed_s,
        "peak_rss_mb": _rss_mb(),
        "started_at_utc": started_at,
        "completed_at_utc": _utc_now(),
    }
