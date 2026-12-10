"""Homologacion multicanal Toast POS (IDs numericos de Export <-> GUID de API).

Reglas obligatorias:
- Nunca asumir equivalencias entre IDs numericos de archivos y GUIDs de API sin evidencia verificable.
- Reutilizar `dbo.Sistema_IdentificadoresExternos` via `ensure_external_identifier`.
- Respetar aislamiento estricto por empresa (`empresa_id`), unidad (`unidad_negocio_pk`) y conexion (`conexion_id`).
- Garantizar que una venta importada por Canal A (CSV/SFTP) no vuelva a registrarse como nueva venta
  al activar posteriormente Canal B (API oficial) o Canal C (MCP).
- Ante ambiguedad o conflicto no verificable: fallar cerrado (detener incorporacion de esa orden y
  generar `ToastHomologationIncident`).
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple
from uuid import UUID

from ..external_ids import ExternalIdentifierConflict, ensure_external_identifier
from .file_processor import ToastNormalizedOrder

TOAST_ID_RESTAURANT_GUID = "TOAST_RESTAURANT_GUID"
TOAST_ID_EXPORT_LOCATION = "TOAST_EXPORT_LOCATION_ID"
TOAST_ID_ORDER_GUID = "TOAST_ORDER_GUID"
TOAST_ID_EXPORT_ORDER = "TOAST_EXPORT_ORDER_ID"


def _norm_uuid(value: str, label: str) -> str:
    try:
        return str(UUID(str(value))).lower()
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"UUID invalido para {label}") from exc


def build_canonical_sale_id(
    *,
    empresa_id: int,
    unidad_negocio_pk: str,
    conexion_id: str,
    canonical_external_key: str,
) -> str:
    """Construye PK determinista <= 64 chars para `dbo.Sync_Sales.id`.

    Formato: `TST:<40-hex-chars>` (44 chars total, cumple varchar(64)).
    """
    if type(empresa_id) is not int or empresa_id <= 0:
        raise ValueError("empresa_id positivo requerido")
    unit_norm = _norm_uuid(unidad_negocio_pk, "unidad_negocio_pk")
    conn_norm = _norm_uuid(conexion_id, "conexion_id")
    ext_key = str(canonical_external_key or "").strip()
    if not ext_key:
        raise ValueError("canonical_external_key requerido")
    digest = hashlib.sha256(
        f"{empresa_id}|{unit_norm}|{conn_norm}|{ext_key}".encode("utf-8")
    ).hexdigest()[:40]
    return f"TST:{digest}"


@dataclass(frozen=True)
class ToastHomologationIncident:
    incident_code: str
    severity: str
    empresa_id: int
    unidad_negocio_pk: str
    conexion_id: str
    source_channel: str
    export_order_id: Optional[str]
    order_guid: Optional[str]
    order_number: str
    reason: str
    candidate_sale_ids: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ToastHomologationDecision:
    accepted: bool
    canonical_sale_id: Optional[str]
    match_basis: str  # EXPLICIT_BRIDGE, EXACT_KEY, VERIFIED_COMPOSITE_EVIDENCE, NEW_CANONICAL, BLOCKED_AMBIGUOUS
    linked_external_keys: Tuple[Tuple[str, str], ...] = ()
    incident: Optional[ToastHomologationIncident] = None


@dataclass
class _IndexedOrderSignature:
    canonical_sale_id: str
    empresa_id: int
    unidad_negocio_pk: str
    conexion_id: str
    order_number: str
    opened_at_utc: datetime
    currency: str
    subtotal_sin_iva: Decimal
    ventas_total_con_iva: Decimal
    export_order_id: Optional[str]
    order_guid: Optional[str]


class ToastMultichannelHomologator:
    """Motor determinista de homologacion multicanal con politica fail-closed.

    Mantiene indice en memoria o respaldado por SQL (`dbo.Sistema_IdentificadoresExternos`
    + `dbo.Sync_Sales`) para garantizar que:
    1. Una orden importada por CSV/SFTP con `export_order_id` se enlaza de forma
       verificable cuando llega posteriormente por API/MCP con `order_guid`.
    2. Nunca se cruzan identidades entre empresas, unidades o conexiones distintas.
    3. Cualquier coincidencia ambigua detiene la incorporacion y registra incidencia.
    """

    def __init__(
        self,
        *,
        opened_tolerance_seconds: int = 120,
    ) -> None:
        self.opened_tolerance = timedelta(seconds=int(opened_tolerance_seconds))
        # (empresa_id, unidad_pk, conexion_id, tipo_id, valor) -> canonical_sale_id
        self._key_to_sale_id: Dict[Tuple[int, str, str, str, str], str] = {}
        # Global ownership map to detect cross-tenant external ID reuse:
        # (tipo_id, valor) -> (empresa_id, unidad_pk, conexion_id)
        self._global_owner: Dict[Tuple[str, str], Tuple[int, str, str]] = {}
        # canonical_sale_id -> signature
        self._signatures: Dict[str, _IndexedOrderSignature] = {}
        self.incidents: List[ToastHomologationIncident] = []

    def register_verified_bridge(
        self,
        *,
        empresa_id: int,
        unidad_negocio_pk: str,
        conexion_id: str,
        export_order_id: str,
        order_guid: str,
        canonical_sale_id: Optional[str] = None,
    ) -> str:
        """Registra un puente explicito y verificado entre ID numerico Export y GUID API."""
        unit_norm = _norm_uuid(unidad_negocio_pk, "unidad_negocio_pk")
        conn_norm = _norm_uuid(conexion_id, "conexion_id")
        exp_val = str(export_order_id or "").strip()
        guid_val = str(order_guid or "").strip().lower()
        if not exp_val or not guid_val:
            raise ValueError("Se requieren export_order_id y order_guid para registrar puente")

        scope = (empresa_id, unit_norm, conn_norm)
        for tid, val in ((TOAST_ID_EXPORT_ORDER, exp_val), (TOAST_ID_ORDER_GUID, guid_val)):
            owner = self._global_owner.get((tid, val))
            if owner is not None and owner != scope:
                raise ExternalIdentifierConflict(
                    f"Identificador {tid}={val} ya pertenece a otro scope empresa/unidad/conexion"
                )

        existing_exp = self._key_to_sale_id.get((*scope, TOAST_ID_EXPORT_ORDER, exp_val))
        existing_guid = self._key_to_sale_id.get((*scope, TOAST_ID_ORDER_GUID, guid_val))
        if existing_exp and existing_guid and existing_exp != existing_guid:
            raise ExternalIdentifierConflict(
                "Conflicto: export_order_id y order_guid apuntan a ventas canonicas distintas"
            )

        sale_id = (
            canonical_sale_id
            or existing_exp
            or existing_guid
            or build_canonical_sale_id(
                empresa_id=empresa_id,
                unidad_negocio_pk=unit_norm,
                conexion_id=conn_norm,
                canonical_external_key=f"EXP:{exp_val}",
            )
        )
        self._key_to_sale_id[(*scope, TOAST_ID_EXPORT_ORDER, exp_val)] = sale_id
        self._key_to_sale_id[(*scope, TOAST_ID_ORDER_GUID, guid_val)] = sale_id
        self._global_owner[(TOAST_ID_EXPORT_ORDER, exp_val)] = scope
        self._global_owner[(TOAST_ID_ORDER_GUID, guid_val)] = scope
        return sale_id

    def resolve_order(
        self,
        order: ToastNormalizedOrder,
        *,
        empresa_id: int,
        unidad_negocio_pk: str,
        conexion_id: str,
        allow_verified_composite_match: bool = True,
    ) -> ToastHomologationDecision:
        """Resuelve la identidad canonica de una orden o bloquea si hay ambiguedad/conflicto."""
        unit_norm = _norm_uuid(unidad_negocio_pk, "unidad_negocio_pk")
        conn_norm = _norm_uuid(conexion_id, "conexion_id")
        scope = (empresa_id, unit_norm, conn_norm)

        exp_val = str(order.export_order_id or "").strip() or None
        guid_val = str(order.order_guid or "").strip().lower() or None

        if not exp_val and not guid_val:
            inc = ToastHomologationIncident(
                incident_code="MISSING_EXTERNAL_ORDER_IDENTITY",
                severity="HIGH",
                empresa_id=empresa_id,
                unidad_negocio_pk=unit_norm,
                conexion_id=conn_norm,
                source_channel=order.source_channel,
                export_order_id=None,
                order_guid=None,
                order_number=order.order_number,
                reason="La orden no contiene ni Order Id de exportacion ni Order GUID de API.",
            )
            self.incidents.append(inc)
            return ToastHomologationDecision(
                accepted=False,
                canonical_sale_id=None,
                match_basis="BLOCKED_MISSING_IDENTITY",
                incident=inc,
            )

        # 1. Validar aislamiento multiempresa/unidad/conexion (fail-closed)
        for tid, val in (
            (TOAST_ID_EXPORT_ORDER, exp_val),
            (TOAST_ID_ORDER_GUID, guid_val),
        ):
            if not val:
                continue
            owner = self._global_owner.get((tid, val))
            if owner is not None and owner != scope:
                inc = ToastHomologationIncident(
                    incident_code="CROSS_TENANT_EXTERNAL_ID_CONFLICT",
                    severity="CRITICAL",
                    empresa_id=empresa_id,
                    unidad_negocio_pk=unit_norm,
                    conexion_id=conn_norm,
                    source_channel=order.source_channel,
                    export_order_id=exp_val,
                    order_guid=guid_val,
                    order_number=order.order_number,
                    reason=(
                        f"Identificador {tid}={val} ya esta asignado a otro scope "
                        f"(empresa={owner[0]}, unidad={owner[1]}). Se bloquea para garantizar aislamiento."
                    ),
                )
                self.incidents.append(inc)
                return ToastHomologationDecision(
                    accepted=False,
                    canonical_sale_id=None,
                    match_basis="BLOCKED_TENANT_ISOLATION",
                    incident=inc,
                )

        # 2. Busqueda exacta por llaves externas ya registradas en este scope
        sale_by_exp = (
            self._key_to_sale_id.get((*scope, TOAST_ID_EXPORT_ORDER, exp_val))
            if exp_val
            else None
        )
        sale_by_guid = (
            self._key_to_sale_id.get((*scope, TOAST_ID_ORDER_GUID, guid_val))
            if guid_val
            else None
        )

        if sale_by_exp and sale_by_guid and sale_by_exp != sale_by_guid:
            inc = ToastHomologationIncident(
                incident_code="CONFLICTING_MULTICHANNEL_BRIDGE",
                severity="CRITICAL",
                empresa_id=empresa_id,
                unidad_negocio_pk=unit_norm,
                conexion_id=conn_norm,
                source_channel=order.source_channel,
                export_order_id=exp_val,
                order_guid=guid_val,
                order_number=order.order_number,
                reason="export_order_id y order_guid corresponden a dos ventas canonicas distintas.",
                candidate_sale_ids=(sale_by_exp, sale_by_guid),
            )
            self.incidents.append(inc)
            return ToastHomologationDecision(
                accepted=False,
                canonical_sale_id=None,
                match_basis="BLOCKED_CONFLICTING_BRIDGE",
                incident=inc,
            )

        matched_sale_id = sale_by_exp or sale_by_guid
        if matched_sale_id:
            keys = self._bind_keys(scope, matched_sale_id, exp_val, guid_val, order)
            basis = "EXPLICIT_BRIDGE" if (sale_by_exp and sale_by_guid) else "EXACT_KEY"
            return ToastHomologationDecision(
                accepted=True,
                canonical_sale_id=matched_sale_id,
                match_basis=basis,
                linked_external_keys=keys,
            )

        # 3. Correspondencia multicanal verificable (cuando una orden llego primero por CSV
        #    sin GUID y luego llega por API solo con GUID, o viceversa).
        if allow_verified_composite_match:
            same_scope_order_num = [
                sig
                for sig in self._signatures.values()
                if (sig.empresa_id, sig.unidad_negocio_pk, sig.conexion_id) == scope
                and sig.order_number == order.order_number
                and abs(sig.opened_at_utc - order.opened_at_utc) <= self.opened_tolerance
                and sig.currency == order.currency
            ]
            # Si hay candidatos con mismo Order # + ventana temporal, verificar identidad exacta de importes
            if same_scope_order_num:
                exact_financial = [
                    sig
                    for sig in same_scope_order_num
                    if sig.subtotal_sin_iva == order.subtotal_sin_iva
                    and (
                        sig.ventas_total_con_iva == order.ventas_total_con_iva
                        or order.is_voided
                        or order.is_refunded
                    )
                ]
                # Verificar que no sea un conflicto con una llave distinta del MISMO tipo
                compatible = [
                    sig
                    for sig in exact_financial
                    if not (exp_val and sig.export_order_id and sig.export_order_id != exp_val)
                    and not (guid_val and sig.order_guid and sig.order_guid != guid_val)
                ]
                if len(compatible) == 1:
                    chosen = compatible[0].canonical_sale_id
                    keys = self._bind_keys(scope, chosen, exp_val, guid_val, order)
                    return ToastHomologationDecision(
                        accepted=True,
                        canonical_sale_id=chosen,
                        match_basis="VERIFIED_COMPOSITE_EVIDENCE",
                        linked_external_keys=keys,
                    )

                # Ambiguedad: >1 candidatos o mismo Order#/fecha con importes o llaves contradictorias!
                # FAIL-CLOSED: detener incorporacion y generar incidencia explicita.
                inc = ToastHomologationIncident(
                    incident_code="AMBIGUOUS_MULTICHANNEL_MATCH",
                    severity="HIGH",
                    empresa_id=empresa_id,
                    unidad_negocio_pk=unit_norm,
                    conexion_id=conn_norm,
                    source_channel=order.source_channel,
                    export_order_id=exp_val,
                    order_guid=guid_val,
                    order_number=order.order_number,
                    reason=(
                        "Se detectaron ordenes previas con mismo numero/ventana temporal pero "
                        "sin correspondencia univoca verificable (evidencia ambigua o importes dispares). "
                        "Se detiene la incorporacion para evitar duplicados o fusiones indebidas."
                    ),
                    candidate_sale_ids=tuple(s.canonical_sale_id for s in same_scope_order_num),
                )
                self.incidents.append(inc)
                return ToastHomologationDecision(
                    accepted=False,
                    canonical_sale_id=None,
                    match_basis="BLOCKED_AMBIGUOUS",
                    incident=inc,
                )

        # 4. Nueva venta canonica (unica y no ambigua)
        primary_key = f"EXP:{exp_val}" if exp_val else f"GUID:{guid_val}"
        new_sale_id = build_canonical_sale_id(
            empresa_id=empresa_id,
            unidad_negocio_pk=unit_norm,
            conexion_id=conn_norm,
            canonical_external_key=primary_key,
        )
        keys = self._bind_keys(scope, new_sale_id, exp_val, guid_val, order)
        return ToastHomologationDecision(
            accepted=True,
            canonical_sale_id=new_sale_id,
            match_basis="NEW_CANONICAL",
            linked_external_keys=keys,
        )

    def _bind_keys(
        self,
        scope: Tuple[int, str, str],
        sale_id: str,
        exp_val: Optional[str],
        guid_val: Optional[str],
        order: ToastNormalizedOrder,
    ) -> Tuple[Tuple[str, str], ...]:
        bound: List[Tuple[str, str]] = []
        if exp_val:
            self._key_to_sale_id[(*scope, TOAST_ID_EXPORT_ORDER, exp_val)] = sale_id
            self._global_owner[(TOAST_ID_EXPORT_ORDER, exp_val)] = scope
            bound.append((TOAST_ID_EXPORT_ORDER, exp_val))
        if guid_val:
            self._key_to_sale_id[(*scope, TOAST_ID_ORDER_GUID, guid_val)] = sale_id
            self._global_owner[(TOAST_ID_ORDER_GUID, guid_val)] = scope
            bound.append((TOAST_ID_ORDER_GUID, guid_val))

        prev = self._signatures.get(sale_id)
        self._signatures[sale_id] = _IndexedOrderSignature(
            canonical_sale_id=sale_id,
            empresa_id=scope[0],
            unidad_negocio_pk=scope[1],
            conexion_id=scope[2],
            order_number=order.order_number,
            opened_at_utc=order.opened_at_utc,
            currency=order.currency,
            subtotal_sin_iva=order.subtotal_sin_iva,
            ventas_total_con_iva=order.ventas_total_con_iva,
            export_order_id=exp_val or (prev.export_order_id if prev else None),
            order_guid=guid_val or (prev.order_guid if prev else None),
        )
        return tuple(bound)

    def materialize_location_identifiers_sql(
        self,
        cursor,
        *,
        sistema_tipo_id: int,
        unidad_negocio_pk: str,
        conexion_id: str,
        sistema_version_id: Optional[str] = None,
        restaurant_guid: Optional[str] = None,
        export_location_id: Optional[str] = None,
    ) -> Dict[str, int]:
        """Materializa los identificadores de local Toast en `dbo.Sistema_IdentificadoresExternos`.

        Reutiliza directamente `ensure_external_identifier` (UPDLOCK, HOLDLOCK, fail-closed).
        """
        result: Dict[str, int] = {}
        if restaurant_guid:
            result[TOAST_ID_RESTAURANT_GUID] = ensure_external_identifier(
                cursor,
                sistema_tipo_id=sistema_tipo_id,
                tipo_identificador=TOAST_ID_RESTAURANT_GUID,
                valor_externo=str(restaurant_guid).strip().lower(),
                unidad_negocio_id=unidad_negocio_pk,
                sistema_version_id=sistema_version_id,
                conexion_id=conexion_id,
            )
        if export_location_id:
            result[TOAST_ID_EXPORT_LOCATION] = ensure_external_identifier(
                cursor,
                sistema_tipo_id=sistema_tipo_id,
                tipo_identificador=TOAST_ID_EXPORT_LOCATION,
                valor_externo=str(export_location_id).strip(),
                unidad_negocio_id=unidad_negocio_pk,
                sistema_version_id=sistema_version_id,
                conexion_id=conexion_id,
            )
        return result
