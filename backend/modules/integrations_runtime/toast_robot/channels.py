"""Conectividad multicanal Toast POS y politica fail-closed de seleccion de canal.

Canales oficiales soportados:
- Canal A (Prioritario, costo cero):
  * MANUAL_EXPORT: descarga autorizada desde Toast Web (CSV/Excel), sin costo adicional.
  * SFTP_EXPORT: Toast Data Exports via SFTP nocturno (retencion rolling 7 dias).
    Requiere confirmacion comercial explicita (`sftp_commercial_terms_verified=True`);
    nunca se asume gratuito sin verificar el plan Toast contratado.
- Canal B (API oficial):
  * OFFICIAL_API: reutiliza `toast_auth.py`, `toast_orders.py`,
    `toast_orders_pagination.py`, `rest_transport.py` y `rest_retry.py`.
    Opt-in estricto por configuracion y autorizacion (`paid_api_authorized=True`).
- Canal C (MCP):
  * MCP: a 2026 Toast Inc. NO publica un servidor MCP oficial. Se preserva un
    contrato de extension compatible (`ToastMcpAdapterProtocol`) en modo
    fail-closed, sin infraestructura MCP especulativa ni wrappers de terceros.

Reglas:
- Seleccion por empresa, unidad de negocio y ambiente desde catalogo canonico.
- Nunca activa automaticamente conectores de pago.
- Nunca elude controles de seguridad ni realiza scraping no autorizado.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Callable, Dict, Mapping, Optional, Protocol, Sequence, Tuple

from ..rest_retry import retry_rest_read
from ..rest_transport import authenticate_toast, get_rest_response
from ..toast_auth import (
    ToastAuthentication,
    ToastCredentialIdentity,
    ToastTokenLease,
    create_toast_lease,
    evaluate_toast_lease,
)
from ..toast_orders_pagination import collect_scoped_toast_orders

# Evidencia verificada de plataforma Toast:
# - Data Exports SFTP retiene archivos 7 dias rolling (corte default ~04:00 local).
# - No existe servidor MCP oficial de Toast Inc. a 2026.
TOAST_SFTP_RETENTION_DAYS = 7
TOAST_OFFICIAL_MCP_AVAILABLE = False
DEFAULT_TOAST_ALLOWED_HOSTS = ("ws-api.toasttab.com", "ws-sandbox-api.toasttab.com")


class ToastChannel(str, Enum):
    MANUAL_EXPORT = "CHANNEL_A_MANUAL_EXPORT"
    SFTP_EXPORT = "CHANNEL_A_SFTP_EXPORT"
    OFFICIAL_API = "CHANNEL_B_OFFICIAL_API"
    MCP = "CHANNEL_C_MCP"


class ToastChannelError(RuntimeError):
    """Error fail-closed de seleccion o ejecucion de canal Toast."""


@dataclass(frozen=True)
class ToastChannelPolicy:
    """Politica de canal configurada por empresa, unidad y ambiente."""

    connection_id: str
    empresa_id: int
    unidad_negocio_pk: str
    environment: str = "DEVELOPMENT"
    preferred_channel: ToastChannel = ToastChannel.MANUAL_EXPORT
    sftp_enabled: bool = False
    sftp_commercial_terms_verified: bool = False
    paid_api_enabled: bool = False
    paid_api_authorized: bool = False
    mcp_enabled: bool = False
    mcp_official_authorized: bool = False
    allow_manual_contingency: bool = True
    allowed_api_hosts: Tuple[str, ...] = DEFAULT_TOAST_ALLOWED_HOSTS

    def __post_init__(self) -> None:
        if not str(self.connection_id or "").strip():
            raise ValueError("connection_id requerido en ToastChannelPolicy")
        if type(self.empresa_id) is not int or self.empresa_id <= 0:
            raise ValueError("empresa_id positivo requerido en ToastChannelPolicy")
        if not str(self.unidad_negocio_pk or "").strip():
            raise ValueError("unidad_negocio_pk requerido en ToastChannelPolicy")
        env_norm = str(self.environment or "").strip().upper()
        if env_norm not in {"DEVELOPMENT", "PREVIEW", "STAGING", "PRODUCTION"}:
            raise ValueError(f"Ambiente invalido para ToastChannelPolicy: {self.environment!r}")


@dataclass(frozen=True)
class ToastChannelDecision:
    selected_channel: ToastChannel
    zero_cost_guaranteed: bool
    requires_commercial_confirmation: bool
    fallback_used: bool
    reason_code: str
    reason_human_es: str
    blocked_channels: Dict[str, str] = field(default_factory=dict)


def select_toast_channel(policy: ToastChannelPolicy) -> ToastChannelDecision:
    """Selecciona el canal Toast autorizado bajo politica fail-closed.

    Prioridad:
    1. Respeta `policy.preferred_channel` solo si cumple sus compuertas de
       autorizacion comercial/tecnica.
    2. Nunca activa automaticamente API de pago ni SFTP sin terminos verificados.
    3. Degrada limpiamente a `CHANNEL_A_MANUAL_EXPORT` cuando `allow_manual_contingency=True`.
    """
    if not isinstance(policy, ToastChannelPolicy):
        raise TypeError("ToastChannelPolicy requerido")

    blocked: Dict[str, str] = {}

    # Evaluar disponibilidad real de cada canal
    sftp_ready = policy.sftp_enabled and policy.sftp_commercial_terms_verified
    if policy.sftp_enabled and not policy.sftp_commercial_terms_verified:
        blocked[ToastChannel.SFTP_EXPORT.value] = "SFTP_COMMERCIAL_TERMS_UNVERIFIED"
    elif not policy.sftp_enabled:
        blocked[ToastChannel.SFTP_EXPORT.value] = "SFTP_DISABLED_BY_CONFIG"

    api_ready = policy.paid_api_enabled and policy.paid_api_authorized
    if policy.paid_api_enabled and not policy.paid_api_authorized:
        blocked[ToastChannel.OFFICIAL_API.value] = "PAID_CONNECTOR_AUTHORIZATION_REQUIRED"
    elif not policy.paid_api_enabled:
        blocked[ToastChannel.OFFICIAL_API.value] = "API_DISABLED_BY_CONFIG"

    mcp_ready = (
        TOAST_OFFICIAL_MCP_AVAILABLE
        and policy.mcp_enabled
        and policy.mcp_official_authorized
    )
    if not TOAST_OFFICIAL_MCP_AVAILABLE:
        blocked[ToastChannel.MCP.value] = "NO_OFFICIAL_TOAST_MCP_SERVER"
    elif not (policy.mcp_enabled and policy.mcp_official_authorized):
        blocked[ToastChannel.MCP.value] = "MCP_NOT_AUTHORIZED"

    pref = policy.preferred_channel

    if pref == ToastChannel.SFTP_EXPORT and sftp_ready:
        return ToastChannelDecision(
            selected_channel=ToastChannel.SFTP_EXPORT,
            zero_cost_guaranteed=True,
            requires_commercial_confirmation=False,
            fallback_used=False,
            reason_code="SFTP_AUTHORIZED_ZERO_COST",
            reason_human_es=(
                "Canal A (SFTP Toast Data Exports) autorizado con condiciones "
                "comerciales verificadas sin costo adicional."
            ),
            blocked_channels=blocked,
        )

    if pref == ToastChannel.OFFICIAL_API and api_ready:
        return ToastChannelDecision(
            selected_channel=ToastChannel.OFFICIAL_API,
            zero_cost_guaranteed=False,
            requires_commercial_confirmation=False,
            fallback_used=False,
            reason_code="OFFICIAL_API_EXPLICITLY_AUTHORIZED",
            reason_human_es=(
                "Canal B (API oficial Toast) habilitado por configuracion y "
                "autorizacion explicita."
            ),
            blocked_channels=blocked,
        )

    if pref == ToastChannel.MCP and mcp_ready:
        return ToastChannelDecision(
            selected_channel=ToastChannel.MCP,
            zero_cost_guaranteed=False,
            requires_commercial_confirmation=False,
            fallback_used=False,
            reason_code="OFFICIAL_MCP_AUTHORIZED",
            reason_human_es="Canal C (MCP oficial Toast) autorizado.",
            blocked_channels=blocked,
        )

    if pref == ToastChannel.MANUAL_EXPORT and policy.allow_manual_contingency:
        return ToastChannelDecision(
            selected_channel=ToastChannel.MANUAL_EXPORT,
            zero_cost_guaranteed=True,
            requires_commercial_confirmation=False,
            fallback_used=False,
            reason_code="MANUAL_EXPORT_ZERO_COST_PRIMARY",
            reason_human_es=(
                "Canal A (Importacion manual autorizada de archivos CSV/Excel "
                "desde Toast Web) activo sin costo adicional."
            ),
            blocked_channels=blocked,
        )

    # Si el canal preferido esta bloqueado (ej. SFTP sin confirmar o API sin autorizar),
    # caer a contingencia manual costo cero si esta permitida; de lo contrario fail-closed.
    if policy.allow_manual_contingency:
        reason = blocked.get(pref.value, "PREFERRED_CHANNEL_UNAVAILABLE")
        return ToastChannelDecision(
            selected_channel=ToastChannel.MANUAL_EXPORT,
            zero_cost_guaranteed=True,
            requires_commercial_confirmation=(pref == ToastChannel.SFTP_EXPORT),
            fallback_used=True,
            reason_code=f"FALLBACK_MANUAL_ZERO_COST:{reason}",
            reason_human_es=(
                f"El canal preferido ({pref.value}) no cuenta con autorizacion/confirmacion "
                f"({reason}). Se mantiene activo el Canal A manual de costo cero para "
                "no activar servicios de pago automaticamente."
            ),
            blocked_channels=blocked,
        )

    raise ToastChannelError(
        f"CANAL_TOAST_NO_AUTORIZADO:{pref.value}:{blocked.get(pref.value, 'BLOCKED')}"
    )


class ToastSftpTransportProtocol(Protocol):
    """Contrato inyectable de transporte SFTP (permite paramiko o doble sintetico)."""

    def list_files(self, remote_dir: str) -> Sequence[str]: ...

    def read_file(self, remote_path: str) -> bytes: ...


class ToastSftpChannelAdapter:
    """Adaptador del Canal A automatizado por SFTP (Toast Data Exports).

    Requiere politica verificada (`sftp_commercial_terms_verified=True`) y un
    transporte SFTP autenticado e inyectado (no abre conexiones no autorizadas).
    """

    def __init__(
        self,
        *,
        policy: ToastChannelPolicy,
        transport: Optional[ToastSftpTransportProtocol] = None,
        remote_location_folder: str = "",
    ) -> None:
        self.policy = policy
        self.transport = transport
        self.remote_location_folder = str(remote_location_folder or "").strip("/")

    def assert_authorized(self) -> None:
        if not self.policy.sftp_enabled:
            raise ToastChannelError("SFTP_DISABLED_BY_CONFIG")
        if not self.policy.sftp_commercial_terms_verified:
            raise ToastChannelError("SFTP_COMMERCIAL_TERMS_UNVERIFIED")
        if self.transport is None:
            raise ToastChannelError("SFTP_TRANSPORT_NOT_CONFIGURED")

    def fetch_business_day_files(self, business_date_yyyymmdd: str) -> Dict[str, bytes]:
        """Descarga el paquete diario YYYYMMDD/<File>.csv desde el directorio del local."""
        self.assert_authorized()
        day = str(business_date_yyyymmdd or "").strip()
        if len(day) != 8 or not day.isdigit():
            raise ValueError("business_date_yyyymmdd debe tener formato YYYYMMDD")
        remote_dir = (
            f"/{self.remote_location_folder}/{day}"
            if self.remote_location_folder
            else f"/{day}"
        )
        names = list(self.transport.list_files(remote_dir))
        payloads: Dict[str, bytes] = {}
        for name in names:
            clean = str(name or "").strip().rsplit("/", 1)[-1]
            if not clean or clean.startswith("."):
                continue
            payloads[clean] = self.transport.read_file(f"{remote_dir}/{clean}")
        return payloads


class ToastOfficialApiChannelAdapter:
    """Adaptador Canal B que reutiliza exclusivamente los modulos certificados Toast.

    Preserva y compone:
    - `toast_auth.py` (ToastCredentialIdentity, create_toast_lease, evaluate_toast_lease)
    - `toast_orders_pagination.py` (collect_scoped_toast_orders)
    - `rest_transport.py` (authenticate_toast, get_rest_response)
    - `rest_retry.py` (retry_rest_read)
    """

    def __init__(
        self,
        *,
        policy: ToastChannelPolicy,
        origin: str,
        restaurant_guid: str,
        credential_resolver: Callable[[], Tuple[str, str, ToastCredentialIdentity]],
        auth_fn: Callable[..., ToastAuthentication] = authenticate_toast,
        get_response_fn: Callable[..., Tuple[bytes, Tuple[str, ...]]] = get_rest_response,
        monotonic_fn: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self.policy = policy
        self.origin = origin
        self.restaurant_guid = restaurant_guid
        self._credential_resolver = credential_resolver
        self._auth_fn = auth_fn
        self._get_response_fn = get_response_fn
        self._monotonic = monotonic_fn
        self._sleep = sleep_fn
        self._lease: Optional[ToastTokenLease] = None

    def assert_authorized(self) -> None:
        if not (self.policy.paid_api_enabled and self.policy.paid_api_authorized):
            raise ToastChannelError("PAID_CONNECTOR_AUTHORIZATION_REQUIRED")

    def _now(self) -> float:
        import time

        return float(self._monotonic() if self._monotonic else time.monotonic())

    def acquire_bearer_token(self, *, renewal_margin_seconds: float = 120.0, timeout: float = 15.0) -> str:
        self.assert_authorized()
        client_id, client_secret, identity = self._credential_resolver()
        now = self._now()
        if self._lease is not None:
            reused = evaluate_toast_lease(
                self._lease, current_identity=identity, observed_at=now
            )
            if reused is not None:
                self._lease = reused
                return reused.authentication.access_token

        started_at = self._now()
        auth = self._auth_fn(
            self.origin,
            allowed_hosts=self.policy.allowed_api_hosts,
            client_id=client_id,
            client_secret=client_secret,
            timeout=timeout,
            max_credential_chars=256,
            max_request_bytes=2048,
            max_response_bytes=65536,
            max_token_chars=8192,
            max_expires_seconds=86400,
            max_scope_chars=4096,
        )
        completed_at = self._now()
        self._lease = create_toast_lease(
            auth,
            identity=identity,
            started_at=started_at,
            completed_at=completed_at,
            renewal_margin_seconds=renewal_margin_seconds,
        )
        return self._lease.authentication.access_token

    def fetch_orders_window(
        self,
        *,
        start: datetime,
        end: datetime,
        page_size: int = 100,
        max_pages: int = 50,
        max_window: timedelta = timedelta(days=7),
        timeout: float = 15.0,
        max_response_bytes: int = 4 * 1024 * 1024,
        max_link_bytes: int = 8192,
        max_attempts: int = 3,
        retry_budget_seconds: float = 30.0,
    ) -> list[dict[str, Any]]:
        self.assert_authorized()
        token = self.acquire_bearer_token(timeout=timeout)

        def _bounded_get(
            origin,
            path,
            *,
            allowed_hosts,
            timeout,
            max_response_bytes,
            max_link_bytes,
            bearer_token,
            query,
            scope_headers,
        ):
            def _attempt(remaining_budget: float):
                eff_timeout = min(float(timeout), max(0.1, float(remaining_budget)))
                return self._get_response_fn(
                    origin,
                    path,
                    allowed_hosts=allowed_hosts,
                    timeout=eff_timeout,
                    max_response_bytes=max_response_bytes,
                    max_link_bytes=max_link_bytes,
                    bearer_token=bearer_token,
                    query=query,
                    scope_headers=scope_headers,
                )

            retry_kwargs: Dict[str, Any] = {
                "max_attempts": max_attempts,
                "budget_seconds": retry_budget_seconds,
                "base_delay": 0.25,
                "max_delay": 4.0,
            }
            if self._monotonic is not None:
                retry_kwargs["clock"] = self._monotonic
            if self._sleep is not None:
                retry_kwargs["sleep"] = self._sleep
            return retry_rest_read(_attempt, **retry_kwargs)

        return list(
            collect_scoped_toast_orders(
                _bounded_get,
                origin=self.origin,
                allowed_hosts=self.policy.allowed_api_hosts,
                bearer_token=token,
                timeout=timeout,
                max_response_bytes=max_response_bytes,
                max_link_bytes=max_link_bytes,
                restaurant_guid=self.restaurant_guid,
                start=start,
                end=end,
                page_size=page_size,
                max_pages=max_pages,
                max_window=max_window,
            )
        )


class ToastMcpAdapterProtocol(Protocol):
    """Contrato extensible Canal C para un futuro servidor MCP oficial autorizado por Toast.

    No construye infraestructura MCP especulativa; falla cerrado mientras Toast
    no publique ni autorice un servidor MCP oficial.
    """

    def is_official_mcp_available(self) -> bool: ...

    def fetch_orders(
        self,
        *,
        restaurant_identifier: str,
        start_utc: datetime,
        end_utc: datetime,
    ) -> Sequence[Mapping[str, Any]]: ...


class FailClosedToastMcpStub:
    """Guardia fail-closed del Canal C (sin servidor MCP oficial Toast a 2026)."""

    def is_official_mcp_available(self) -> bool:
        return TOAST_OFFICIAL_MCP_AVAILABLE

    def fetch_orders(
        self,
        *,
        restaurant_identifier: str,
        start_utc: datetime,
        end_utc: datetime,
    ) -> Sequence[Mapping[str, Any]]:
        raise ToastChannelError(
            "NO_OFFICIAL_TOAST_MCP_SERVER: Toast Inc. no ofrece servidor MCP oficial autorizado"
        )
