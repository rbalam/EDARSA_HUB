from contextlib import nullcontext
from unittest.mock import MagicMock

import pytest
from modules.worker_ingress import semantic_capabilities as sem
from tools.mirror_sync import sql_readonly_audit as audit
from core.sql_first import db


CODE = "SERVER_REGISTRY_EDARSAHUB_QA_V1"


def queries():
    return list(sem.sql_readonly_profiles()[CODE].queries)


def test_dba_cli_private_binding(monkeypatch):
    import os
    configure(monkeypatch)
    parent = dict(os.environ)
    child = dict(parent, EDARSAHUB_SQL_HOST="203.0.113.10")
    audit._registry_cli_source(child)
    assert child["EDARSAHUB_SQL_HOST"] == "203.0.113.10"
    child["EDARSAHUB_DBA_REGISTRY_HOST"] = child["EDARSAHUB_DEV_REGISTRY_HOST"]
    audit._registry_cli_source(child)
    assert child["EDARSAHUB_SQL_HOST"] == parent["EDARSAHUB_DEV_REGISTRY_HOST"]
    assert dict(os.environ) == parent


@pytest.mark.parametrize("key,value", [
    ("EDARSAHUB_DBA_REGISTRY_HOST", ""),
    ("EDARSAHUB_DBA_REGISTRY_HOST", "203.0.113.1"),
    ("EDARSAHUB_DEV_REGISTRY_HOST", "10.0.0.9"),
    ("EDARSAHUB_ENV", "production"),
])
def test_dba_binding_fail_closed(monkeypatch, key, value):
    import os
    configure(monkeypatch)
    child = dict(os.environ, EDARSAHUB_DBA_REGISTRY_HOST="10.0.0.4")
    child[key] = value
    snapshot = child.copy()
    with pytest.raises(ValueError):
        audit._registry_cli_source(child)
    assert child == snapshot


@pytest.mark.parametrize("runtime", ["development", "production", "preview"])
def test_dba_auto_mount_scoped(monkeypatch, runtime):
    child = {"EDARSAHUB_ENV": runtime, "EDARSAHUB_DEV_REGISTRY_HOST": "10.0.0.4",
             "EDARSAHUB_PRODUCTION_SQL_HOST": "10.0.0.5"}
    read = MagicMock(return_value="10.0.0.4")
    monkeypatch.setattr(audit, "_dba_mounted_host", read)
    import os
    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", MagicMock())
        audit._registry_cli_source(child)
    if runtime == "development":
        read.assert_called_once_with("/run/secrets/edarsahub_dba_registry_host")
        assert child["EDARSAHUB_DBA_REGISTRY_HOST"] == child["EDARSAHUB_SQL_HOST"] == "10.0.0.4"
    else:
        read.assert_not_called()
        assert "EDARSAHUB_DBA_REGISTRY_HOST" not in child


def test_dba_auto_mount_pin_rejected(monkeypatch):
    child = {"EDARSAHUB_ENV": "dev", "EDARSAHUB_DEV_REGISTRY_HOST": "10.0.0.4"}
    monkeypatch.setattr(audit, "_dba_mounted_host", lambda path: "10.0.0.6")
    import os
    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", MagicMock())
        with pytest.raises(ValueError, match="QA_REGISTRY_SOURCE_PIN_MISMATCH"):
            audit._registry_cli_source(child)
    assert "EDARSAHUB_SQL_HOST" not in child


def test_dba_mount_scoped(monkeypatch):
    import os
    configure(monkeypatch)
    parent = dict(os.environ)
    child = dict(parent, EDARSAHUB_DBA_REGISTRY_HOST_FILE="mount", EDARSAHUB_SQL_HOST="203.0.113.1")
    read = MagicMock(return_value=parent["EDARSAHUB_DEV_REGISTRY_HOST"])
    monkeypatch.setattr(audit, "_dba_mounted_host", read)
    audit._registry_cli_source(child)
    assert child["EDARSAHUB_DBA_REGISTRY_HOST"] == child["EDARSAHUB_SQL_HOST"] == parent["EDARSAHUB_DEV_REGISTRY_HOST"]
    assert parent == dict(os.environ)
    read.assert_called_once_with("mount")


