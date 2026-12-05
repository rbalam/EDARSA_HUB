import socket
import ssl
from unittest.mock import Mock

import pytest

from modules.integrations_runtime import rest_transport as transport


def _records(*addresses):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443))
            for ip in addresses]


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected network operation")
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


def _get(**overrides):
    options = dict(allowed_hosts={"api.example.com"}, timeout=3,
                   max_response_bytes=8)
    options.update(overrides)
    return transport.get_rest_bytes("https://api.example.com", "/orders", **options)


def _mock_transport(monkeypatch, *, addresses=("93.184.216.34",), status=200,
                    body=b"{}", encoding="identity"):
    resolver = Mock(return_value=_records(*addresses))
    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    response = Mock(status=status)
    response.getheader.return_value = encoding
    response.getheaders.return_value = []
    response.read.return_value = body
    connection = Mock()
    connection.getresponse.return_value = response
    factory = Mock(return_value=connection)
    monkeypatch.setattr(transport, "_PinnedHTTPSConnection", factory)
    return resolver, factory, connection, response


def test_get_uses_one_resolution_and_pinned_address(monkeypatch):
    resolver, factory, connection, response = _mock_transport(monkeypatch)
    assert _get(bearer_token="test-token", query={"cursor": "a&b"}) == b"{}"
    resolver.assert_called_once()
    factory.assert_called_once_with("api.example.com", "93.184.216.34", 3)
    connection.request.assert_called_once_with(
        "GET", "/orders?cursor=a%26b",
        headers={"Accept": "application/json", "Accept-Encoding": "identity",
                 "Authorization": "Bearer test-token"},
    )
    response.read.assert_called_once_with(9)
    connection.close.assert_called_once()


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.1", "169.254.169.254",
                                 "100.64.0.1", "224.0.0.1", "0.0.0.0"])
def test_reject_mixed_public_and_nonpublic_dns(monkeypatch, ip):
    _, factory, _, _ = _mock_transport(
        monkeypatch, addresses=("93.184.216.34", ip))
    with pytest.raises(transport.RestTransportError, match="Non-public"):
        _get()
    factory.assert_not_called()


@pytest.mark.parametrize("ip", ["::1", "::ffff:127.0.0.1", "fe80::1", "ff02::1"])
def test_reject_nonpublic_ipv6(monkeypatch, ip):
    monkeypatch.setattr(socket, "getaddrinfo", Mock(return_value=[
        (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443, 0, 0))
    ]))
    with pytest.raises(transport.RestTransportError):
        _get()


def test_pinned_connection_preserves_tls_hostname(monkeypatch):
    raw = Mock()
    connect = Mock(return_value=raw)
    monkeypatch.setattr(socket, "create_connection", connect)
    conn = transport._PinnedHTTPSConnection("api.example.com", "93.184.216.34", 3)
    assert conn._context.check_hostname
    assert conn._context.verify_mode == ssl.CERT_REQUIRED
    context = Mock()
    conn._context = context
    conn.connect()
    connect.assert_called_once_with(("93.184.216.34", 443), 3)
    context.wrap_socket.assert_called_once_with(raw, server_hostname="api.example.com")
    assert conn.sock is context.wrap_socket.return_value


def test_tls_failure_closes_socket(monkeypatch):
    raw = Mock()
    monkeypatch.setattr(socket, "create_connection", Mock(return_value=raw))
    conn = transport._PinnedHTTPSConnection("api.example.com", "93.184.216.34", 3)
    conn._context = Mock()
    conn._context.wrap_socket.side_effect = ssl.SSLError("certificate failure")
    with pytest.raises(ssl.SSLError):
        conn.connect()
    raw.close.assert_called_once()


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_never_follows_redirect(monkeypatch, status):
    _, _, connection, response = _mock_transport(monkeypatch, status=status)
    with pytest.raises(transport.RestTransportError, match="redirect"):
        _get()
    connection.request.assert_called_once()
    response.read.assert_not_called()
    connection.close.assert_called_once()


def test_http_failure_preserves_status_only(monkeypatch):
    _, _, connection, response = _mock_transport(monkeypatch, status=429)
    with pytest.raises(transport.RestHTTPError) as exc:
        _get(bearer_token="test-token")
    assert exc.value.status_code == 429
    assert "test-token" not in str(exc.value)
    response.read.assert_not_called()
    connection.close.assert_called_once()


def test_bounded_response(monkeypatch):
    _, _, connection, response = _mock_transport(monkeypatch, body=b"123456789")
    with pytest.raises(transport.RestTransportError, match="limit"):
        _get()
    response.read.assert_called_once_with(9)
    connection.close.assert_called_once()


def test_reject_compressed_body(monkeypatch):
    _, _, connection, response = _mock_transport(monkeypatch, encoding="gzip")
    with pytest.raises(transport.RestTransportError, match="encoding"):
        _get()
    response.read.assert_not_called()
    connection.close.assert_called_once()


