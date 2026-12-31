"""Puente de consultas read-only para el Asistente IA de EDARSA HUB.

El modelo nunca recibe acceso directo a SQL ni a URLs arbitrarias. El catálogo
se deriva del OpenAPI vivo de la misma aplicación y solo permite operaciones
GET internas que pasan una política fail-closed. La autorización efectiva la
vuelven a evaluar los endpoints canónicos del backend en cada llamada.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Mapping
from urllib.parse import quote

import httpx
from fastapi.routing import APIRoute
from starlette.routing import Match

MAX_SYSTEM_CALLS = 6
MAX_CATALOG_FOR_PROMPT = 240
MAX_LIST_ITEMS = 500
MAX_DICT_ITEMS = 100
MAX_STRING_CHARS = 4000
MAX_SANITIZE_DEPTH = 7

_SENSITIVE_KEY_MARKERS = (
    "password",
    "passwd",
    "token",
    "api_key",
    "apikey",
    "secret",
    "credential",
    "authorization",
    "cookie",
    "connection_string",
    "connectionstring",
    "private_key",
    "privatekey",
    "access_key",
    "accesskey",
    "refresh_token",
    "refreshtoken",
)

_BLOCKED_PATH_MARKERS = (
    "auth",
    "login",
    "logout",
    "token",
    "secret",
    "credential",
    "config",
    "debug",
    "openapi",
    "docs",
    "sql",
    "query",
    "admin",
    "internal",
    "worker",
)

_MUTATING_PATH_MARKERS = (
    "execute",
    "ejecutar",
    "run",
    "start",
    "stop",
    "restart",
    "delete",
    "create",
    "update",
    "wake",
    "trigger",
    "apply",
    "approve",
    "reject",
    "cancel",
    "import",
    "upload",
    "sync-now",
    "resync",
)


def _normalize_marker(value: Any) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", str(value or "").strip().lower())


def _path_allowed(path: str) -> bool:
    normalized_path = str(path or "").strip()
    if not normalized_path.startswith("/api/"):
        return False

    segments = [
        _normalize_marker(segment)
        for segment in normalized_path.split("/")
        if segment and not segment.startswith("{")
    ]

    if "ia" in segments:
        return False

    for segment in segments:
        if any(marker in segment for marker in _BLOCKED_PATH_MARKERS):
            return False
        if any(marker in segment for marker in _MUTATING_PATH_MARKERS):
            return False

    return True


def _parameter_rows(path_item: Mapping[str, Any], operation: Mapping[str, Any]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    seen = set()

    for raw in list(path_item.get("parameters") or []) + list(operation.get("parameters") or []):
        if not isinstance(raw, Mapping):
            continue

        location = str(raw.get("in") or "").strip().lower()
        name = str(raw.get("name") or "").strip()

        if location not in {"path", "query"} or not name:
            continue

        key = (location, name)
        if key in seen:
            continue
        seen.add(key)

        schema = raw.get("schema") if isinstance(raw.get("schema"), Mapping) else {}
        rows.append(
            {
                "name": name,
                "in": location,
                "required": bool(raw.get("required")),
                "type": str(schema.get("type") or "string"),
                "description": str(raw.get("description") or "")[:240],
            }
        )

    return rows


def build_readonly_catalog(app: Any) -> List[Dict[str, Any]]:
    """Construye catálogo de operaciones GET internas aptas para la IA."""
    schema = app.openapi()
    paths = schema.get("paths") if isinstance(schema, Mapping) else {}
    if not isinstance(paths, Mapping):
        return []

    catalog: List[Dict[str, Any]] = []

    for path, raw_path_item in paths.items():
        if not isinstance(raw_path_item, Mapping) or not _path_allowed(path):
            continue

        operation = raw_path_item.get("get")
        if not isinstance(operation, Mapping):
            continue

        operation_id = str(operation.get("operationId") or "").strip()
        if not operation_id:
            continue

        catalog.append(
            {
                "operation_id": operation_id,
                "path": str(path),
                "summary": str(
                    operation.get("summary")
                    or operation.get("description")
                    or ""
                )[:500],
                "tags": [
                    str(value)[:80]
                    for value in (operation.get("tags") or [])
                    if str(value or "").strip()
                ][:12],
                "parameters": _parameter_rows(raw_path_item, operation),
            }
        )

    return sorted(catalog, key=lambda row: (row["path"], row["operation_id"]))


def _search_words(value: Any) -> set[str]:
    return {
        token
        for token in re.findall(
            r"[a-z0-9_áéíóúñ]{3,}",
            str(value or "").lower(),
        )
    }


def catalog_for_prompt(
    catalog: Iterable[Mapping[str, Any]],
    user_message: str,
    limit: int = MAX_CATALOG_FOR_PROMPT,
    context_text: str = "",
) -> List[Dict[str, Any]]:
    """Prioriza la intención del usuario; la vista solo aporta contexto.

    El contexto visual jamás elimina dominios ni concede/revoca permisos. La
    autorización real se revalida en el endpoint interno al ejecutar la llamada.
    """
    user_words = _search_words(user_message)
    context_words = _search_words(context_text)

    ranked = []
    for row in catalog:
        compact = {
            "operation_id": str(row.get("operation_id") or ""),
            "path": str(row.get("path") or ""),
            "summary": str(row.get("summary") or ""),
            "tags": list(row.get("tags") or []),
            "parameters": list(row.get("parameters") or []),
        }
        parameter_text = " ".join(
            " ".join(
                (
                    str(param.get("name") or ""),
                    str(param.get("description") or ""),
                )
            )
            for param in compact["parameters"]
            if isinstance(param, Mapping)
        )
        haystack = " ".join(
            (
                compact["operation_id"],
                compact["path"],
                compact["summary"],
                " ".join(map(str, compact["tags"])),
                parameter_text,
            )
        ).lower()

        user_score = sum(1 for word in user_words if word in haystack)
        context_score = sum(1 for word in context_words if word in haystack)
        score = (user_score * 100) + context_score
        ranked.append((score, user_score, compact["path"], compact))

    ranked.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return [item[3] for item in ranked[: max(1, int(limit))]]


def _is_sensitive_key(key: Any) -> bool:
    normalized = _normalize_marker(key)
    return any(marker in normalized for marker in _SENSITIVE_KEY_MARKERS)


def sanitize_payload(value: Any, depth: int = 0) -> Any:
    """Elimina secretos y limita el tamaño del contexto entregado al modelo."""
    if depth >= MAX_SANITIZE_DEPTH:
        return "[TRUNCADO]"

    if value is None or isinstance(value, (bool, int, float)):
        return value

    if isinstance(value, str):
        if len(value) > MAX_STRING_CHARS:
            return value[:MAX_STRING_CHARS] + "...[TRUNCADO]"
        return value

    if isinstance(value, Mapping):
        result: Dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= MAX_DICT_ITEMS:
                result["_truncado"] = True
                break
            text_key = str(key)
            if _is_sensitive_key(text_key):
                result[text_key] = "***REDACTED***"
            else:
                result[text_key] = sanitize_payload(item, depth + 1)
        return result

    if isinstance(value, (list, tuple, set)):
        rows = list(value)
        result = [
            sanitize_payload(item, depth + 1)
            for item in rows[:MAX_LIST_ITEMS]
        ]
        if len(rows) > MAX_LIST_ITEMS:
            result.append("[LISTA_TRUNCADA]")
        return result

    return sanitize_payload(str(value), depth + 1)


def _safe_param_value(value: Any, allow_list: bool = False) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if allow_list and isinstance(value, list):
        if all(item is None or isinstance(item, (str, int, float, bool)) for item in value):
            return value[:50]
    raise ValueError("PARAMETRO_NO_SEGURO")


def _safe_path_segment(value: Any) -> str:
    value = _safe_param_value(value)
    if value is None:
        raise ValueError("PARAMETRO_PATH_NO_SEGURO")
    segment = str(value)
    if (
        not segment
        or segment in {".", ".."}
        or "/" in segment
        or "\\" in segment
        or re.search(r"%[0-9a-fA-F]{2}", segment)
        or any(ord(char) < 32 or ord(char) == 127 for char in segment)
    ):
        raise ValueError("PARAMETRO_PATH_NO_SEGURO")
    return quote(segment, safe="")


def _matches_catalog_operation(
    app: Any,
    request: httpx.Request,
    path_template: str,
    operation_id: str,
) -> bool:
    """Verify the first matching ASGI route, not merely the catalog template."""
    url = request.url
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": request.method,
        "scheme": url.scheme,
        "path": url.path,
        "raw_path": url.raw_path.split(b"?", 1)[0],
        "query_string": url.query,
        "headers": [(key.lower(), value) for key, value in request.headers.raw],
        "server": (url.host, url.port),
        "client": ("127.0.0.1", 123),
        "root_path": getattr(app, "root_path", "") or "",
        "app": app,
    }
    try:
        for route in app.routes:
            match, _ = route.matches(scope)
            if match is not Match.FULL:
                continue
            return (
                isinstance(route, APIRoute)
                and route.path_format == path_template
                and (route.operation_id or route.unique_id) == operation_id
                and "GET" in (route.methods or ())
            )
    except Exception:
        return False
    return False


def _operation_map(catalog: Iterable[Mapping[str, Any]]) -> Dict[str, Mapping[str, Any]]:
    result: Dict[str, Mapping[str, Any]] = {}
    for row in catalog:
        operation_id = str(row.get("operation_id") or "").strip()
        if operation_id:
            result[operation_id] = row
    return result


async def execute_catalog_operation(
    app: Any,
    catalog: Iterable[Mapping[str, Any]],
    request_spec: Mapping[str, Any],
    *,
    authorization: str | None = None,
    cookie: str | None = None,
) -> Dict[str, Any]:
    """Ejecuta una operación previamente catalogada contra la misma app ASGI."""
    operation_id = str(request_spec.get("operation_id") or "").strip()
    operation = _operation_map(catalog).get(operation_id)

    if not operation:
        return {
            "operation_id": operation_id,
            "ok": False,
            "error": "OPERACION_NO_AUTORIZADA",
        }

    path_template = str(operation.get("path") or "")
    if not _path_allowed(path_template):
        return {
            "operation_id": operation_id,
            "ok": False,
            "error": "RUTA_NO_AUTORIZADA",
        }

    declared_path = {
        str(row.get("name"))
        for row in operation.get("parameters") or []
        if row.get("in") == "path"
    }
    declared_query = {
        str(row.get("name"))
        for row in operation.get("parameters") or []
        if row.get("in") == "query"
    }

    raw_path_params = request_spec.get("path_params") or {}
    raw_query_params = request_spec.get("query_params") or {}

    if not isinstance(raw_path_params, Mapping) or not isinstance(raw_query_params, Mapping):
        return {
            "operation_id": operation_id,
            "ok": False,
            "error": "PARAMETROS_INVALIDOS",
        }

    if set(map(str, raw_path_params.keys())) - declared_path:
        return {
            "operation_id": operation_id,
            "ok": False,
            "error": "PARAMETRO_PATH_NO_DECLARADO",
        }

    if set(map(str, raw_query_params.keys())) - declared_query:
        return {
            "operation_id": operation_id,
            "ok": False,
            "error": "PARAMETRO_QUERY_NO_DECLARADO",
        }

    rendered_path = path_template
    try:
        for name in declared_path:
            placeholder = "{" + name + "}"
            if placeholder not in rendered_path:
                continue
            if name not in raw_path_params:
                return {
                    "operation_id": operation_id,
                    "ok": False,
                    "error": "PARAMETRO_PATH_REQUERIDO",
                }
            rendered_path = rendered_path.replace(
                placeholder,
                _safe_path_segment(raw_path_params[name]),
            )

        query_params = {
            str(key): _safe_param_value(value, allow_list=True)
            for key, value in raw_query_params.items()
        }
    except ValueError:
        return {
            "operation_id": operation_id,
            "ok": False,
            "error": "PARAMETROS_INVALIDOS",
        }

    if "{" in rendered_path or "}" in rendered_path:
        return {
            "operation_id": operation_id,
            "ok": False,
            "error": "PARAMETRO_PATH_REQUERIDO",
        }

    headers: Dict[str, str] = {}
    if authorization:
        headers["Authorization"] = authorization
    if cookie:
        headers["Cookie"] = cookie

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://edarsahub.internal",
            timeout=20.0,
        ) as client:
            request = client.build_request(
                "GET",
                rendered_path,
                params=query_params,
                headers=headers,
            )
            if not _matches_catalog_operation(
                app, request, path_template, operation_id
            ):
                return {
                    "operation_id": operation_id,
                    "ok": False,
                    "error": "RUTA_NO_COINCIDE_CON_CATALOGO",
                }
            response = await client.get(
                rendered_path,
                params=query_params,
                headers=headers,
            )
    except httpx.TimeoutException:
        return {
            "operation_id": operation_id,
            "ok": False,
            "error": "TIMEOUT",
        }
    except httpx.RequestError:
        return {
            "operation_id": operation_id,
            "ok": False,
            "error": "SERVICIO_INTERNO_NO_DISPONIBLE",
        }

    content_type = str(response.headers.get("content-type") or "").lower()
    if "json" not in content_type:
        return {
            "operation_id": operation_id,
            "path": rendered_path,
            "status_code": response.status_code,
            "ok": False,
            "error": "RESPUESTA_NO_JSON",
        }

    try:
        payload = response.json()
    except ValueError:
        return {
            "operation_id": operation_id,
            "path": rendered_path,
            "status_code": response.status_code,
            "ok": False,
            "error": "RESPUESTA_JSON_INVALIDA",
        }

    return {
        "operation_id": operation_id,
        "path": rendered_path,
        "status_code": response.status_code,
        "ok": bool(response.is_success),
        "data": sanitize_payload(payload),
    }



def _monthly_sales_intent(message):
    import calendar
    import datetime

    text = " ".join(message.casefold().split()).strip("¿? .")
    if not re.search(r"\bventas\b", text):
        return None
    months = "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split()
    period = re.search(r"\b(" + "|".join(months) + r") (?:de |del )?([0-9]{4})\b", text)
    if not period:
        return None
    month, year = months.index(period[1]) + 1, int(period[2])
    if not year:
        return None
    last = calendar.monthrange(year, month)[1]
    span = re.search(r"\b(?:del? |desde el )?(\d{1,2}) al (\d{1,2}) de $", text[:period.start()])
    if span and (int(span[1]), int(span[2])) != (1, last):
        return None
    prefix = text[:span.start() if span else period.start()].strip()
    suffix = text[period.end():].split(". ", 1)[0]
    if not re.match(r"^(?:(?:consulta en edarsahub|dame|consulta|muéstrame|cuáles fueron) )?(?:las )?ventas\b", prefix):
        return None
    name = re.sub(r"^.*?\bventas\b(?: reales)?(?: sin propina)?", "", prefix).strip()
    name = re.sub(r"(?:^| )(?:del mes de|de|del)$", "", name).strip()
    suffix = re.sub(r" en mxn$", "", suffix).strip()
    if name and suffix:
        return None
    unit = re.sub(r"^(?:de |en )?(?:la )?(?:sucursal de |unidad de negocio )?", "", name or suffix)
    if not unit or not re.fullmatch(r"[\w° .&'-]{1,100}", unit):
        return None
    return unit, datetime.date(year, month, 1), datetime.date(year, month, last)


async def monthly_sales_answer(request, catalog, message):
    """Read only the authenticated Comercial dashboard. Never invoke inference."""
    import math
    from starlette.concurrency import run_in_threadpool
    from fastapi import HTTPException

    intent = _monthly_sales_intent(message)
    if intent is None:
        return None
    unit, start, end = intent

    async def read(path, **params):
        matches = [op for op in catalog if op.get("path") == path]
        if len(matches) != 1:
            raise HTTPException(503, "No se pudo identificar la consulta autorizada de Comercial.")
        op = matches[0]["operation_id"]
        result = await execute_catalog_operation(
            request.app, catalog, {"operation_id": op, **params},
            authorization=request.headers.get("authorization"),
            cookie=request.headers.get("cookie"),
        )
        if result.get("status_code") in (401, 403):
            raise HTTPException(403, "No se autorizó la consulta de Comercial.")
        if result.get("ok") is not True:
            raise HTTPException(503, "No fue posible consultar Comercial.")
        return result.get("data"), op

    units, _ = await read("/api/unidades-negocio")
    if not isinstance(units, list) or len(units) >= MAX_LIST_ITEMS:
        raise HTTPException(503, "Catálogo de unidades incompleto.")
    matches = [u for u in units if isinstance(u, dict) and unit in {
        " ".join(str(u.get(key) or "").casefold().split()) for key in ("nombre", "codigo")
    }]
    if len(matches) != 1:
        raise HTTPException(422, "Especifica el código de una unidad autorizada y única.")
    row = matches[0]
    sid = row.get("server_id")
    branch = str(row.get("sucursal_origen_id") or "DEFAULT")
    if not sid or not row.get("id") or row.get("config_origin") != "EDARSAHUB_SQL":
        raise HTTPException(503, "La unidad no tiene vínculo verificado.")
    from modules.comercial.service import _resolver_unidad_pks_dashboard
    keys = await run_in_threadpool(_resolver_unidad_pks_dashboard, sid, branch)
    if len(keys) != 1 or str(keys[0]).casefold() != str(row["id"]).casefold():
        raise HTTPException(409, "No se pudo aislar la unidad en Comercial.")
    report, source = await read(
        "/api/comercial/dashboard/{server_id}", path_params={"server_id": sid},
        query_params={"sucursal": branch, "periodo": "mes", "meses": start.strftime("%m"),
                      "anios": str(start.year), "tipo_comparacion": "mes_completo"},
    )
    if (not isinstance(report, dict) or report.get("source_status") != "SUCCESS"
            or report.get("source_type") != "KPIsCanonicosService"
            or report.get("fecha_inicio") != start.isoformat()
            or report.get("fecha_fin") != end.isoformat()):
        raise HTTPException(503, "Comercial no confirmó el periodo y la fuente solicitados.")
    amount = (report.get("kpis") or {}).get("ventas_periodo")
    if type(amount) not in (float, int) or not math.isfinite(amount) or amount == 0:
        raise HTTPException(503, "No hay un importe verificable para el periodo.")
    answer = (f"{row['nombre']} · {start:%d/%m/%Y} al {end:%d/%m/%Y}. "
              f"Ventas del periodo: ${amount:,.2f} MXN. "
              "Fuente: Tablero Comercial de EDARSAHUB, KPI ventas_periodo. "
              "El tablero no desglosa las propinas en este indicador.")
    return answer, source


def projected_margin_advisories(report, *, authorized_unit_pk, expected_cutoff, sync_verified):
    """Only for a server-scoped Costos y Márgenes result, never for client input."""
    from datetime import date
    from math import isfinite

    if sync_verified is not True or not authorized_unit_pk or not isinstance(report, dict):
        return []
    if (str(report.get("unidad_negocio_pk") or "") != str(authorized_unit_pk)
            or type(expected_cutoff) is not date):
        return []
    try:
        start = date.fromisoformat(report["fecha_inicio"])
        end = date.fromisoformat(report["fecha_fin"])
    except (ValueError, KeyError, TypeError):
        return []
    days = report.get("dias_periodo_comparable")
    horizon = report.get("horizonte_estimacion_dias")
    rows = report.get("productos_priorizados")
    if (end != expected_cutoff or type(days) is not int or days != (end-start).days + 1
            or not 1 <= days <= 366 or type(horizon) is not int or not 1 <= horizon <= 365
            or not isinstance(rows, list) or len(rows) > 500):
        return []
    results = []
    seen = set()
    for item in rows:
        if not isinstance(item, dict):
            return []
        flags = item.get("alertas")
        if not isinstance(flags, list) or any(
                not isinstance(f, dict) or f.get("tipo_alerta") == "DATOS_DESACTUALIZADOS"
                for f in flags):
            return []
        estimate = item.get("estimacion_impacto_futuro")
        hist = item.get("impacto_economico_historico")
        if not isinstance(estimate, dict) or not isinstance(hist, dict):
            continue
        if (estimate.get("tipo") != "ESTIMACION_PROYECTADA" or estimate.get("horizonte_dias") != horizon
                or hist.get("tipo") != "HISTORICO_REAL" or hist.get("dias_medidos") != days):
            continue
        product = item.get("codigo")
        if not isinstance(product, str) or not product.strip():
            continue
        key = (str(authorized_unit_pk), product.strip().casefold(), "margen", horizon)
        if key in seen:
            return []
        seen.add(key)
        amount = estimate.get("monto")
        gap = item.get("brecha_margen_pp")
        if not all(type(x) in (float, int) and isfinite(x) and x > 0
                   for x in (amount, gap, hist.get("monto"), item.get("ventas_netas_periodo"))):
            continue
        results.append({
            "dedup_key": key, "advisory_only": True, "side_effect": False,
            "producto_codigo": product, "corte": end.isoformat(),
            "fuente": "costos_margenes.alertas_rentabilidad_service",
            "mensaje": (
                f"Margen {gap:.2f} puntos por debajo del objetivo. Si continúa el ritmo "
                f"de los últimos {days} días, la brecha estimada para los próximos "
                f"{horizon} días es de ${amount:,.2f}. Es una proyección lineal. "
                "Revisa el costo de los insumos y el rendimiento de la receta antes "
                "de cambiar el precio. Vuelve a medir el margen tras el siguiente corte."
            ),
        })
    return results


async def execute_planned_queries(
    app: Any,
    catalog: Iterable[Mapping[str, Any]],
    planned: Iterable[Mapping[str, Any]],
    *,
    authorization: str | None = None,
    cookie: str | None = None,
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for request_spec in list(planned)[:MAX_SYSTEM_CALLS]:
        if not isinstance(request_spec, Mapping):
            continue
        results.append(
            await execute_catalog_operation(
                app,
                catalog,
                request_spec,
                authorization=authorization,
                cookie=cookie,
            )
        )
    return results
