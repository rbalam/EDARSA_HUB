from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "frontend/src/components/reporteFallos"

def test_ui_contract():
    ui = (ROOT / "ReporteFallos.jsx").read_text(encoding="utf8")
    for token in ("onPaste=", "onDrop=", "2097152", "URL.revokeObjectURL", "buffer.snapshot()", "lock.current", "result.id"):
        assert token in ui

def test_telemetry_contract():
    js = (ROOT / "telemetria.js").read_text(encoding="utf8")
    assert "60000" in js and "slice(-30)" in js
    assert js.count("addEventListener") == js.count("removeEventListener") == 3
    for token in ("localStorage","sessionStorage","cookie","keydown","fetch(","clipboard","stack"):
        assert token not in js
