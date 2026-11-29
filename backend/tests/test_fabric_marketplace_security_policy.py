from dataclasses import replace
from datetime import datetime, timedelta, timezone
import pytest
from modules.fabric_marketplace.domain import Product, Release, Listing, InstallationRequest, Visibility
from modules.fabric_marketplace.security_policy import VerifiedEvidence, can_publish, can_install

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
P = Product("p", "publisher", "org")
R = Release("r", "p", "1", "a"*64, "b"*64)
L = Listing("p", "r", Visibility.PUBLIC, "cert")
I = InstallationRequest("r", "org", "license", "auth")


def evidence(ref, purpose):
    return VerifiedEvidence(ref, purpose, "p", "r", "a"*64, "b"*64, "org", "actor", True, NOW + timedelta(hours=1))


def publish(**overrides):
    args = dict(actor_ref="actor", organization_ref="org", authorization_ref="auth",
                certification=evidence("cert", "CERTIFY_RELEASE"),
                authorization=evidence("auth", "PUBLISH_PUBLIC"), now=NOW)
    args.update(overrides)
    return can_publish(P, R, L, **args)


def install(**overrides):
    args = dict(actor_ref="actor", organization_ref="org",
                certification=evidence("cert", "CERTIFY_RELEASE"),
                entitlement=evidence("license", "ENTITLE_INSTALL"),
                authorization=evidence("auth", "AUTHORIZE_INSTALL"), now=NOW)
    args.update(overrides)
    return can_install(P, R, L, I, **args)


def test_valid_decisions():
    assert publish()
    assert install()


@pytest.mark.parametrize("field,value", [
    ("reference", "other"), ("purpose", "OTHER"), ("product_id", "other"),
    ("release_id", "other"), ("artifact_sha256", "c"*64),
    ("manifest_sha256", "c"*64), ("organization_ref", "other"),
    ("actor_ref", "other"), ("active", False), ("expires_at", NOW),
    ("expires_at", NOW.replace(tzinfo=None)),
])
def test_evidence_mismatch_denied(field, value):
    assert not publish(certification=replace(evidence("cert", "CERTIFY_RELEASE"), **{field: value}))
    assert not install(entitlement=replace(evidence("license", "ENTITLE_INSTALL"), **{field: value}))


def test_missing_and_wrong_scope_denied():
    assert not publish(authorization=None)
    assert not publish(organization_ref="other")
    assert not publish(authorization=evidence("auth", "PUBLISH_PRIVATE"))
    assert not install(certification=None)
    assert not install(entitlement=None)
    assert not install(authorization=None)
    assert not install(organization_ref="other")
    assert not install(actor_ref="other")
    assert not install(now=NOW.replace(tzinfo=None))


def test_private_cross_organization_denied():
    listing = replace(L, visibility=Visibility.PRIVATE)
    request = replace(I, organization_ref="other")
    def other(ref, purpose):
        return replace(evidence(ref, purpose), organization_ref="other")
    assert not can_install(P, R, listing, request, actor_ref="actor", organization_ref="other",
                           certification=other("cert", "CERTIFY_RELEASE"),
                           entitlement=other("license", "ENTITLE_INSTALL"),
                           authorization=other("auth", "AUTHORIZE_INSTALL"), now=NOW)
