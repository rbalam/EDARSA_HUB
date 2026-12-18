from pathlib import Path


def test_budget_request_ownership_contract():
    source = (Path(__file__).resolve().parents[2] / "frontend/src/components/comercial/PresupuestoVentasPanel.jsx").read_text()
    assert "abortRef.current?.abort()" in source
    assert "signal: controller.signal" in source
    assert source.count("if (abortRef.current !== controller || controller.signal.aborted) return;") == 2
    assert "if (abortRef.current === controller && !controller.signal.aborted) setLoading(false);" in source
    assert "return () => abortRef.current?.abort();" in source
