"""Strict offline validation of Toast Orders pagination metadata.

The caller must authorize the restaurant, connection and token, and enforce
resource and quota policy before supplying a transport. No remote URL is
followed. This module deliberately accepts a narrow Link syntax and exact
decoded filters; unrecognized provider variants fail closed.
"""
import re
from urllib.parse import parse_qsl, urlsplit

from .rest_request_policy import build_rest_url
from .toast_orders import ORDERS_PATH, collect_toast_orders


_LINK = re.compile(
    r' *<([^<>\s]+)> *; *rel *= *(?:"(next|prev|previous|first|last)"|(next|prev|previous|first|last)) *',
    re.ASCII,
)
_PAGE = re.compile(r"[1-9][0-9]{0,17}", re.ASCII)
_BAD_PERCENT = re.compile(r"%(?![0-9a-fA-F]{2})")


def _target_page(target, *, canonical_url, allowed_hosts, query):
    try:
        if (not target.isascii() or "\\" in target or "#" in target
                or _BAD_PERCENT.search(target)
                or any(ord(c) < 33 or ord(c) > 126 for c in target)):
            raise ValueError
        parts = urlsplit(target)
        if parts.scheme or parts.netloc:
            if not parts.scheme or not parts.netloc:
                raise ValueError
            actual = build_rest_url(
                parts.scheme + "://" + parts.netloc,
                parts.path, allowed_hosts=allowed_hosts,
            )
            if actual != canonical_url:
                raise ValueError
        elif not target.startswith("/") or target.startswith("//"):
            raise ValueError
        if parts.path != ORDERS_PATH or parts.fragment:
            raise ValueError
        pairs = parse_qsl(parts.query, keep_blank_values=True,
                          strict_parsing=True, errors="strict",
                          max_num_fields=len(query))
        values = dict(pairs)
        if len(values) != len(pairs) or set(values) != set(query):
            raise ValueError
        if any(values[k] != str(v) for k, v in query.items() if k != "page"):
            raise ValueError
        if _PAGE.fullmatch(values["page"]) is None:
            raise ValueError
        return int(values["page"])
    except (ValueError, UnicodeError, OverflowError):
        raise ValueError("Invalid Toast pagination target") from None


def toast_has_next(links, *, origin, allowed_hosts, query, max_link_bytes):
    """Accept only unambiguous, same-scope numbered pagination links."""
    canonical_url = build_rest_url(origin, ORDERS_PATH, allowed_hosts=allowed_hosts)
    if (not isinstance(query, dict)
            or set(query) != {"startDate", "endDate", "page", "pageSize"}
            or type(query["page"]) is not int or query["page"] < 1
            or type(query["pageSize"]) is not int or not 1 <= query["pageSize"] <= 100
            or not isinstance(query["startDate"], str)
            or not isinstance(query["endDate"], str)
            or type(max_link_bytes) is not int or max_link_bytes < 1
            or not isinstance(links, tuple)):
        raise ValueError("Invalid Toast pagination context")
    current = query["page"]
    total = 0
    relations = {}
    for value in links:
        if (not isinstance(value, str) or not value
                or any(ord(c) < 32 or ord(c) > 126 for c in value)):
            raise ValueError("Invalid Toast Link metadata")
        total += len(value) + 1
        if total > max_link_bytes:
            raise ValueError("Toast Link metadata limit exceeded")
        offset = 0
        while True:
            match = _LINK.match(value, offset)
            if match is None:
                raise ValueError("Invalid Toast Link syntax")
            relation = match.group(2) or match.group(3)
            if relation == "previous":
                relation = "prev"
            if relation in relations:
                raise ValueError("Duplicate Toast pagination relation")
            page = _target_page(match.group(1), canonical_url=canonical_url,
                                allowed_hosts=allowed_hosts, query=query)
            if ((relation == "next" and page != current + 1)
                    or (relation == "prev" and page != current - 1)
                    or (relation == "first" and page != 1)
                    or (relation == "last" and page < current)):
                raise ValueError("Invalid Toast pagination sequence")
            relations[relation] = page
            offset = match.end()
            if offset == len(value):
                break
            if value[offset] != ",":
                raise ValueError("Invalid Toast Link separator")
            offset += 1
    if "last" in relations:
        if ("next" in relations) != (relations["last"] > current):
            raise ValueError("Inconsistent Toast pagination metadata")
    return "next" in relations


def collect_scoped_toast_orders(get_response, *, origin, allowed_hosts,
                                bearer_token, timeout, max_response_bytes,
                                max_link_bytes, restaurant_guid, start, end,
                                page_size, max_pages, max_window):
    """Compose the existing collector with an injected GET response transport.

    No default network transport is supplied. This is not an authorization,
    distributed quota, retry, or total-deadline implementation.
    """
    build_rest_url(origin, ORDERS_PATH, allowed_hosts=allowed_hosts)
    if not isinstance(bearer_token, str) or not bearer_token:
        raise ValueError("Toast bearer credential required")
    if type(max_link_bytes) is not int or max_link_bytes < 1:
        raise ValueError("Invalid REST Link limit")

    def fetch(path, headers, query):
        body, links = get_response(
            origin, path, allowed_hosts=allowed_hosts, timeout=timeout,
            max_response_bytes=max_response_bytes, max_link_bytes=max_link_bytes,
            bearer_token=bearer_token, query=dict(query),
            scope_headers=dict(headers),
        )
        return body, toast_has_next(
            links, origin=origin, allowed_hosts=allowed_hosts,
            query=query, max_link_bytes=max_link_bytes,
        )

    return collect_toast_orders(
        fetch, restaurant_guid=restaurant_guid, start=start, end=end,
        page_size=page_size, max_pages=max_pages, max_window=max_window,
    )