@pytest.mark.parametrize("key,value", [
    ("EDARSAHUB_DBA_REGISTRY_HOST", "10.0.0.4"),
    ("EDARSAHUB_DEV_REGISTRY_HOST", "10.0.0.7"),
    ("EDARSAHUB_PRODUCTION_SQL_HOST", "10.0.0.4"),
    ("EDARSAHUB_ENV", "production"),
])
def test_dba_mount_reject(monkeypatch, key, value):
    import os
    configure(monkeypatch)
    child = dict(os.environ, EDARSAHUB_DBA_REGISTRY_HOST_FILE="mount")
    child[key] = value
    original = child.copy()
    monkeypatch.setattr(audit, "_dba_mounted_host", lambda _: "10.0.0.4")
    with pytest.raises(ValueError):
        audit._registry_cli_source(child)
    assert child == original


def test_dba_no_arbitrary_mount():
    with pytest.raises(ValueError, match="QA_REGISTRY_MOUNT_INVALID"):
        audit._dba_mounted_host("/tmp/unauthorized")


def configure(monkeypatch):
    for label in ("APP_ENV", "EDARSA_ENV", "ENVIRONMENT"):
        monkeypatch.delenv(label, raising=False)
    monkeypatch.delenv("EDARSAHUB_DBA_REGISTRY_HOST_FILE", raising=False)
    monkeypatch.delenv("EDARSAHUB_DBA_REGISTRY_HOST", raising=False)
    for key, value in dict(EDARSAHUB_ENV="development", EDARSAHUB_SQL_HOST="10.0.0.4",
                           EDARSAHUB_SQL_DATABASE="EDARSAHUB", EDARSAHUB_SQL_USER="HRLectura",
                           EDARSAHUB_DEV_REGISTRY_HOST="10.0.0.4", EDARSAHUB_SQL_PORT="1433",
                           EDARSAHUB_PRODUCTION_SQL_HOST="10.0.0.8").items():
        monkeypatch.setenv(key, value)


@pytest.mark.parametrize("label", ["EDARSAHUB_ENV", "APP_ENV", "EDARSA_ENV", "ENVIRONMENT"])
def test_registry_alias_only(label, monkeypatch):
    import os
    configure(monkeypatch)
    monkeypatch.delenv("EDARSAHUB_ENV")
    monkeypatch.setenv(label, " DeV ")
    child = dict(os.environ, EDARSAHUB_DBA_REGISTRY_HOST="10.0.0.4")
    audit._provision_dba_registry(child)
    assert child["EDARSAHUB_SQL_HOST"] == "10.0.0.4"
    assert audit._registry_source() == ("10.0.0.4", "10.0.0.8")


@pytest.mark.parametrize("labels,code", [
    ({}, "ENVIRONMENT_MISSING"),
    ({"APP_ENV": " ", "ENVIRONMENT": ""}, "ENVIRONMENT_MISSING"),
    ({"EDARSAHUB_ENV": "dev", "ENVIRONMENT": "production"}, "ENVIRONMENT_CONFLICT"),
    ({"EDARSA_ENV": "development", "APP_ENV": "preview"}, "ENVIRONMENT_CONFLICT"),
    ({"EDARSA_ENV": "staging"}, "ENVIRONMENT_INVALID"),
    ({"ENVIRONMENT": "prod"}, "ENVIRONMENT_INVALID"),
])
def test_dba_environment_denied_before_provision(labels, code, monkeypatch):
    bind = MagicMock()
    monkeypatch.setattr(audit, "_registry_cli_source", bind)
    with pytest.raises(ValueError, match=code):
        audit._provision_dba_registry(labels)
    bind.assert_not_called()


def test_registry_equivalent_labels():
    assert audit._registry_runtime({"EDARSA_ENV": "DEV", "APP_ENV": " development "}) == "development"


