"""Request-scoped SQL read session helper for FINANZAS_CXP.

Allows read-only endpoints to reuse a single EDARSAHUB SQL connection and
prefetch canonical OBJECT_ID table-existence checks in one round-trip,
without touching core/sql_first/db.py or breaking monkeypatched unit tests.
"""

from __future__ import annotations

from contextlib import contextmanager
import contextvars
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from core.sql_first.db import sql_connection

_ACTIVE_CONN: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "finanzas_cxp_shared_read_conn",
    default=None,
)
_ACTIVE_TABLE_CACHE: contextvars.ContextVar[Optional[Dict[str, bool]]] = (
    contextvars.ContextVar("finanzas_cxp_table_exists_cache", default=None)
)

_TABLE_EXISTS_SQL = "SELECT CASE WHEN OBJECT_ID(%s, 'U') IS NOT NULL THEN 1 ELSE 0 END AS ok"


def _exec_on_conn(conn: Any, sql: str, params: Any = None) -> List[Dict[str, Any]]:
    cur = conn.cursor()
    try:
        cur.execute(sql, params if params is not None else ())
        if not cur.description:
            return []
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        close_fn = getattr(cur, "close", None)
        if callable(close_fn):
            close_fn()


def _prefetch_tables_on_conn(
    conn: Any,
    table_names: Sequence[str],
    existing: Optional[Dict[str, bool]] = None,
) -> Dict[str, bool]:
    cache = dict(existing or {})
    missing = [t for t in dict.fromkeys(table_names) if t not in cache]
    if not missing:
        return cache
    exprs = [
        f"CASE WHEN OBJECT_ID(%s, 'U') IS NOT NULL THEN 1 ELSE 0 END AS t{idx}"
        for idx in range(len(missing))
    ]
    rows = _exec_on_conn(conn, "SELECT " + ", ".join(exprs), tuple(missing))
    row = rows[0] if rows else {}
    for idx, name in enumerate(missing):
        cache[name] = bool(row.get(f"t{idx}"))
    return cache


@contextmanager
def shared_read_connection(
    *,
    fetch_fn: Callable[..., Any],
    default_fetch_fn: Callable[..., Any],
    prefetch_tables: Optional[Iterable[str]] = None,
    enabled: bool = True,
):
    """Open one shared read connection (or reuse outer one) when fetch_fn is unpatched."""
    if not enabled or fetch_fn is not default_fetch_fn:
        yield None
        return

    outer_conn = _ACTIVE_CONN.get()
    tables = tuple(prefetch_tables or ())

    if outer_conn is not None:
        tok_cache = None
        if tables:
            merged = _prefetch_tables_on_conn(outer_conn, tables, _ACTIVE_TABLE_CACHE.get())
            tok_cache = _ACTIVE_TABLE_CACHE.set(merged)
        try:
            yield outer_conn
        finally:
            if tok_cache is not None:
                _ACTIVE_TABLE_CACHE.reset(tok_cache)
        return

    with sql_connection() as conn:
        tok_conn = _ACTIVE_CONN.set(conn)
        tok_cache = None
        try:
            if tables:
                cache = _prefetch_tables_on_conn(conn, tables, _ACTIVE_TABLE_CACHE.get())
                tok_cache = _ACTIVE_TABLE_CACHE.set(cache)
            yield conn
        finally:
            if tok_cache is not None:
                _ACTIVE_TABLE_CACHE.reset(tok_cache)
            _ACTIVE_CONN.reset(tok_conn)


def get_prefetched_table_exists(
    table_name: str,
    *,
    fetch_fn: Callable[..., Any],
    default_fetch_fn: Callable[..., Any],
) -> Optional[bool]:
    """Return cached table existence within active request scope, or None if uncached/patched."""
    if fetch_fn is not default_fetch_fn:
        return None
    cache = _ACTIVE_TABLE_CACHE.get()
    if cache is not None and table_name in cache:
        return cache[table_name]
    return None


def query_all(
    sql: str,
    params: Any = None,
    *,
    fetch_fn: Callable[..., Any],
    default_fetch_fn: Callable[..., Any],
) -> List[Dict[str, Any]]:
    """Execute query on active shared connection when unpatched; else delegate to fetch_fn."""
    if (
        fetch_fn is default_fetch_fn
        and params is not None
        and len(params) == 1
        and sql.strip() == _TABLE_EXISTS_SQL
    ):
        cached = get_prefetched_table_exists(
            str(params[0]),
            fetch_fn=fetch_fn,
            default_fetch_fn=default_fetch_fn,
        )
        if cached is not None:
            return [{"ok": 1 if cached else 0}]

    conn = _ACTIVE_CONN.get()
    if conn is not None and fetch_fn is default_fetch_fn:
        return _exec_on_conn(conn, sql, params)
    if params is None:
        return fetch_fn(sql)
    return fetch_fn(sql, params)
