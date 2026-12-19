from pathlib import Path


def test_decorative_empty_state_icon():
    source = (Path(__file__).resolve().parents[2] / "frontend/src/components/recursos-humanos/shared/RhSharedComponents.jsx").read_text()
    assert "<Icon aria-hidden=\"true\" className=\"h-12 w-12 mx-auto mb-3 opacity-50\" />" in source
