"""Bounded HTTPS transport for authorized reads and Toast machine login.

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
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from .rest_request_policy import build_rest_url, require_non_redirect
from .toast_auth import AUTH_PATH, build_toast_login, parse_toast_authentication


class RestTransportError(RuntimeError):
    """Sanitized failure; never includes request URL or credentials."""


class RestHTTPError(RestTransportError):
    def __init__(self, status_code, *, retry_after_seconds=None):
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        super().__init__("REST HTTP status " + str(status_code))


def _retry_after_seconds(response):
    values = [value for name, value in response.getheaders()
              if name.lower() == "retry-after"]
    if not values:
        return None
    if len(values) != 1:
        raise RestTransportError("Invalid REST Retry-After")
    value = values[0].strip()
    if not value or len(value) > 128 or not value.isascii():
        raise RestTransportError("Invalid REST Retry-After")
    if re.fullmatch(r"[0-9]+", value, re.ASCII):
        return int(value)
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        if date.utcoffset().total_seconds() != 0:
            raise ValueError("Invalid HTTP date timezone")
        return max(0.0, date.timestamp() - time.time())
    except (ValueError, TypeError, OverflowError, OSError):
        raise RestTransportError("Invalid REST Retry-After") from None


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
                   bearer_token=None, query=None, api_key=None):
    """Preserve the original bytes-only interface for bounded GET reads."""
    body, _ = _get_rest(
        origin, path, allowed_hosts=allowed_hosts, timeout=timeout,
        max_response_bytes=max_response_bytes, bearer_token=bearer_token,
        query=query, scope_headers=None, max_link_bytes=None, api_key=api_key,
    )
    return body


def get_rest_response(origin, path, *, allowed_hosts, timeout, max_response_bytes,
                      bearer_token=None, query=None, scope_headers=None,
                      max_link_bytes):
    """Return (body, link_headers) for an authorized synchronization GET.

    Only the supported restaurant scope header can be added. The caller must
    authorize the connection, token and location before invocation. Link values
    are untrusted metadata: never follow them as URLs without validation.
    """
    if type(max_link_bytes) is not int or max_link_bytes < 1:
        raise ValueError("Invalid REST Link limit")
    return _get_rest(
        origin, path, allowed_hosts=allowed_hosts, timeout=timeout,
        max_response_bytes=max_response_bytes, bearer_token=bearer_token,
        query=query, scope_headers=scope_headers, max_link_bytes=max_link_bytes,
        api_key=None,
    )


def _scope_headers(scope_headers):
    if scope_headers is None:
        return {}
    if not isinstance(scope_headers, dict):
        raise ValueError("Invalid REST scope headers")
    result = {}
    for name, value in scope_headers.items():
        if (not isinstance(name, str)
                or name.lower() != "toast-restaurant-external-id"
                or result or not isinstance(value, str)
                or re.fullmatch(
                    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
                    value, re.ASCII,
                ) is None
                or UUID(value).int == 0):
            raise ValueError("Invalid REST scope header")
        result["Toast-Restaurant-External-ID"] = str(UUID(value))
    return result


def _bounded_link_headers(response, max_link_bytes):
    if max_link_bytes is None:
        return ()
    values = []
    total = 0
    for name, value in response.getheaders():
        if name.lower() != "link":
            continue
        if (not isinstance(value, str) or not value
                or any(ord(c) < 32 or ord(c) > 126 for c in value)):
            raise RestTransportError("Invalid REST Link metadata")
        total += len(value) + 1
        if total > max_link_bytes:
            raise RestTransportError("REST Link metadata limit exceeded")
        values.append(value)
    return tuple(values)


def _get_rest(origin, path, *, allowed_hosts, timeout, max_response_bytes,
              bearer_token, query, scope_headers, max_link_bytes, api_key):
    """Shared GET transport; preserve security and response resource limits."""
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
    if api_key is not None and (
        not isinstance(api_key, str) or not 1 <= len(api_key) <= 4096
        or not api_key.isascii()
        or any(ord(ch) < 33 or ord(ch) > 126 for ch in api_key)
    ):
        raise ValueError("Invalid API key")
    url = build_rest_url(origin, path, allowed_hosts=allowed_hosts)
    host = urlsplit(url).hostname
    target = path
    if query:
        target += "?" + urlencode(query)
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    headers.update(_scope_headers(scope_headers))
    if api_key is not None:
        headers["X-API-Key"] = api_key
    if bearer_token is not None:
        headers["Authorization"] = "Bearer " + bearer_token
    return _exchange("GET", host, target, headers, timeout=timeout,
                     max_response_bytes=max_response_bytes,
                     max_link_bytes=max_link_bytes)


def authenticate_toast(origin, *, allowed_hosts, client_id, client_secret,
                       timeout, max_credential_chars, max_request_bytes,
                       max_response_bytes, max_token_chars,
                       max_expires_seconds, max_scope_chars):
    """Perform one bounded machine login on an already authorized connection.

    Caller owns credential resolution, environment policy, authorization,
    quota admission and token lifetime accounting. Never automatically retry
    login, even on ambiguous transport failure. No persistence or logging.
    """
    if (type(timeout) not in (int, float) or not math.isfinite(timeout)
            or timeout <= 0
            or any(type(limit) is not int or limit <= 0 for limit in (
                max_response_bytes, max_token_chars, max_expires_seconds,
                max_scope_chars))):
        raise ValueError("Invalid Toast authentication resource limits")
    url, payload = build_toast_login(
        origin, allowed_hosts=allowed_hosts, client_id=client_id,
        client_secret=client_secret, max_credential_chars=max_credential_chars,
        max_request_bytes=max_request_bytes,
    )
    response_body, _ = _exchange(
        "POST", urlsplit(url).hostname, AUTH_PATH,
        {"Accept": "application/json", "Accept-Encoding": "identity",
         "Content-Type": "application/json"},
        timeout=timeout, max_response_bytes=max_response_bytes,
        max_link_bytes=None, request_body=payload,
    )
    return parse_toast_authentication(
        response_body, max_response_bytes=max_response_bytes,
        max_token_chars=max_token_chars, max_expires_seconds=max_expires_seconds,
        max_scope_chars=max_scope_chars,
    )


def _exchange(method, host, target, headers, *, timeout, max_response_bytes,
              max_link_bytes, request_body=None):
    """Private shared HTTPS exchange; only GET or the fixed Toast login."""
    if not ((method == "GET" and request_body is None)
            or (method == "POST" and target == AUTH_PATH
                and type(request_body) is bytes)):
        raise ValueError("Unsupported REST exchange")
    connection = None
    try:
        address = _public_address(host)
        connection = _PinnedHTTPSConnection(host, address, timeout)
        if method == "GET":
            connection.request("GET", target, headers=headers)
        else:
            connection.request("POST", target, body=request_body, headers=headers)
        response = connection.getresponse()
        try:
            require_non_redirect(response.status)
        except ValueError:
            raise RestTransportError("REST redirect or invalid status") from None
        if not 200 <= response.status < 300:
            raise RestHTTPError(
                response.status, retry_after_seconds=_retry_after_seconds(response)
            )
        if response.getheader("Content-Encoding", "identity").lower() != "identity":
            raise RestTransportError("Unsupported REST content encoding")
        links = _bounded_link_headers(response, max_link_bytes)
        body = response.read(max_response_bytes + 1)
        if len(body) > max_response_bytes:
            raise RestTransportError("REST response limit exceeded")
        return body, links
    except (OSError, http.client.HTTPException, ValueError, OverflowError):
        raise RestTransportError("REST connection or protocol failure") from None
    finally:
        if connection is not None:
            connection.close()
