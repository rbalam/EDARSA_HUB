from pathlib import Path


def test_decorative_empty_state_icon():
    source = (Path(__file__).resolve().parents[2] / "frontend/src/components/compras/AutorizacionComprasComponents.jsx").read_text()
    assert "<Icon aria-hidden=\"true\" className=\"w-12 h-12 mx-auto text-zinc-300 mb-4\" />" in source
