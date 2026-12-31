"""Conexión de sólo lectura sobre API_LOCAL con la interfaz DB-API que usan los extractores POS."""
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from modules.integrations_runtime.api_local_sync import execute_api_local_readonly

_DATE_LITERAL = re.compile(r"'(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}:\d{2}))?'")
_ISO_VALUE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?$")
_SINGLE_COLUMN = re.compile(r"^\s*SELECT\s+(?:TOP\s+\d+\s+)?(?P<col>[^,]+?)\s+FROM\s", re.IGNORECASE | re.DOTALL)


def _quote(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    if isinstance(value, datetime):
        return f"'{value.strftime('%Y-%m-%dT%H:%M:%S')}'"
    if isinstance(value, date):
        return f"'{value.isoformat()}T00:00:00'"
    return "N'" + str(value).replace("'", "''") + "'"


def bind_params(sql: str, params: Any = None) -> str:
    """Sustituye marcadores %s al estilo pymssql y deja las fechas en ISO 8601 (independiente del idioma)."""
    if params is not None:
        values = list(params) if isinstance(params, (list, tuple)) else [params]
        parts = sql.split("%s")
        if len(parts) - 1 != len(values):
            raise ValueError("API_LOCAL_PARAMS_MISMATCH")
        sql = parts[0] + "".join(_quote(v) + part for v, part in zip(values, parts[1:]))
    return _DATE_LITERAL.sub(lambda m: f"'{m.group(1)}T{m.group(2) or '00:00:00'}'", sql)


_CTE_HEAD = re.compile(r"\s*,?\s*(\w+)\s+AS\s*\(", re.IGNORECASE)
_SQL_KEYWORDS = {"WHERE", "LEFT", "RIGHT", "INNER", "FULL", "CROSS", "OUTER", "JOIN", "ON", "GROUP", "ORDER", "WITH", "UNION"}


def _closing_paren(sql: str, start: int) -> int:
    depth, i = 0, start
    while i < len(sql):
        ch = sql[i]
        if ch == "'":
            i = sql.index("'", i + 1)
            while sql.startswith("''", i):
                i = sql.index("'", i + 2)
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ValueError("API_LOCAL_CTE_UNBALANCED")


def inline_ctes(sql: str) -> str:
    """API_LOCAL sólo acepta consultas que inician con SELECT: convierte CTE no recursivas en subconsultas."""
    text = sql.strip()
    if not re.match(r"WITH\s", text, re.IGNORECASE):
        return sql
    pos, ctes = 4, []
    while True:
        head = _CTE_HEAD.match(text, pos)
        if not head:
            break
        end = _closing_paren(text, head.end() - 1)
        ctes.append((head.group(1), text[head.end():end].strip()))
        pos = end + 1
    if not ctes:
        raise ValueError("API_LOCAL_CTE_UNSUPPORTED")
    main = text[pos:]
    for index, (name, body) in enumerate(ctes):
        pattern = re.compile(rf"\b(FROM|JOIN)\s+{name}\b(\s+(?:AS\s+)?(\w+))?", re.IGNORECASE)

        def repl(m, body=body, name=name):
            alias = m.group(3)
            if alias and alias.upper() not in _SQL_KEYWORDS:
                return f"{m.group(1)} ({body}) {alias}"
            return f"{m.group(1)} ({body}) {name}" + (m.group(2) or "")

        later = [(n, pattern.sub(repl, b)) for n, b in ctes[index + 1:]]
        ctes[index + 1:] = later
        main = pattern.sub(repl, main)
    return main.strip()


def _single_column_name(sql: str) -> str | None:
    match = _SINGLE_COLUMN.match(sql)
    if not match:
        return None
    col = match.group("col").strip()
    alias = re.search(r"\s+AS\s+\[?(\w+)\]?$", col, re.IGNORECASE)
    return alias.group(1) if alias else col.split(".")[-1].strip("[]")


def _convert(value: Any) -> Any:
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, str) and _ISO_VALUE.match(value):
        return datetime.fromisoformat(value)
    return value


class ApiLocalReadonlyCursor:
    def __init__(self, config, as_dict: bool, timeout: int):
        self._config = config
        self._as_dict = as_dict
        self._timeout = timeout
        self._rows: list[dict[str, Any]] = []
        self.description = None
        self.rowcount = -1

    def execute(self, sql: str, params: Any = None) -> None:
        query = inline_ctes(bind_params(sql, params))
        rows = execute_api_local_readonly(
            self._config, query, timeout_seconds=self._timeout, scalar_column=_single_column_name(query)
        )
        self._rows = [{k: _convert(v) for k, v in row.items()} for row in rows]
        self.description = [(k, None, None, None, None, None, None) for k in (self._rows[0] if self._rows else {})]
        self.rowcount = len(self._rows)

    def _shape(self, row: dict[str, Any]):
        return dict(row) if self._as_dict else tuple(row.values())

    def fetchall(self) -> list:
        rows, self._rows = self._rows, []
        return [self._shape(r) for r in rows]

    def fetchone(self):
        return self._shape(self._rows.pop(0)) if self._rows else None

    def close(self) -> None:
        self._rows = []


class ApiLocalReadonlyConnection:
    def __init__(self, config, *, as_dict: bool = True, timeout: int = 240):
        self._config = config
        self._as_dict = as_dict
        self._timeout = min(int(timeout), 300)

    def cursor(self, as_dict: bool | None = None) -> ApiLocalReadonlyCursor:
        return ApiLocalReadonlyCursor(self._config, self._as_dict if as_dict is None else as_dict, self._timeout)

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None
