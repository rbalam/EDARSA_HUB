from pathlib import Path
from modules.integrations_center.communications_routes import router,_safe_doc

def test_gate5d_generic_routes_are_provider_neutral():
 paths={route.path for route in router.routes}; required={'/communications/configs','/communications/templates','/communications/providers','/communications/queue','/communications/logs'}; assert required <= paths; assert all('twilio' not in p.lower() and 'whatsapp' not in p.lower() for p in paths)

def test_gate5d_generic_routes_require_canonical_permissions():
 source=(Path(__file__).parents[1]/'modules/integrations_center/communications_routes.py').read_text(encoding='utf-8'); assert 'NOTIFICACIONES_VER' in source; assert 'NOTIFICACIONES_CONFIGURAR' in source

def test_gate5d_generic_routes_never_return_secrets():
 safe=_safe_doc({'provider':'x','token':'a','auth_token':'b','api_key':'c','password':'d','secret_ref':'e','normal':'ok'}); assert safe=={'provider':'x','normal':'ok'}

def test_gate5d_route_module_uses_sql_repository_alias():
 source=(Path(__file__).parents[1]/'modules/integrations_center/communications_routes.py').read_text(encoding='utf-8'); assert 'NotificationRepository' in source; assert 'pymongo' not in source.lower(); assert 'StubDatabase' not in source


def test_cyc_m13_communications_rejects_inline_secrets():
    import pytest
    from fastapi import HTTPException
    from modules.integrations_center.communications_routes import _reject_secret_fields

    marker = "synthetic_cyc_m13_write"
    for payload in (
        {"password": marker},
        {"api_key": marker},
        {"settings": {"password": marker}},
        {"providers": [{"api_key": marker}]},
        {"metadata": {"headers": {"AUTHORIZATION": marker}}},
        {"channels": [{"headers": {"X-Api-Key": marker}}]},
    ):
        with pytest.raises(HTTPException) as caught:
            _reject_secret_fields(payload)
        assert caught.value.status_code in (400, 422)
        assert marker not in repr(caught.value.detail)


def test_cyc_m13_communications_allows_non_secret_metadata():
    from modules.integrations_center.communications_routes import _reject_secret_fields

    _reject_secret_fields({"name": "Canal de prueba", "enabled": False})


def test_cyc_m13_communications_nested_projection_does_not_leak():
    from modules.integrations_center.communications_routes import _safe_doc

    marker = "synthetic_cyc_m13_read"
    for nested in (
        {"settings": {"password": marker}},
        {"providers": [{"api_key": marker}]},
        {"metadata": {"headers": {"Authorization": "Bearer " + marker}}},
        {"channels": [{"headers": {"X-Api-Key": marker}}]},
    ):
        projected = _safe_doc({"name": "Canal de prueba", **nested})
        assert isinstance(projected, dict)
        assert marker not in repr(projected)
        assert projected["name"] == "Canal de prueba"


def test_cyc_m13_nested_projection_preserves_metadata_without_mutation():
    from modules.integrations_center.communications_routes import _safe_doc

    provider = {"enabled": False, "api_key_configured": True, "api_key": "synthetic_m13"}
    result = _safe_doc({"providers": [provider]})
    assert result["providers"] == [{"enabled": False, "api_key_configured": True}]
    assert provider["api_key"] == "synthetic_m13"