def test_dba_private_route_profile():
    req = dict(bounded_context="DBA_INFRA", constraints={"profile_code": "DBA_INFRA_QA_PRIVATE_ROUTE_V1"},
               objective="Ruta QA", capability="SQL_READONLY_PROFILE_AUDIT", mode="READ_ONLY_SQL")
    plan = sem._sql_readonly_profile_audit_builder(req)
    exact = plan["checks"][0]["queries"]
    assert not plan["actions"] and exact[0]["sql"] == queries()[0]["sql"]
    with pytest.raises(sem.SemanticCapabilityError):
        sem._sql_readonly_profile_audit_builder(dict(req, bounded_context="DOGHAUS"))
    with pytest.raises(ValueError, match="QA_REGISTRY_CLI_REQUIRED"):
        audit.execute_queries(exact)
    with pytest.raises(ValueError, match="QA_REGISTRY_PROFILE_MISMATCH"):
        audit.execute_queries(exact + queries())


@pytest.mark.parametrize("runtime,addresses,error", [
    ("development", ["10.0.0.4"], None),
    ("dev", ["10.0.0.5"], "SOURCE_PIN_MISMATCH"),
    ("dev", ["203.0.113.1"], "SOURCE_ADDRESS_NOT_PRIVATE"),
    ("dev", ["10.0.0.4", "10.0.0.5"], "DNS_NOT_UNIQUE"),
    ("preview", [], "PREVIEW_NOT_DEVELOPMENT"),
    ("production", [], "ENVIRONMENT_INVALID"),
])
def test_dba_provision(monkeypatch, runtime, addresses, error):
    import os
    import socket
    env = dict(EDARSAHUB_ENV=runtime, EDARSAHUB_DEV_REGISTRY_HOST="10.0.0.4",
               EDARSAHUB_PRODUCTION_SQL_HOST="10.0.0.8", EDARSAHUB_DBA_REGISTRY_FQDN="registry.test")
    original = dict(env)
    resolver = MagicMock(return_value=[(2, 1, 0, "", (a, 0)) for a in addresses])
    with monkeypatch.context() as m:
        m.setattr(os, "lstat", MagicMock(side_effect=FileNotFoundError))
        m.setattr(socket, "getaddrinfo", resolver)
        if error:
            with pytest.raises(ValueError, match=error):
                audit._provision_dba_registry(env)
            assert env == original
        else:
            audit._provision_dba_registry(env)
            assert env["EDARSAHUB_SQL_HOST"] == env["EDARSAHUB_DBA_REGISTRY_HOST"] == "10.0.0.4"
    if runtime in ("production", "preview"):
        resolver.assert_not_called()


def test_contract():
    req = dict(bounded_context="SERVER_REGISTRY", constraints={"profile_code": CODE},
               objective="Ficha QA aislada", capability="SQL_READONLY_PROFILE_AUDIT", mode="READ_ONLY_SQL")
    plan = sem._sql_readonly_profile_audit_builder(req)
    assert plan["actions"] == [] and plan["checks"][0]["queries"] == queries()
    sql = audit.validate_readonly_sql(queries()[0]["sql"]).lower()
    assert all(t not in sql for t in ("password", "api_key", "select *", "api_url"))
    assert all(t in sql for t in ("matches_total = 1", "not in (8017, 8018)", "edarsahub_qa", "data_source"))
    with pytest.raises(sem.SemanticCapabilityError):
        sem._sql_readonly_profile_audit_builder(dict(req, bounded_context="DOGHAUS"))


@pytest.mark.parametrize("key,value", [
    ("EDARSAHUB_ENV", "production"), ("EDARSAHUB_SQL_USER", "writer"),
    ("EDARSAHUB_DEV_REGISTRY_HOST", ""), ("EDARSAHUB_PRODUCTION_SQL_HOST", ""),
    ("EDARSAHUB_PRODUCTION_SQL_HOST", "10.0.0.4"), ("EDARSAHUB_SQL_PORT", "8018"),
    ("EDARSAHUB_SQL_PORT", "8017"), ("EDARSAHUB_SQL_HOST", "127.0.0.1"),
])
def test_block_before_connect(monkeypatch, key, value):
    configure(monkeypatch)
    monkeypatch.setenv(key, value)
    opened = MagicMock()
    monkeypatch.setattr(db, "readonly_sql_connection", opened)
    with pytest.raises(ValueError):
        audit.execute_queries(queries())
    opened.assert_not_called()


