"""Configuration for the EDARSAHUB Universal Worker MCP adapter."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import urlsplit


class WorkerMcpConfigError(RuntimeError):
    pass


def _required(name: str) -> str:
    value = str(os.environ.get(name) or "").strip()
    if not value:
        raise WorkerMcpConfigError(f"REQUIRED_ENV_MISSING:{name}")
    return value


def _csv(name: str, *, required: bool = False) -> tuple[str, ...]:
    raw = str(os.environ.get(name) or "").strip()
    values = tuple(
        item.strip()
        for item in raw.split(",")
        if item.strip()
    )
    if required and not values:
        raise WorkerMcpConfigError(f"REQUIRED_ENV_MISSING:{name}")
    return values


def parse_strict_https_origins(values: Iterable[str]) -> tuple[str, ...]:
    """Validate exact HTTPS origins without wildcards, paths, queries, fragments, or encoding.

    Fails closed (returns empty tuple) if empty or if any entry is invalid.
    """
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in values:
        item = str(raw or "").strip()
        if not item:
            continue
        if (
            any(ch in item for ch in ("*", "%", "\\", " ", "\t", "\r", "\n", "\x00"))
            or item.endswith("/")
        ):
            return ()
        parts = urlsplit(item)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.path != ""
            or parts.query != ""
            or parts.fragment != ""
        ):
            return ()
        try:
            port = parts.port
        except ValueError:
            return ()
        host = parts.hostname.lower()
        netloc = f"{host}:{port}" if port is not None else host
        if parts.netloc.lower() != netloc:
            return ()
        origin = f"https://{netloc}"
        if origin not in seen:
            seen.add(origin)
            normalized.append(origin)
    return tuple(normalized)


def load_vscode_callback_origins() -> tuple[str, ...]:
    """Load strictly validated canonical code-server callback origins; fail closed when unset/invalid."""
    raw = str(os.environ.get("EDARSAHUB_MCP_VSCODE_CALLBACK_ORIGINS") or "").strip()
    if not raw:
        return ()
    entries = [item.strip() for item in raw.split(",")]
    if any(not item for item in entries):
        return ()
    return parse_strict_https_origins(entries)


@dataclass(frozen=True)
class WorkerMcpConfig:
    issuer_url: str
    resource_url: str
    backend_url: str
    allowed_hosts: tuple[str, ...]
    allowed_origins: tuple[str, ...] = ()
    vscode_callback_origins: tuple[str, ...] = ()
    bind_host: str = "127.0.0.1"

    @classmethod
    def from_env(cls) -> "WorkerMcpConfig":
        return cls(
            issuer_url=_required("EDARSAHUB_MCP_ISSUER_URL"),
            resource_url=_required("EDARSAHUB_MCP_RESOURCE_URL"),
            backend_url=_required("EDARSAHUB_MCP_BACKEND_URL").rstrip("/"),
            allowed_hosts=_csv(
                "EDARSAHUB_MCP_ALLOWED_HOSTS",
                required=True,
            ),
            allowed_origins=_csv(
                "EDARSAHUB_MCP_ALLOWED_ORIGINS",
            ),
            vscode_callback_origins=load_vscode_callback_origins(),
            bind_host=str(
                os.environ.get(
                    "EDARSAHUB_MCP_BIND_HOST",
                    "127.0.0.1",
                )
            ).strip() or "127.0.0.1",
        )