def test_sanitized_connection_error(monkeypatch):
    _, _, connection, _ = _mock_transport(monkeypatch)
    connection.request.side_effect = OSError("test-token")
    with pytest.raises(transport.RestTransportError) as exc:
        _get(bearer_token="test-token")
    assert "test-token" not in str(exc.value)
    connection.close.assert_called_once()


@pytest.mark.parametrize("options", [
    {"timeout": 0}, {"timeout": float("inf")}, {"max_response_bytes": 0},
    {"bearer_token": "bad\r\nheader"}, {"allowed_hosts": set()},
    {"query": {"x": ["invalid"]}},
])
def test_invalid_inputs_fail_before_dns(options):
    with pytest.raises(ValueError):
        _get(**options)


@pytest.mark.parametrize("value, expected", [
    ("12", 12), ("0", 0), ("Thu, 01 Jan 1970 00:00:30 GMT", 20),
    ("Thu, 01 Jan 1970 00:00:01 GMT", 0),
])
def test_retry_after_seconds_or_http_date(monkeypatch, value, expected):
    _, _, connection, response = _mock_transport(monkeypatch, status=429)
    response.getheaders.return_value = [("rEtRy-AfTeR", value)]
    monkeypatch.setattr(transport.time, "time", lambda: 10)
    with pytest.raises(transport.RestHTTPError) as exc:
        _get()
    assert exc.value.retry_after_seconds == expected
    assert str(exc.value) == "REST HTTP status 429"
    connection.close.assert_called_once()


@pytest.mark.parametrize("values", [
    ["invalid"], ["-1"], ["1.5"], [""], ["1", "2"], ["9" * 129],
])
def test_invalid_retry_after_fails_closed(monkeypatch, values):
    _, _, connection, response = _mock_transport(monkeypatch, status=503)
    response.getheaders.return_value = [("Retry-After", value) for value in values]
    with pytest.raises(transport.RestTransportError, match="Invalid REST Retry-After") as exc:
        _get()
    assert not isinstance(exc.value, transport.RestHTTPError)
    connection.close.assert_called_once()


_GUID = "4622e7a9-b4be-3fef-9220-b3dad273e0b4"


def _get_response(**overrides):
    options = dict(allowed_hosts={"api.example.com"}, timeout=3,
                   max_response_bytes=8, max_link_bytes=1024)
    options.update(overrides)
    return transport.get_rest_response("https://api.example.com", "/orders", **options)


def test_scoped_response_exposes_only_link_metadata(monkeypatch):
    _, _, connection, response = _mock_transport(monkeypatch)
    link = '<https://api.example.com/orders?page=2>; rel="next"'
    response.getheaders.return_value = [
        ("Link", link), ("Set-Cookie", "private"), ("Authorization", "private"),
        ("lInK", '<https://api.example.com/orders?page=1>; rel="prev"'),
    ]
    body, links = _get_response(
        scope_headers={"toast-restaurant-external-id": _GUID.upper()},
        bearer_token="test-token", query={"page": 1},
    )
    assert body == b"{}"
    assert links == (link, '<https://api.example.com/orders?page=1>; rel="prev"')
    connection.request.assert_called_once_with(
        "GET", "/orders?page=1",
        headers={"Accept": "application/json", "Accept-Encoding": "identity",
                 "Toast-Restaurant-External-ID": _GUID,
                 "Authorization": "Bearer test-token"},
    )
    connection.close.assert_called_once()


@pytest.mark.parametrize("headers", [
    {"Host": "other.example.com"},
    {"Authorization": "override"},
    {"Accept-Encoding": "gzip"},
    {"Toast-Restaurant-External-ID": "bad"},
    {"Toast-Restaurant-External-ID": "00000000-0000-0000-0000-000000000000"},
    {"Toast-Restaurant-External-ID": _GUID + "\r\nHost: bad"},
    {"Toast-Restaurant-External-ID": _GUID, "toast-restaurant-external-id": _GUID},
])
def test_scope_rejects_overrides_before_network(headers):
    with pytest.raises(ValueError):
        _get_response(scope_headers=headers)


@pytest.mark.parametrize("values", [
    ["x" * 1024], ["x" * 512, "y" * 512], ["bad\r\n"], [""],
])
def test_link_metadata_fails_closed(monkeypatch, values):
    _, _, connection, response = _mock_transport(monkeypatch)
    response.getheaders.return_value = [("Link", value) for value in values]
    with pytest.raises(transport.RestTransportError, match="Link metadata"):
        _get_response()
    response.read.assert_not_called()
    connection.close.assert_called_once()


def test_original_bytes_interface_ignores_link_metadata(monkeypatch):
    _, _, _, response = _mock_transport(monkeypatch)
    response.getheaders.return_value = [("Link", "bad\r\n")]
    assert _get() == b"{}"


def test_no_link_metadata_returns_empty_tuple(monkeypatch):
    _mock_transport(monkeypatch)
    assert _get_response() == (b"{}", ())


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_invalid_link_limit_before_network(limit):
    with pytest.raises(ValueError):
        _get_response(max_link_bytes=limit)
