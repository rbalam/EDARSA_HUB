from modules.integrations_runtime import health


class FakeCursor:
    def __init__(self, row=None):
        self.row = row
        self.calls = []

    def execute(self, sql, params=None):
        self.calls.append((sql, params))

    def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, row=None):
        self.cursor_obj = FakeCursor(row=row)
        self.commit_calls = 0
        self.rollback_calls = 0
        self.close_calls = 0

    def cursor(self, as_dict=False):
        return self.cursor_obj

    def commit(self):
        self.commit_calls += 1

    def rollback(self):
        self.rollback_calls += 1

    def close(self):
        self.close_calls += 1


def test_health_persistence_uses_single_driver_owned_transaction(monkeypatch):
    conn = FakeConnection(row=None)

    monkeypatch.setattr(
        health,
        "open_validated_writer_connection",
        lambda: (conn, object()),
    )

    health.persist_connection_health(
        "00000000-0000-4000-8000-000000000641",
        success=True,
        latency_ms=1,
    )

    sql = "\n".join(call[0] for call in conn.cursor_obj.calls)

    assert "SET XACT_ABORT ON" in sql
    assert "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE" in sql
    assert "BEGIN TRANSACTION" not in sql
    assert "INSERT INTO dbo.Servidores_ConexionEstado" in sql
    assert conn.commit_calls == 1
    assert conn.rollback_calls == 0
    assert conn.close_calls == 1


def test_health_persistence_rolls_back_on_failure(monkeypatch):
    conn = FakeConnection(row=None)

    def failing_execute(sql, params=None):
        conn.cursor_obj.calls.append((sql, params))
        if "INSERT INTO dbo.Servidores_ConexionEstado" in sql:
            raise RuntimeError("simulated insert failure")

    conn.cursor_obj.execute = failing_execute

    monkeypatch.setattr(
        health,
        "open_validated_writer_connection",
        lambda: (conn, object()),
    )

    try:
        health.persist_connection_health(
            "00000000-0000-4000-8000-000000000642",
            success=True,
            latency_ms=1,
        )
    except RuntimeError as exc:
        assert "simulated insert failure" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")

    assert conn.commit_calls == 0
    assert conn.rollback_calls == 1
    assert conn.close_calls == 1

def test_api_local_probe_normalizes_latency_before_real_health_helper(monkeypatch):
    import asyncio
    from modules.api_connections import repository as api_repository
    from modules.integrations_runtime import api_local_sync

    conn = FakeConnection(row=None)
    monkeypatch.setattr(
        health, "open_validated_writer_connection", lambda: (conn, object()),
    )

    async def resolve_config(server_id):
        assert server_id == "00000000-0000-4000-8000-000000000671"
        return api_local_sync.ApiLocalSyncConfig(
            server_id=server_id,
            server_name="Synthetic API",
            api_url="https://example.invalid/api",
            api_key="synthetic",
        )

    monkeypatch.setattr(api_local_sync, "resolve_api_local_sync_config", resolve_config)
    monkeypatch.setattr(
        api_local_sync, "execute_api_local_readonly",
        lambda *_args, **_kwargs: [{"test": 1}],
    )

    result = asyncio.run(api_repository.test_api_connection_health(
        api_id="00000000-0000-4000-8000-000000000671",
    ))
    assert result["success"] is True
    assert result["health_persisted"] is True
    assert type(result["response_time_ms"]) is float
    inserts = [
        params for sql, params in conn.cursor_obj.calls
        if "INSERT INTO dbo.Servidores_ConexionEstado" in sql
    ]
    assert len(inserts) == 1
    assert type(inserts[0][3]) is int
    assert inserts[0][3] >= 0
    assert conn.commit_calls == 1


def test_api_local_failed_probe_persists_error_without_real_io(monkeypatch):
    import asyncio
    from modules.api_connections import repository as api_repository
    from modules.integrations_runtime import api_local_sync

    conn = FakeConnection(row=None)
    monkeypatch.setattr(
        health, "open_validated_writer_connection", lambda: (conn, object()),
    )

    async def resolve_config(server_id):
        return api_local_sync.ApiLocalSyncConfig(
            server_id=server_id,
            server_name="Synthetic API",
            api_url="https://example.invalid/api",
            api_key="synthetic",
        )

    def failed_probe(*_args, **_kwargs):
        raise api_local_sync.ApiLocalSyncError("API_LOCAL_HTTP_500_UPSTREAM_SQL_CONNECTIVITY")

    monkeypatch.setattr(api_local_sync, "resolve_api_local_sync_config", resolve_config)
    monkeypatch.setattr(api_local_sync, "execute_api_local_readonly", failed_probe)
    result = asyncio.run(api_repository.test_api_connection_health(
        api_id="00000000-0000-4000-8000-000000000672",
    ))
    assert result["success"] is False
    assert result["status_code"] == 500
    assert result["health_persisted"] is True
    inserts = [
        params for sql, params in conn.cursor_obj.calls
        if "INSERT INTO dbo.Servidores_ConexionEstado" in sql
    ]
    assert len(inserts) == 1
    assert inserts[0][2] == "ERROR"
    assert type(inserts[0][3]) is int
    assert conn.commit_calls == 1

    # Ad-hoc probe cannot create a canonical health identity or SQL write.
    before = conn.commit_calls
    adhoc = asyncio.run(api_repository.test_api_connection_health(
        url="https://example.invalid/api",
    ))
    assert adhoc["success"] is False
    assert "health_persisted" not in adhoc
    assert conn.commit_calls == before
