"""Offline authentication contract tests; no real secrets or network."""
import json

import pytest

from modules.integrations_runtime.toast_auth import (
    AUTH_PATH,
    ToastCredentialIdentity,
    create_toast_lease,
    evaluate_toast_lease,
    build_toast_login,
    parse_toast_authentication,
)


ORIGIN = "https://api.example.com"
HOSTS = {"api.example.com"}


def _login(**overrides):
    options = dict(origin=ORIGIN, allowed_hosts=HOSTS,
                   client_id="synthetic-id", client_secret="synthetic-secret",
                   max_credential_chars=128, max_request_bytes=512)
    options.update(overrides)
    return build_toast_login(**options)


def _body(**overrides):
    token = dict(tokenType="Bearer", accessToken="synthetic.token.signature",
                 expiresIn=86400, scope=None, idToken="discard-this",
                 refreshToken="discard-this-too")
    token.update(overrides)
    return json.dumps({"status": "SUCCESS", "token": token}).encode()


def _parse(body=None, **overrides):
    options = dict(max_response_bytes=4096, max_token_chars=1024,
                   max_expires_seconds=86400, max_scope_chars=512)
    options.update(overrides)
    return parse_toast_authentication(_body() if body is None else body, **options)


def test_exact_login_contract():
    url, body = _login()
    assert url == ORIGIN + AUTH_PATH
    assert json.loads(body) == {
        "clientId": "synthetic-id",
        "clientSecret": "synthetic-secret",
        "userAccessType": "TOAST_MACHINE_CLIENT",
    }


@pytest.mark.parametrize("overrides", [
    {"origin": "http://api.example.com"},
    {"origin": "https://other.example.com"},
    {"origin": "https://user@api.example.com"},
    {"origin": "https://api.example.com/extra"},
    {"client_id": ""}, {"client_secret": None},
    {"client_secret": "secret\r\n"}, {"client_secret": "secret space"},
    {"max_credential_chars": 2}, {"max_request_bytes": 8},
    {"max_request_bytes": True},
])
def test_invalid_login_fails_closed(overrides):
    with pytest.raises(ValueError):
        _login(**overrides)


def test_token_contract_and_safe_repr():
    result = _parse()
    assert result.access_token == "synthetic.token.signature"
    assert result.expires_in == 86400
    assert result.scope is None
    assert not hasattr(result, "refreshToken")
    assert not hasattr(result, "idToken")
    assert "synthetic" not in repr(result)
    assert "synthetic" not in str(result)
    assert _parse(_body(scope="orders:read")).scope == "orders:read"


@pytest.mark.parametrize("overrides", [
    {"tokenType": "Basic"}, {"accessToken": ""}, {"accessToken": "a b"},
    {"accessToken": "a\r\nb"}, {"accessToken": "a" * 1025},
    {"expiresIn": True}, {"expiresIn": 0}, {"expiresIn": -1},
    {"expiresIn": 86401}, {"expiresIn": "3600"}, {"expiresIn": 3600.0},
    {"scope": ["orders:read"]}, {"scope": "bad\nscope"},
    {"scope": "s" * 513},
])
def test_invalid_token_response(overrides):
    with pytest.raises(ValueError, match="Invalid Toast authentication response"):
        _parse(_body(**overrides))


@pytest.mark.parametrize("body", [
    b'[]', b'{}', b'{"status":"FAILURE","token":{}}',
    b'{"status":"SUCCESS","token":null}', b'not-json',
    b'{"status":"SUCCESS","status":"FAILURE","token":{}}',
    b'{"status":"SUCCESS","token":{"expiresIn":NaN}}',
    b'\xff', b'{"secret":"do-not-disclose"',
])
def test_malformed_response_never_exposes_provider_content(body):
    with pytest.raises(ValueError) as exc:
        _parse(body)
    assert "do-not-disclose" not in str(exc.value)


def test_response_limits_and_policy_types():
    with pytest.raises(ValueError):
        _parse(max_response_bytes=1)
    with pytest.raises(ValueError):
        _parse(max_expires_seconds=True)
    with pytest.raises(ValueError):
        _parse(max_token_chars=0)
    assert _parse(_body(expiresIn=3600), max_expires_seconds=3600).expires_in == 3600


def _identity(**overrides):
    values = dict(connection_id="connection-1", environment="sandbox",
                  credential_identity="opaque-client", credential_version="v1")
    values.update(overrides)
    return ToastCredentialIdentity(**values)


def _lease(**overrides):
    values = dict(authentication=_parse(_body(expiresIn=120)),
                  identity=_identity(), started_at=100.0,
                  completed_at=105.0, renewal_margin_seconds=20)
    values.update(overrides)
    return create_toast_lease(**values)


def test_conservative_cutoff_and_clock_high_water_mark():
    lease = _lease()
    assert lease.renew_at == 200
    observed = evaluate_toast_lease(lease, current_identity=_identity(),
                                   observed_at=199.5)
    assert observed.authentication is lease.authentication
    assert observed.last_observed == 199.5
    with pytest.raises(ValueError, match="regressed"):
        evaluate_toast_lease(observed, current_identity=_identity(),
                             observed_at=199)
    assert evaluate_toast_lease(observed, current_identity=_identity(),
                                observed_at=200) is None


@pytest.mark.parametrize("overrides", [
    {"connection_id": "connection-2"},
    {"environment": "production"},
    {"credential_identity": "opaque-other"},
    {"credential_version": "v2"},
])
def test_identity_change_invalidates_lease(overrides):
    assert evaluate_toast_lease(_lease(), current_identity=_identity(**overrides),
                                observed_at=106) is None


@pytest.mark.parametrize("overrides", [
    {"started_at": -1}, {"started_at": float("inf")},
    {"started_at": True}, {"completed_at": float("nan")},
    {"completed_at": 99}, {"completed_at": 200},
    {"renewal_margin_seconds": -1}, {"renewal_margin_seconds": 120},
    {"renewal_margin_seconds": True},
    {"renewal_margin_seconds": float("inf")},
    {"started_at": 10 ** 500},
])
def test_invalid_lease_inputs_fail_closed(overrides):
    with pytest.raises(ValueError):
        _lease(**overrides)


@pytest.mark.parametrize("now", [104, -1, True, float("nan"), float("inf")])
def test_invalid_clock_samples_fail_closed(now):
    with pytest.raises(ValueError):
        evaluate_toast_lease(_lease(), current_identity=_identity(),
                             observed_at=now)


@pytest.mark.parametrize("overrides", [
    {"connection_id": ""}, {"environment": " sandbox"},
    {"credential_identity": "a\nb"}, {"credential_version": None},
])
def test_invalid_identity(overrides):
    with pytest.raises(ValueError):
        _identity(**overrides)


def test_sensitive_values_absent_from_repr():
    lease = _lease()
    for value in (lease, lease.identity, lease.authentication):
        assert "synthetic.token" not in repr(value)
        assert "opaque-client" not in repr(value)
        assert "connection-1" not in repr(value)
    with pytest.raises(ValueError) as exc:
        _identity(credential_identity="do-not-disclose\n")
    assert "do-not-disclose" not in str(exc.value)
