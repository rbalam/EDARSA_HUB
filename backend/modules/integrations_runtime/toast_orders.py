"""Offline contract for Toast Orders API incremental reads.

The injected fetch callback is responsible for authorized transport, scope,
response size, and validation of the pagination Link header. This module
does not acquire tokens, contact Toast, interpret URLs or persist orders.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from uuid import UUID

from .rest_pagination import collect_pages


ORDERS_PATH = "/orders/v2/ordersBulk"
_EARLIEST = datetime(2015, 12, 1, tzinfo=timezone.utc)
# Conservative upper bound within the provider's one-month historical limit.
_MAX_WINDOW = timedelta(days=28)


def _restaurant_guid(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        value,
    ):
        raise ValueError("Invalid Toast restaurant GUID")
    guid = UUID(value)
    if guid.int == 0:
        raise ValueError("Invalid Toast restaurant GUID")
    return str(guid)


def _utc(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Toast dates must be timezone-aware")
    try:
        result = value.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise ValueError("Invalid Toast date") from None
    if result.microsecond % 1000:
        raise ValueError("Toast date precision exceeds milliseconds")
    return result


def _wire_date(value):
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _invalid_constant(_):
    raise ValueError("Invalid JSON constant")


def collect_toast_orders(fetch, *, restaurant_guid, start, end, page_size,
                         max_pages, max_window):
    """Return raw order objects for an inclusive/exclusive modification window.

    fetch(path, headers, query) returns (response_bytes, has_next: bool).
    has_next must be derived by the caller from validated pagination metadata,
    not from the number of rows. A continuation is rebuilt locally; no remote
    URL is followed. Location authorization remains the caller's obligation.
    """
    guid = _restaurant_guid(restaurant_guid)
    if type(page_size) is not int or not 1 <= page_size <= 100:
        raise ValueError("Invalid Toast page size")
    if not isinstance(max_window, timedelta) or not timedelta(0) < max_window <= _MAX_WINDOW:
        raise ValueError("Invalid Toast window limit")
    start, end = _utc(start), _utc(end)
    if not _EARLIEST < start < end or end - start > max_window:
        raise ValueError("Invalid Toast modification window")

    def fetch_normalized(cursor):
        page = 1 if cursor is None else int(cursor)
        body, has_next = fetch(
            ORDERS_PATH,
            {"Toast-Restaurant-External-ID": guid},
            {"startDate": _wire_date(start), "endDate": _wire_date(end),
             "page": page, "pageSize": page_size},
        )
        if type(body) is not bytes or type(has_next) is not bool:
            raise ValueError("Invalid Toast response contract")
        try:
            rows = json.loads(body, object_pairs_hook=_unique_object,
                              parse_constant=_invalid_constant)
        except (ValueError, UnicodeError, RecursionError):
            raise ValueError("Invalid Toast JSON response") from None
        if not isinstance(rows, list) or len(rows) > page_size:
            raise ValueError("Invalid Toast orders array")
        if has_next and not rows:
            raise ValueError("Empty Toast page with continuation")
        return {"items": rows, "next_cursor": str(page + 1) if has_next else None}

    return collect_pages(fetch_normalized, max_pages=max_pages)
