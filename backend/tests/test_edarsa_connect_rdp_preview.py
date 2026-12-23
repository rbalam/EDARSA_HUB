import asyncio
from pathlib import Path
import pytest
from fastapi import HTTPException
from modules.integrations_center.routes import router, rdp_preview

class RequestStub:
    def __init__(self, body):
        self.body = body
    async def stream(self):
        yield self.body

def run(body):
    return asyncio.run(rdp_preview(RequestStub(body), current_user={}))

def test_preview():
    r = run(b'{"address":"example.net:1379","port":1379}')
    assert r["data"] == {"host":"example.net","port":1379,"port_source":"address"}
    assert r["meta"] == {"read_only":True,"persisted":False,"connectivity_verified":False}

@pytest.mark.parametrize("body,code", [(b'{"address":"example.net","password":"hidden"}',400),(b'{"address":"example.net","port":true}',400),(b'{"address":"user@example.net"}',400),(b'{"address":"example.net:1379","port":3389}',400),(b'[]',400),(b'x'*2049,413)])
def test_invalid(body,code):
    with pytest.raises(HTTPException) as exc:
        run(body)
    assert exc.value.status_code == code
    assert "hidden" not in str(exc.value.detail)

def test_contract():
    r = next(r for r in router.routes if r.path == "/integrations-center/remote-access/rdp-preview")
    assert r.methods == {"POST"}
    assert any(d.name == "current_user" for d in r.dependant.dependencies)
    root = Path(__file__).resolve().parents[2]
    source = (root / "backend/modules/integrations_center/routes.py").read_text()
    assert 'Depends(require_permission("SERVIDORES_VER"))' in source.split("async def rdp_preview(",1)[1].split("):",1)[0]
    assert "<RdpImportPreview />" in (root / "frontend/src/pages/Servidores.js").read_text()