def test_minimal_record(monkeypatch):
    configure(monkeypatch)
    conn = MagicMock()
    opener = MagicMock(return_value=nullcontext(conn))
    monkeypatch.setattr(db, "readonly_sql_connection", opener)
    row = ["11111111-2222-3333-4444-555555555555", "10.0.0.7", 1433, "EDARSAHUB_QA", 0, 0, 1]
    evidence = [{"rows": [row], "truncated": False}]
    monkeypatch.setattr(audit, "_query_evidence", lambda *args: evidence)
    assert audit.execute_queries(queries())["evidence"] == evidence
    opener.assert_called_once_with("default")
    conn.rollback.assert_called_once()
    for rows in ([], [row, row], [[row[0], "10.0.0.8", *row[2:]]], [[*row[:2], 8018, *row[3:]]]):
        evidence[0]["rows"] = rows
        with pytest.raises(ValueError):
            audit.execute_queries(queries())
    with pytest.raises(ValueError, match="PROFILE_MISMATCH"):
        audit.execute_queries(queries() + queries())


def test_registry_cli_import_without_repository_pythonpath(tmp_path):
    import json
    import os
    from pathlib import Path
    import subprocess
    import sys
    script = Path(__file__).resolve().parents[2] / "tools/mirror_sync/sql_readonly_audit.py"
    # No DB configuration or credentials inherited. Stop before opening any connection.
    result = subprocess.run(
        [sys.executable, "-B", str(script), "--queries-json", json.dumps(queries())],
        env={"PATH": os.environ.get("PATH", ""), "PYTHONPATH": ""},
        cwd=tmp_path, text=True, capture_output=True, timeout=45,
    )
    assert result.returncode == 2
    assert json.loads(result.stdout)["error"].endswith("QA_REGISTRY_SOURCE_ADDRESS_MISSING")


@pytest.mark.parametrize("value,suffix", [
    (None, "ADDRESS_MISSING"), ("qa.invalid", "IPV4_LITERAL_REQUIRED"),
    ("192.0.2.1", "ADDRESS_NOT_PRIVATE"), ("127.0.0.1", "ADDRESS_NOT_PRIVATE"),
])
@pytest.mark.parametrize("stage", ["SOURCE", "TARGET", "DEV_PIN"])
def test_private_route_stage_without_addresses(value, suffix, stage):
    with pytest.raises(ValueError) as failed:
        audit._registry_private_address(value, stage=stage)
    assert str(failed.value) == "QA_REGISTRY_" + stage + "_" + suffix


def test_target_denial_is_separate_from_source(monkeypatch):
    configure(monkeypatch)
    opener = MagicMock(return_value=nullcontext(MagicMock()))
    monkeypatch.setattr(db, "readonly_sql_connection", opener)
    row = ["11111111-2222-3333-4444-555555555555", "qa.invalid", 1433, "EDARSAHUB_QA", 0, 0, 1]
    monkeypatch.setattr(audit, "_query_evidence", lambda *a: [{"rows": [row], "truncated": False}])
    with pytest.raises(ValueError, match="^QA_REGISTRY_TARGET_IPV4_LITERAL_REQUIRED$"):
        audit.execute_queries(queries())
    opener.assert_called_once_with("default")
    monkeypatch.setenv("EDARSAHUB_DEV_REGISTRY_HOST", "10.0.0.22")
    with pytest.raises(ValueError, match="^QA_REGISTRY_SOURCE_PIN_MISMATCH$"):
        audit.execute_queries(queries())
    opener.assert_called_once_with("default")
