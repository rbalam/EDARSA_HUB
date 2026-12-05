import asyncio
from pathlib import Path

import pytest
from modules.integrations_center.rdp_metadata_export import render_rdp
from modules.integrations_center.rdp_metadata_import import parse_rdp_metadata, RdpMetadataError
from modules.integrations_center.routes import router, rdp_export


@pytest.mark.parametrize("host,port", [("example.net",1379), ("192.0.2.1",3389), ("2001:db8::1",3390)])
def test_roundtrip(host, port):
    payload = render_rdp(host, port)
    parsed = parse_rdp_metadata(payload)
    assert (parsed.host, parsed.port) == (host, port)
    lines = payload.decode("utf-16").splitlines()
    assert len(lines) == 7
    assert "prompt for credentials:i:1" in lines
    assert "authentication level:i:2" in lines
    assert not any(line.startswith(("password", "username", "gateway", "alternate shell")) for line in lines)


@pytest.mark.parametrize("host,port", [("example.net\npassword 51:b:abc",3389), ("user@example.net",3389), ("example.net",0), ("example.net",True)])
def test_invalid(host,port):
    with pytest.raises(RdpMetadataError):
        render_rdp(host,port)


def test_route_and_response():
    class RequestStub:
        async def stream(self):
            yield b'{"address":"example.net","port":1379}'
    response = asyncio.run(rdp_export(RequestStub(), current_user={}))
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-disposition"] == 'attachment; filename="edarsa-remote.rdp"'
    assert parse_rdp_metadata(response.body).port == 1379
    route = next(r for r in router.routes if r.path == "/integrations-center/remote-access/rdp-export")
    assert route.methods == {"POST"}
    assert any(d.name == "current_user" for d in route.dependant.dependencies)
    root = Path(__file__).resolve().parents[2]
    assert 'Descargar configuración RDP' in (root / "frontend/src/components/RdpImportPreview.jsx").read_text()
