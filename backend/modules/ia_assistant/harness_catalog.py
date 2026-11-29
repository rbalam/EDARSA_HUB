"""Discover registered Agent Harness capabilities, without authorizing execution.

Only server-resolved SQL RBAC determines visibility. The existing registry owns
capability metadata. Discovery never loads a skill, invokes an executor, sends
a model prompt, queries a business dataset, or grants operational scope.
"""
from __future__ import annotations

from typing import Mapping

from modules.agent_harness.transversal_capability_registry import (
    DomainCapabilitySpec,
    list_domain_capabilities,
)
from modules.ia_assistant import access


class HarnessCatalogAccessDenied(PermissionError):
    pass


def resolve_catalog_visibility(current_user: dict) -> tuple[str, tuple[DomainCapabilitySpec, ...]]:
    """Resolve SQL principal and visible metadata; never authorize execution."""
    context = access.build_ai_access_context(current_user)
    if (
        not isinstance(context, Mapping)
        or context.get("authorized") is not True
        or context.get("source") != "RBAC_SQL"
        or context.get("source_policy") != "EDARSAHUB_ONLY"
        or not str(context.get("usuario_id") or "").strip()
    ):
        raise HarnessCatalogAccessDenied("IA_HARNESS_CATALOG_RBAC_DENIED")

    codes = context.get("permission_codes")
    if not isinstance(codes, (list, tuple)) or not all(
        isinstance(code, str) for code in codes
    ):
        raise HarnessCatalogAccessDenied("IA_HARNESS_CATALOG_RBAC_DENIED")
    permissions = frozenset(code.strip().upper() for code in codes if code.strip())

    visible = tuple(
        spec for spec in list_domain_capabilities()
        if permissions.intersection(spec.accepted_permissions)
        and not spec.side_effect and not spec.approval_required
    )
    return str(context["usuario_id"]).strip(), visible


def describe_registered_capabilities(current_user: dict) -> dict:
    _, visible = resolve_catalog_visibility(current_user)
    items = []
    for spec in visible:
        items.append({
            "code": spec.code,
            "display_name": spec.display_name_es.strip() or spec.code,
            "domain": spec.domain,
            "procedure": spec.procedure,
            "risk": spec.risk.name,
            "data_classification": spec.data_classification.value,
            "execution_ready": False,
            "status": "REGISTERED_NOT_ACTIVATED",
        })

    return {
        "success": True,
        "source": "AGENT_HARNESS",
        "visibility_only": True,
        "execution_ready": False,
        "capabilities": items,
    }
