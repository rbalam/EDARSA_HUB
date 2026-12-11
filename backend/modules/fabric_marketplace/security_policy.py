"""Pure decision policy; trusted server-side adapters must supply verified evidence.
Not an authentication, signature verification, or execution authority.
"""
from dataclasses import dataclass
from datetime import datetime
from typing import Optional
from .domain import Product, Release, Listing, InstallationRequest, Visibility


@dataclass(frozen=True)
class VerifiedEvidence:
    reference: str
    purpose: str
    product_id: str
    release_id: str
    artifact_sha256: str
    manifest_sha256: str
    organization_ref: str
    actor_ref: str
    active: bool
    expires_at: datetime


def _matches(evidence, reference, purpose, product, release, organization, actor, now):
    if not isinstance(evidence, VerifiedEvidence) or evidence.active is not True:
        return False
    if not all(isinstance(v, str) and v.strip() for v in (reference, organization, actor)):
        return False
    if not isinstance(now, datetime) or not isinstance(evidence.expires_at, datetime):
        return False
    if now.utcoffset() is None or evidence.expires_at.utcoffset() is None:
        return False
    return (
        now < evidence.expires_at
        and (evidence.reference, evidence.purpose, evidence.product_id,
             evidence.release_id, evidence.artifact_sha256, evidence.manifest_sha256,
             evidence.organization_ref, evidence.actor_ref)
        == (reference, purpose, product.product_id, release.release_id,
            release.artifact_sha256, release.manifest_sha256, organization, actor)
    )


def can_publish(product: Product, release: Release, listing: Listing, *,
                actor_ref: str, organization_ref: str, authorization_ref: str,
                certification: Optional[VerifiedEvidence],
                authorization: Optional[VerifiedEvidence], now: datetime) -> bool:
    if not isinstance(product, Product) or not isinstance(release, Release) or not isinstance(listing, Listing):
        return False
    if organization_ref != product.owner_organization_ref:
        return False
    if release.product_id != product.product_id or listing.product_id != product.product_id or listing.release_id != release.release_id:
        return False
    return (
        _matches(certification, listing.certification_ref, "CERTIFY_RELEASE", product, release, organization_ref, actor_ref, now)
        and _matches(authorization, authorization_ref, "PUBLISH_" + listing.visibility.value, product, release, organization_ref, actor_ref, now)
    )


def can_install(product: Product, release: Release, listing: Listing, request: InstallationRequest, *,
                actor_ref: str, organization_ref: str,
                certification: Optional[VerifiedEvidence],
                entitlement: Optional[VerifiedEvidence],
                authorization: Optional[VerifiedEvidence], now: datetime) -> bool:
    if not isinstance(product, Product) or not isinstance(release, Release) or not isinstance(listing, Listing) or not isinstance(request, InstallationRequest):
        return False
    if release.product_id != product.product_id or listing.product_id != product.product_id or listing.release_id != release.release_id:
        return False
    if request.release_id != release.release_id or request.organization_ref != organization_ref:
        return False
    # Non-public listings have no cross-organization distribution at this stage.
    if listing.visibility is not Visibility.PUBLIC and organization_ref != product.owner_organization_ref:
        return False
    return (
        _matches(certification, listing.certification_ref, "CERTIFY_RELEASE", product, release, organization_ref, actor_ref, now)
        and _matches(entitlement, request.entitlement_ref, "ENTITLE_INSTALL", product, release, organization_ref, actor_ref, now)
        and _matches(authorization, request.authorization_ref, "AUTHORIZE_INSTALL", product, release, organization_ref, actor_ref, now)
    )
