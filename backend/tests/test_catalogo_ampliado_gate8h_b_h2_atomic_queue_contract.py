"""Offline H2B1 contract. No SQL connections, queue writes or message sends."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
FILE = ROOT / "backend/modules/catalogo_ampliado/h2_atomic_queue_contract.py"
H1 = ROOT / "backend/modules/catalogo_ampliado/canary_delivery.py"


@pytest.fixture()
def mod():
    spec = importlib.util.spec_from_file_location("catalogo_gate8hb_h2b1_atomic", FILE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(spec.name, None)


def _kwargs(**changes):
    data = {
        "alert_id": 45, "empresa_id": 7, "recipient_user_id": 9,
        "channel": "email", "sandbox_key": "only-offline",
        "recipients_json": '[{"user_id":"9","email":"test@example.invalid"}]',
        "payload_json": '{"titulo":"Prueba"}',
    }
    data.update(changes)
    return data


def test_deterministic_tenant_recipient_scoped_plan_and_no_dispatch(mod):
    a = mod.build_atomic_queue_plan(**_kwargs())
    b = mod.build_atomic_queue_plan(**_kwargs())
    assert a == b
    assert a.would_send is False and a.would_drain is False
    assert len(a.queue_id) == 36
    assert a.queue_id != mod.build_atomic_queue_plan(**_kwargs(empresa_id=8)).queue_id
    assert a.queue_id != mod.build_atomic_queue_plan(**_kwargs(recipient_user_id=10)).queue_id
    assert a.queue_id != mod.build_atomic_queue_plan(**_kwargs(channel="whatsapp")).queue_id


@pytest.mark.parametrize("changed,error", [
    ({"alert_id": 0}, "H2B_SCOPE_IDS_INVALID"),
    ({"empresa_id": -1}, "H2B_SCOPE_IDS_INVALID"),
    ({"recipient_user_id": True}, "H2B_SCOPE_IDS_INVALID"),
    ({"channel": "sms"}, "H2B_CHANNEL_FORBIDDEN"),
    ({"sandbox_key": ""}, "H2B_IDEMPOTENCY_KEY_REQUIRED"),
    ({"recipients_json": ""}, "H2B_RECIPIENTS_REQUIRED"),
    ({"payload_json": ""}, "H2B_PAYLOAD_REQUIRED"),
])
def test_invalid_plan_rejected(mod, changed, error):
    with pytest.raises(mod.AtomicQueuePlanDenied, match=error):
        mod.build_atomic_queue_plan(**_kwargs(**changed))


def test_sql_batch_atomic_and_idempotent(mod):
    batch = mod.TRANSACTION_SQL
    assert "SET XACT_ABORT ON;" in batch
    assert batch.index("BEGIN TRANSACTION;") < batch.index("INSERT INTO dbo.Operativo_Notificaciones_Queue")
    assert batch.index("INSERT INTO dbo.Operativo_Notificaciones_Queue") < batch.index("COMMIT TRANSACTION;")
    assert "WITH (UPDLOCK, HOLDLOCK)" in batch
    assert "H2B_IDEMPOTENCY_CONFLICT" in batch
    assert "H2B_EXISTING_QUEUE_PAYLOAD_CONFLICT" in batch
    assert "H2B_ALERT_SCOPE_OR_STATE_INVALID" in batch
    assert "H2B_ALERT_UPDATE_CONFLICT" in batch
    assert "d.PropietarioTipo = 'EMPRESA' AND d.EmpresaID = @EmpresaID" in batch
    assert "r.UsuarioObjetivoID = @RecipientUserID" in batch
    assert "sandbox_bloqueado" in batch
    assert "IF XACT_STATE() <> 0 ROLLBACK TRANSACTION" in batch
    assert batch.count("%s") == 7


def test_h1_containment_unchanged_and_no_io_dependencies():
    source = FILE.read_text(encoding="utf-8")
    h1 = H1.read_text(encoding="utf-8")
    assert "raise RuntimeError(QUARANTINE_ERROR_CODE)" in h1
    for forbidden in ("pymssql", "sql_connection", "NotificationRepository", "smtplib", "twilio", "requests.", "httpx.", "asyncio.run", "conn.commit("):
        assert forbidden not in source
