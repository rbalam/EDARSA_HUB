"""Bounded HTTPS GET transport for authorized external synchronization.

Caller supplies canonical connection settings, an already resolved secret
and resource limits. No secret storage, proxy, redirect or retry is provided.
DNS resolution uses the system resolver; timeout bounds socket operations,
not total elapsed time or DNS resolution.
"""
import http.client
import ipaddress
import math
import re
import socket
import ssl
from urllib.parse import urlencode, urlsplit

from .rest_request_policy import build_rest_url, require_non_redirect


class RestTransportError(RuntimeError):
    """Sanitized failure; never includes request URL or credentials."""


class RestHTTPError(RestTransportError):
    def __init__(self, status_code):
        self.status_code = status_code
        super().__init__("REST HTTP status " + str(status_code))


def _public_address(host):
    records = socket.getaddrinfo(
        host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
    )
    addresses = []
    for family, _, _, _, sockaddr in records:
        if family not in (socket.AF_INET, socket.AF_INET6) or "%" in sockaddr[0]:
            raise RestTransportError("Invalid DNS result")
        address = ipaddress.ip_address(sockaddr[0])
        if (
            not address.is_global
            or address.is_multicast
            or address.is_reserved
            or address.is_loopback
            or address.is_link_local
            or getattr(address, "ipv4_mapped", None) is not None
            or getattr(address, "sixtofour", None) is not None
            or getattr(address, "teredo", None) is not None
        ):
            raise RestTransportError("Non-public DNS result")
        if family == socket.AF_INET6 and sockaddr[3] != 0:
            raise RestTransportError("Scoped DNS result")
        addresses.append(str(address))
    if not addresses:
        raise RestTransportError("Empty DNS result")
    return addresses[0]


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, address, timeout):
        super().__init__(host, port=443, timeout=timeout,
                         context=ssl.create_default_context())
        self._address = address

    def connect(self):
        # Numeric IP only: no second hostname resolution or proxy tunnel.
        raw = socket.create_connection((self._address, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def get_rest_bytes(origin, path, *, allowed_hosts, timeout, max_response_bytes,
                   bearer_token=None, query=None):
    """Execute one GET, returning bytes only for a bounded 2xx response.

    The allowlist must come from trusted configuration. Authentication is
    optional, via a caller-supplied bearer token; no token acquisition occurs.
    """
    if (
        type(timeout) not in (int, float)
        or not math.isfinite(timeout) or timeout <= 0
        or type(max_response_bytes) is not int or max_response_bytes < 1
    ):
        raise ValueError("Invalid REST resource limits")
    if bearer_token is not None and (
        not isinstance(bearer_token, str)
        or re.fullmatch(r"[A-Za-z0-9._~+/=-]+", bearer_token, re.ASCII) is None
    ):
        raise ValueError("Invalid bearer credential")
    if query is not None and (
        not isinstance(query, dict)
        or any(not isinstance(k, str) or type(v) not in (str, int)
               for k, v in query.items())
    ):
        raise ValueError("Invalid REST query")
    url = build_rest_url(origin, path, allowed_hosts=allowed_hosts)
    host = urlsplit(url).hostname
    target = path
    if query:
        target += "?" + urlencode(query)
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if bearer_token is not None:
        headers["Authorization"] = "Bearer " + bearer_token
    connection = None
    try:
        address = _public_address(host)
        connection = _PinnedHTTPSConnection(host, address, timeout)
        connection.request("GET", target, headers=headers)
        response = connection.getresponse()
        try:
            require_non_redirect(response.status)
        except ValueError:
            raise RestTransportError("REST redirect or invalid status") from None
        if not 200 <= response.status < 300:
            raise RestHTTPError(response.status)
        if response.getheader("Content-Encoding", "identity").lower() != "identity":
            raise RestTransportError("Unsupported REST content encoding")
        body = response.read(max_response_bytes + 1)
        if len(body) > max_response_bytes:
            raise RestTransportError("REST response limit exceeded")
        return body
    except (OSError, http.client.HTTPException, ValueError, OverflowError):
        raise RestTransportError("REST connection or protocol failure") from None
    finally:
        if connection is not None:
            connection.close()
