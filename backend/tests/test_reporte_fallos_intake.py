import json
from io import BytesIO
from uuid import uuid4
from pathlib import Path
import sys
import pytest
from PIL import Image, PngImagePlugin

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from modules.reporte_fallos.intake import receive
finally:
    sys.path.pop(0)


def params():
    return dict(report=json.dumps(dict(action="abrir", actual="error", expected="lista",
                                       blocked=False, events=[dict(kind="js", ageMs=8)])),
                request_id=str(uuid4()), trusted_scope=dict(user_id=1, empresa_id=2, sucursal_id=3),
                permitted=True, images=[])


def test_private_image():
    raw = BytesIO()
    tags = PngImagePlugin.PngInfo()
    tags.add_text("Comment", "private-test-value")
    Image.new("RGB", (8, 8)).save(raw, format="PNG", pnginfo=tags)
    args = params()
    args["images"] = [raw.getvalue()]
    saved = {}
    def persist(key, data):
        saved[key] = data
        return 41
    assert receive(**args, persist_once=persist) == {"id": "41"}
    image = saved[args["request_id"]]["images"][0]
    assert b"private-test-value" not in image
    assert Image.open(BytesIO(image)).format == "JPEG"


@pytest.mark.parametrize("patch", [dict(images=[b"fake"]), dict(request_id="bad"),
    dict(permitted=False), dict(trusted_scope={}), dict(report="x"*16385)])
def test_invalid_never_persisted(patch):
    args = params()
    args.update(patch)
    with pytest.raises((ValueError, PermissionError)):
        receive(**args, persist_once=lambda *_: pytest.fail("Unexpected write"))


def test_missing_receipt():
    with pytest.raises(RuntimeError):
        receive(**params(), persist_once=lambda *_: None)
