from pathlib import Path


def test_mobile_layout_contract():
    s = (Path(__file__).resolve().parents[2] / 'frontend/src/pages/Layout.js').read_text()
    assert 'desktopViewport && desktopSidebarCollapsed' in s
    assert "matchMedia('(min-width: 1024px)')" in s
    assert 'w-80 max-w-full' in s
    assert 'top-16 bottom-0 lg:top-0' in s
    assert 'aria-expanded={sidebarOpen}' in s
    assert '[location.pathname, desktopViewport]' in s
    assert 'collapsed={sidebarCollapsed}' in s
