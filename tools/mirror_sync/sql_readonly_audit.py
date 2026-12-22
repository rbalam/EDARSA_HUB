#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / 'backend'
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

# Load the same canonical validator without initializing integrations_runtime or opening SQL.
from modules.agent_harness.sql_lab_metadata_policy import validate_readonly_sql

def _json_value(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, UUID):
        return str(value)
    return value

ALLOWED_POS_SYSTEM_TYPES = {'MPRO', 'SOFTRESTAURANT'}
UNIT_CODE_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{1,31}$')
SERVER_ID_RE = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')

def _query_evidence(conn, queries: list[dict[str, Any]], max_rows: int, *, target: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    evidence = []
    for item in queries:
        name = str(item.get('name') or '').strip()
        sql = validate_readonly_sql(str(item.get('sql') or ''))
        cur = conn.cursor()
        cur.execute(sql)
        columns = [d[0] for d in (cur.description or [])]
        rows = cur.fetchmany(max_rows + 1) if cur.description else []
        truncated = len(rows) > max_rows
        rows = rows[:max_rows]
        row = {
            'name': name,
            'columns': columns,
            'rows': [[_json_value(v) for v in result_row] for result_row in rows],
            'row_count_returned': len(rows),
            'truncated': truncated,
        }
        if target:
            row['target'] = target
        evidence.append(row)
    return evidence

def _registry_private_address(value, *, stage):
    from ipaddress import IPv4Address, IPv4Network
    if stage not in ("SOURCE", "TARGET", "DEV_PIN"):
        raise ValueError("QA_REGISTRY_STAGE_INVALID")
    prefix = "QA_REGISTRY_" + stage
    if not str(value or "").strip():
        raise ValueError(prefix + "_ADDRESS_MISSING")
    try:
        ip = IPv4Address(str(value))
    except ValueError:
        raise ValueError(prefix + "_IPV4_LITERAL_REQUIRED") from None
    if not any(ip in IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError(prefix + "_ADDRESS_NOT_PRIVATE")
    return str(ip)


def _registry_runtime(env):
    """Resolve explicit SQL isolation labels without trusting a default or branch."""
    labels = set()
    for name in ("EDARSAHUB_ENV", "APP_ENV", "EDARSA_ENV", "ENVIRONMENT"):
        value = (env.get(name) or "").strip().lower()
        if value:
            labels.add("development" if value == "dev" else value)
    if len(labels) > 1:
        raise ValueError("QA_REGISTRY_ENVIRONMENT_CONFLICT")
    return next(iter(labels), "")


def _registry_source():
    import os
    from modules.agent_harness.sql_environment_isolation import evaluate_sql_dev_prod_isolation
    from ipaddress import IPv4Address
    env = os.environ
    host = _registry_private_address(env.get("EDARSAHUB_SQL_HOST"), stage="SOURCE")
    dev = _registry_private_address(env.get("EDARSAHUB_DEV_REGISTRY_HOST", "").strip(), stage="DEV_PIN")
    if host != dev:
        raise ValueError("QA_REGISTRY_SOURCE_PIN_MISMATCH")
    try:
        production_ip = str(IPv4Address(env.get("EDARSAHUB_PRODUCTION_SQL_HOST", "").strip()))
    except ValueError:
        raise ValueError("QA_REGISTRY_PRODUCTION_REFERENCE_INVALID") from None
    if host == production_ip:
        raise ValueError("QA_REGISTRY_SHARED_SOURCE")
    runtime = _registry_runtime(env)
    if runtime not in ("development", "preview", "dev"):
        raise ValueError("QA_REGISTRY_SOURCE_ENVIRONMENT_INVALID")
    raw_port = env.get("EDARSAHUB_SQL_PORT", "1433")
    if not re.fullmatch(r"[0-9]{1,5}", raw_port) or not 1 <= int(raw_port) <= 65535 or int(raw_port) in (8017, 8018):
        raise ValueError("QA_REGISTRY_SOURCE_PORT_INVALID")
    if (env.get("EDARSAHUB_SQL_DATABASE") != "EDARSAHUB"
            or env.get("EDARSAHUB_SQL_USER") != "HRLectura"
            or not evaluate_sql_dev_prod_isolation(
                operation_mode="READ_ONLY", production_allowed=False, runtime_env=runtime).allowed):
        raise ValueError("QA_REGISTRY_SOURCE_NOT_VERIFIED")
    return host, production_ip


def _dba_mounted_host(path):
    import os
    import stat
    # A single DBA-provisioned mount, never a caller-supplied SQL destination.
    if path != "/run/secrets/edarsahub_dba_registry_host":
        raise ValueError("QA_REGISTRY_MOUNT_INVALID")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            meta = os.fstat(fd)
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0
                    or meta.st_mode & 0o022 or not 1 <= meta.st_size <= 17):
                raise ValueError("QA_REGISTRY_MOUNT_INVALID")
            data = os.read(fd, 18)
            if len(data) != meta.st_size:
                raise ValueError("QA_REGISTRY_MOUNT_INVALID")
            return data.decode("ascii").rstrip("\r\n")
        finally:
            os.close(fd)
    except (OSError, UnicodeError):
        raise ValueError("QA_REGISTRY_MOUNT_UNAVAILABLE") from None


def _registry_cli_source(env):
    key = "EDARSAHUB_DBA_REGISTRY_HOST"
    mount = key + "_FILE"
    runtime = _registry_runtime(env)
    if key not in env and mount not in env:
        if runtime not in ("development", "dev"):
            return
        import os
        path = "/run/secrets/edarsahub_dba_registry_host"
        try:
            os.lstat(path)
        except FileNotFoundError:
            return
        except OSError:
            raise ValueError("QA_REGISTRY_MOUNT_UNAVAILABLE") from None
        raw = _dba_mounted_host(path)
    elif runtime not in ("development", "preview", "dev"):
        raise ValueError("QA_REGISTRY_SOURCE_ENVIRONMENT_INVALID")
    elif mount in env and key in env:
        raise ValueError("QA_REGISTRY_AMBIGUOUS_SOURCE")
    else:
        raw = _dba_mounted_host(env[mount]) if mount in env else env[key]
    host = _registry_private_address(raw, stage="SOURCE")
    pin = _registry_private_address(env.get("EDARSAHUB_DEV_REGISTRY_HOST"), stage="DEV_PIN")
    if host != pin:
        raise ValueError("QA_REGISTRY_SOURCE_PIN_MISMATCH")
    if host == str(env.get("EDARSAHUB_PRODUCTION_SQL_HOST") or "").strip():
        raise ValueError("QA_REGISTRY_SHARED_SOURCE")
    # Only called in the dedicated CLI after the exact profile check.
    env.update({key: host, "EDARSAHUB_SQL_HOST": host})


def _provision_dba_registry(env):
    """Bind only the disposable SQL reader. Never take a host from the job."""
    import socket
    runtime = _registry_runtime(env)
    if not runtime:
        raise ValueError("QA_REGISTRY_ENVIRONMENT_MISSING")
    if runtime == "preview":
        raise ValueError("QA_REGISTRY_PREVIEW_NOT_DEVELOPMENT")
    if runtime != "development":
        raise ValueError("QA_REGISTRY_SOURCE_ENVIRONMENT_INVALID")
    key = "EDARSAHUB_DBA_REGISTRY_HOST"
    candidate = dict(env)
    _registry_cli_source(candidate)
    if key not in candidate:
        dns = candidate.get("EDARSAHUB_DBA_REGISTRY_FQDN", "")
        if not dns:
            raise ValueError("QA_REGISTRY_DBA_SOURCE_REQUIRED")
        if len(dns) > 253 or not re.fullmatch(
                r"(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}", dns):
            raise ValueError("QA_REGISTRY_DBA_FQDN_INVALID")
        _registry_private_address(candidate.get("EDARSAHUB_DEV_REGISTRY_HOST"), stage="DEV_PIN")
        try:
            addresses = {item[4][0] for item in socket.getaddrinfo(
                dns + ".", None, socket.AF_INET, socket.SOCK_STREAM)}
        except OSError:
            raise ValueError("QA_REGISTRY_DBA_DNS_FAILED") from None
        if len(addresses) != 1:
            raise ValueError("QA_REGISTRY_DBA_DNS_NOT_UNIQUE")
        candidate[key] = addresses.pop()
        _registry_cli_source(candidate)
    env.update({key: candidate[key], "EDARSAHUB_SQL_HOST": candidate[key]})


def _isolated_qa_registry(queries):
    # CLI execution starts in tools/mirror_sync; backend/tools can shadow the repository package.
    if not sys.path or sys.path[0] != str(ROOT):
        sys.path.insert(0, str(ROOT))
    from modules.worker_ingress.semantic_capabilities import sql_readonly_profiles
    provision = queries[0].get("name") == "dba_infra_qa_private_route_v1"
    code = "DBA_INFRA_QA_PRIVATE_ROUTE_V1" if provision else "SERVER_REGISTRY_EDARSAHUB_QA_V1"
    expected = sql_readonly_profiles()[code].queries
    if list(expected) != queries:
        raise ValueError("QA_REGISTRY_PROFILE_MISMATCH")
    if provision and __name__ != "__main__":
        raise ValueError("QA_REGISTRY_CLI_REQUIRED")
    if __name__ == "__main__":
        import os
        if provision:
            _provision_dba_registry(os.environ)
        else:
            _registry_cli_source(os.environ)
    host, prod = _registry_source()
    from core.sql_first.db import readonly_sql_connection
    try:
        with readonly_sql_connection("default") as conn:
            evidence = _query_evidence(conn, queries, 1)
            conn.rollback()
    except Exception:
        raise ValueError("QA_REGISTRY_READ_FAILED") from None
    item = evidence[0]
    if item["truncated"] or len(item["rows"]) != 1:
        raise ValueError("QA_REGISTRY_NO_UNIQUE_TECHNICAL_RECORD")
    sid, address, port, db, active, visible, reader = item["rows"][0]
    if (not SERVER_ID_RE.fullmatch(str(sid)) or _registry_private_address(address, stage="TARGET") in (host, prod)
            or not str(port).isdigit() or not 1 <= int(port) <= 65535 or int(port) in (8017, 8018)
            or db != "EDARSAHUB_QA" or active != 0 or visible != 0 or reader != 1):
        raise ValueError("QA_REGISTRY_TARGET_REJECTED")
    if provision:
        evidence = [{"name": "dba_infra_qa_private_route_v1", "columns": ["registry_verified"],
                     "rows": [[1]], "truncated": False, "row_count": 1}]
    return {"status": "PASS", "mode": "READ_ONLY_SQL", "connection": "readonly_sql_connection:default",
            "evidence": evidence}


def _resolve_sealed_lab_contract(
    queries: list[dict[str, Any]],
    *,
    server_id_value: str,
    include_inactive: bool,
    lab_profile_code: str | None = None,
    explicit_attestation: Any = None,
    state_root: Path | None = None,
) -> tuple[bool, Any | None]:
    """Uniform sealed lab verifier for CLI and direct Python routes; leaves shared SERVER audits untouched."""
    marked = [
        q for q in queries
        if isinstance(q, dict)
        and (q.get('lab_profile_code') is not None or q.get('lab_attestation_binding_sha256') is not None)
    ]
    if explicit_attestation is None and lab_profile_code is None and not marked:
        return False, None
    from modules.agent_harness.sql_lab_metadata_policy import verify_sealed_lab_execution_contract

    _, verified_att = verify_sealed_lab_execution_contract(
        queries=queries,
        server_id=server_id_value,
        include_inactive=bool(include_inactive),
        profile_code=lab_profile_code,
        lab_attestation=explicit_attestation,
        state_root=state_root,
    )
    return True, verified_att


def execute_queries(queries: list[dict[str, Any]], max_rows: int = 200, *, source: str = 'EDARSAHUB', units: list[str] | None = None, system_types: list[str] | None = None, server_id: str | None = None, include_inactive: bool = False, lab_profile_code: str | None = None, lab_attestation: Any = None, operational_server_ids_override: list[str] | None = None, state_root_override: Path | None = None) -> dict[str, Any]:
    source_name = str(source or 'EDARSAHUB').strip().upper()
    if any(q.get("name") in ("registry_edarsahub_qa_v1", "dba_infra_qa_private_route_v1") for q in queries):
        if source_name != "EDARSAHUB" or units or system_types or server_id or include_inactive or lab_profile_code or lab_attestation:
            raise ValueError("QA_REGISTRY_SELECTORS_FORBIDDEN")
        return _isolated_qa_registry(queries)
    unit_codes = [str(value).strip().upper() for value in (units or [])]
    requested_types = [str(value).strip().upper() for value in (system_types or [])]

    if source_name == 'EDARSAHUB':
        if unit_codes or requested_types or server_id or include_inactive:
            raise ValueError('EDARSAHUB_SOURCE_DOES_NOT_ACCEPT_EXTERNAL_SELECTORS')
        from core.sql_first.db import readonly_sql_connection
        with readonly_sql_connection('default') as conn:
            evidence = _query_evidence(conn, queries, max_rows)
            try:
                conn.rollback()
            except Exception:
                pass
        return {'status': 'PASS', 'mode': 'READ_ONLY_SQL', 'connection': 'readonly_sql_connection:default', 'evidence': evidence}

    if source_name == 'SERVER':
        if unit_codes or requested_types:
            raise ValueError('SERVER_SOURCE_DOES_NOT_ACCEPT_POS_SELECTORS')
        server_id_value = str(server_id or '').strip()
        if not SERVER_ID_RE.fullmatch(server_id_value):
            raise ValueError('SERVER_ID_REQUIRED_OR_INVALID')
        from core.server_registry import get_server_connection_info_with_secrets
        from core.secret_manager import decrypt_secret, is_encrypted_secret
        from core.sql_first.connection_factory import get_external_sql_connection
        sealed_lab_mode, verified_att = _resolve_sealed_lab_contract(
            queries,
            server_id_value=server_id_value,
            include_inactive=bool(include_inactive),
            lab_profile_code=lab_profile_code,
            explicit_attestation=lab_attestation,
            state_root=state_root_override,
        )
        server = get_server_connection_info_with_secrets(server_id_value, include_inactive=bool(include_inactive))
        if not server:
            raise ValueError('SERVER_NOT_RESOLVED')
        if sealed_lab_mode:
            from modules.agent_harness.sql_lab_metadata_policy import (
                assert_canonical_server_record_is_isolated_lab,
                verify_lab_runtime_identity_and_privileges,
            )
            assert_canonical_server_record_is_isolated_lab(
                server,
                verified_att,
                operational_ids=operational_server_ids_override,
            )
        password = server.get('password')
        if not password:
            raise ValueError('SERVER_PASSWORD_NOT_CONFIGURED')
        if is_encrypted_secret(password):
            password = decrypt_secret(password)
        config = {
            'host': server.get('host'),
            'port': server.get('port', 1433),
            'database': server.get('database'),
            'username': server.get('username'),
            'password_decrypted': password,
            'timeout': 30,
            'login_timeout': 10,
        }
        target = {
            'server_id': str(server.get('id') or server_id_value),
            'name': str(server.get('name') or ''),
            'system_type': str(server.get('system_type') or ''),
            'database': str(server.get('database') or ''),
            'active': bool(server.get('active', False)),
        }
        runtime_attestation = None
        conn = get_external_sql_connection(config)
        try:
            if sealed_lab_mode:
                runtime_attestation = verify_lab_runtime_identity_and_privileges(conn, verified_att)
            evidence = _query_evidence(conn, queries, max_rows, target=target)
            try:
                conn.rollback()
            except Exception:
                pass
        finally:
            conn.close()
        response_payload: dict[str, Any] = {
            'status': 'PASS',
            'mode': 'READ_ONLY_SQL',
            'connection': 'server_registry+get_external_sql_connection',
            'targets': [target],
            'evidence': evidence,
        }
        if runtime_attestation is not None:
            response_payload['lab_runtime_attestation'] = runtime_attestation
        return response_payload

    if source_name != 'POS':
        raise ValueError('INVALID_READONLY_SOURCE')
    if server_id or include_inactive:
        raise ValueError('POS_SOURCE_DOES_NOT_ACCEPT_SERVER_SELECTORS')
    if not unit_codes or any(not UNIT_CODE_RE.fullmatch(code) for code in unit_codes):
        raise ValueError('POS_UNITS_REQUIRED_OR_INVALID')
    if not requested_types or any(value not in ALLOWED_POS_SYSTEM_TYPES for value in requested_types):
        raise ValueError('POS_SYSTEM_TYPES_REQUIRED_OR_INVALID')

    from core.connections.pos_runtime_resolver import list_pos_runtime_contexts
    from core.sql_first.connection_factory import get_external_sql_connection

    contexts = list_pos_runtime_contexts(system_types=requested_types)
    evidence = []
    targets = []
    for code in unit_codes:
        matches = [context for context in contexts if context.unidad_codigo.upper() == code]
        if len(matches) != 1:
            raise ValueError(f'POS_UNIT_NOT_UNIQUELY_RESOLVED:{code}')
        context = matches[0]
        target = {
            'unidad_codigo': context.unidad_codigo,
            'system_type': context.system_type,
            'server_id': context.server_id,
            'database': context.database,
        }
        conn = get_external_sql_connection(context.external_connection_config(as_dict=False))
        try:
            evidence.extend(_query_evidence(conn, queries, max_rows, target=target))
            try:
                conn.rollback()
            except Exception:
                pass
        finally:
            conn.close()
        targets.append(target)

    return {
        'status': 'PASS',
        'mode': 'READ_ONLY_SQL',
        'connection': 'PosRuntimeResolver+get_external_sql_connection',
        'targets': targets,
        'evidence': evidence,
    }

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--queries-json', required=True)
    parser.add_argument('--max-rows', type=int, default=200)
    parser.add_argument('--source', choices=['EDARSAHUB', 'POS', 'SERVER'], default='EDARSAHUB')
    parser.add_argument('--units-json', default='[]')
    parser.add_argument('--system-types-json', default='[]')
    parser.add_argument('--server-id')
    parser.add_argument('--include-inactive', action='store_true')
    args = parser.parse_args()
    try:
        queries = json.loads(args.queries_json)
        units = json.loads(args.units_json)
        system_types = json.loads(args.system_types_json)
        if not isinstance(queries, list) or not queries:
            raise ValueError('QUERIES_REQUIRED')
        if not isinstance(units, list) or not isinstance(system_types, list):
            raise ValueError('POS_SELECTORS_MUST_BE_LISTS')
        for item in queries:
            if not isinstance(item, dict) or not str(item.get('name') or '').strip():
                raise ValueError('QUERY_NAME_REQUIRED')
        result = execute_queries(
            queries,
            max_rows=max(1, min(args.max_rows, 500)),
            source=args.source,
            units=units,
            system_types=system_types,
            server_id=args.server_id,
            include_inactive=args.include_inactive,
        )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except Exception as exc:
        print(json.dumps({'status': 'FAIL', 'error': f'{type(exc).__name__}:{exc}'}, ensure_ascii=False, sort_keys=True))
        return 2

if __name__ == '__main__':
    raise SystemExit(main())
