"""G4A.2: RRR HTTP status is not an authoritative POS comanda persistence ACK."""
import json
import sqlite3
import uuid

import pytest

from modules.edge.comandero_local_core import ComanderoLocalCore
from modules.edge import gestor_sincronizacion_rafagas as sync_module


def _pending_ticket(db_path):
    core = ComanderoLocalCore(db_path=str(db_path))
    tx_uuid = str(uuid.uuid4())
    core.registrar_comanda_offline(
        mesa_id="MESA-TEST",
        empleado_id="EMP-TEST",
        tipo_comensal="PUBLICO",
        items=[{"id_producto": "SKU-TEST", "cantidad": 1}],
        totales={"gran_total": 1},
        contabilidad={},
        rrr_attribution={
            "source_system": "COMANDERO",
            "server_id": "DEV-SERVER",
        },
        transaction_uuid=tx_uuid,
    )
    return tx_uuid


def _queue_status(db_path, tx_uuid):
    with sqlite3.connect(db_path) as conn:
        return conn.execute(
            "SELECT estado FROM cola_sincronizacion_offline WHERE uuid_transaccion = ?",
            (tx_uuid,),
        ).fetchone()[0]


@pytest.mark.parametrize("http_status", [200, 201, 202])
def test_rrr_http_success_does_not_acknowledge_comanda(monkeypatch, tmp_path, http_status):
    db_path = tmp_path / "edge.db"
    tx_uuid = _pending_ticket(db_path)
    sent = []

    class FakeResponse:
        status = http_status

        def read(self):
            return json.dumps({"status": "ATTRIBUTED", "source_key": tx_uuid}).encode("utf-8")

    class FakeConnection:
        def request(self, method, path, body=None, headers=None):
            sent.append((method, path, json.loads(body), headers))

        def getresponse(self):
            return FakeResponse()

    monkeypatch.setattr(
        sync_module.http.client,
        "HTTPConnection",
        lambda *args, **kwargs: FakeConnection(),
    )
    monkeypatch.setattr(
        sync_module.GestorSincronizacionRafagas,
        "verificar_enlace_rafaga_internet",
        lambda self: True,
    )

    sender = sync_module.GestorSincronizacionRafagas(
        db_path=str(db_path),
        hub_host="fixture.invalid",
        sync_agent_token="fixture-token",
    )
    sender.procesar_rafaga_sincronizacion()

    assert len(sent) == 1
    assert sent[0][0:2] == ("POST", "/api/rrr/attribution/transactions")
    assert sent[0][2]["source_transaction_uuid"] == tx_uuid
    assert _queue_status(db_path, tx_uuid) == "PENDING_SYNC"


def test_missing_attribution_does_not_acknowledge_comanda(monkeypatch, tmp_path):
    db_path = tmp_path / "edge.db"
    core = ComanderoLocalCore(db_path=str(db_path))
    tx_uuid = core.registrar_comanda_offline(
        mesa_id="MESA-TEST",
        empleado_id="EMP-TEST",
        tipo_comensal="PUBLICO",
        items=[{"id_producto": "SKU-TEST", "cantidad": 1}],
        totales={"gran_total": 1},
        contabilidad={},
    )
    monkeypatch.setattr(
        sync_module.GestorSincronizacionRafagas,
        "verificar_enlace_rafaga_internet",
        lambda self: True,
    )
    sender = sync_module.GestorSincronizacionRafagas(
        db_path=str(db_path),
        hub_host="fixture.invalid",
        sync_agent_token="fixture-token",
    )
    sender.procesar_rafaga_sincronizacion()
    assert _queue_status(db_path, tx_uuid) == "PENDING_SYNC"
