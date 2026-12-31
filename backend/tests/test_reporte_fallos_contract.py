import runpy
from pathlib import Path
import pytest

validate = runpy.run_path(str(Path(__file__).resolve().parents[1] / "modules/reporte_fallos/contract.py"))["validate_report"]

def call(data=None, **kw):
    args = dict(trusted_scope=dict(user_id=1, empresa_id=2, sucursal_id=3),
                permitted=True, images=[], sanitize_image=lambda _: b"clean")
    args.update(kw)
    return validate(dict(action="Guardar", actual="Error", expected="Guardado",
                         blocked=True, events=[], **{}) | (data or {}), **args)

def test_ok():
    assert call(images=[b"raw"])["images"] == [b"clean"]
    assert call({"events":[{"kind":"js","ageMs":60000}]})["scope"]["empresa_id"] == 2

@pytest.mark.parametrize("data", [{"user_id":9},{"actual":"Bearer abc"},{"blocked":1},
    {"events":[{"kind":"js","ageMs":60001}]},{"events":[{"kind":"js","ageMs":1,"url":"x"}]}])
def test_reject(data):
    with pytest.raises(ValueError):
        call(data)

def test_scope_and_images():
    with pytest.raises(PermissionError):
        call(permitted=False)
    with pytest.raises(PermissionError):
        call(trusted_scope={})
    for images in ([b"x"]*4,[b"x"*2097153],[b""]):
        with pytest.raises(ValueError):
            call(images=images)
