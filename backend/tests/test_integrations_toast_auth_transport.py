"""Hermetic tests for the fixed Toast login transport."""
import json
import socket
from unittest.mock import Mock

import pytest

from modules.integrations_runtime import rest_transport as transport
from modules.integrations_runtime.toast_auth import AUTH_PATH


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected network operation")
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def _login(**overrides):
    options = dict(origin="https://api.example.com",
                   allowed_hosts={"api.example.com"},
                   client_id="synthetic-id", client_secret="synthetic-secret",
                   timeout=3, max_credential_chars=128, max_request_bytes=512,
                   max_response_bytes=4096, max_token_chars=1024,
                   max_expires_seconds=86400, max_scope_chars=512)
    options.update(overrides)
    return transport.authenticate_toast(**options)


def _mock(monkeypatch, *, status=200, body=None, encoding="identity",
          addresses=("93.184.216.34",)):
    if body is None:
        body = json.dumps({"status": "SUCCESS", "token": {
            "tokenType": "Bearer", "accessToken": "synthetic.token.signature",
            "expiresIn": 3600, "scope": None}}).encode()
    records = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP,
                "", (ip, 443)) for ip in addresses]
    resolver = Mock(return_value=records)
    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    response = Mock(status=status)
    response.getheaders.return_value = []
    response.getheader.return_value = encoding
    response.read.return_value = body
    connection = Mock()
    connection.getresponse.return_value = response
    factory = Mock(return_value=connection)
    monkeypatch.setattr(transport, "_PinnedHTTPSConnection", factory)
    return resolver, factory, connection, response


def test_login_one_pinned_post_and_no_scope_header(monkeypatch):
    resolver, factory, conn, response = _mock(monkeypatch)
    token = _login()
    assert token.access_token == "synthetic.token.signature"
    assert token.expires_in == 3600
    resolver.assert_called_once()
    factory.assert_called_once_with("api.example.com", "93.184.216.34", 3)
    conn.request.assert_called_once()
    args, kwargs = conn.request.call_args
    assert args == ("POST", AUTH_PATH)
    assert kwargs["headers"] == {
        "Accept": "application/json", "Accept-Encoding": "identity",
        "Content-Type": "application/json",
    }
    assert json.loads(kwargs["body"]) == {
        "clientId": "synthetic-id", "clientSecret": "synthetic-secret",
        "userAccessType": "TOAST_MACHINE_CLIENT",
    }
    response.read.assert_called_once_with(4097)
    conn.close.assert_called_once()


@pytest.mark.parametrize("status", [301, 302, 307, 308, 401, 403, 429, 500, 503])
def test_no_redirect_or_retry_on_login_failure(monkeypatch, status):
    _, _, conn, response = _mock(monkeypatch, status=status)
    if status == 429:
        response.getheaders.return_value = [("Retry-After", "12")]
    with pytest.raises(transport.RestTransportError) as exc:
        _login()
    if status == 429:
        assert exc.value.retry_after_seconds == 12
    conn.request.assert_called_once()
    response.read.assert_not_called()
    conn.close.assert_called_once()


def test_reject_private_dns_before_credentials_sent(monkeypatch):
    _, factory, _, _ = _mock(monkeypatch,
                             addresses=("93.184.216.34", "10.0.0.1"))
    with pytest.raises(transport.RestTransportError, match="Non-public"):
        _login()
    factory.assert_not_called()


@pytest.mark.parametrize("options", [
    {"origin": "http://api.example.com"},
    {"origin": "https://other.example.com"},
    {"origin": "https://api.example.com/other"},
    {"client_secret": "secret\r\n"},
    {"max_request_bytes": 1},
    {"timeout": 0}, {"timeout": True},
    {"max_response_bytes": 0}, {"max_token_chars": 0},
    {"max_expires_seconds": True}, {"max_scope_chars": -1},
])
def test_invalid_policy_before_network(options):
    with pytest.raises(ValueError):
        _login(**options)


@pytest.mark.parametrize("options", [
    {"body": b"x" * 4097}, {"encoding": "gzip"},
])
def test_response_resource_limits(monkeypatch, options):
    _, _, conn, _ = _mock(monkeypatch, **options)
    with pytest.raises(transport.RestTransportError):
        _login()
    conn.request.assert_called_once()
    conn.close.assert_called_once()


def test_invalid_response_sanitized_and_connection_closed(monkeypatch):
    _, _, conn, _ = _mock(monkeypatch, body=b'{"secret":"do-not-disclose"}')
    with pytest.raises(ValueError) as exc:
        _login()
    assert "do-not-disclose" not in str(exc.value)
    conn.close.assert_called_once()


def test_ambiguous_transport_failure_not_retried(monkeypatch):
    _, _, conn, _ = _mock(monkeypatch)
    conn.request.side_effect = OSError("synthetic-secret")
    with pytest.raises(transport.RestTransportError) as exc:
        _login()
    assert "synthetic-secret" not in str(exc.value)
    conn.request.assert_called_once()
    conn.close.assert_called_once()


def test_private_exchange_rejects_arbitrary_post():
    with pytest.raises(ValueError, match="Unsupported"):
        transport._exchange("POST", "api.example.com", "/orders", {},
                            timeout=3, max_response_bytes=4096,
                            max_link_bytes=None, request_body=b"{}")
