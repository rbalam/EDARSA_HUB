from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"


def test_bos_theme_contract():
    app = (SRC / "App.js").read_text(encoding="utf8")
    layout = (SRC / "pages/Layout.js").read_text(encoding="utf8")
    assert app.count("<ThemeProvider ") == 1
    assert 'storageKey="edarsahub.bos.theme"' in app and 'defaultTheme={initialBosTheme()}' in app
    assert "return 'original';" in app
    assert "sessionStorage.setItem('edarsahub.bos.theme'" in layout
    assert "sessionStorage.getItem('edarsahub.bos.theme')" in app
    assert 'aria-label="Apariencia"' in layout and "setTheme(event.target.value)" in layout
    for value in ("original", "system", "light", "dark"):
        assert f'<option value="{value}">' in layout
    nav = (SRC / "components/navigation/EnterpriseNavigationMenu.jsx").read_text(encoding="utf8")
    assert 'aria-current=' in nav and 'aria-expanded={groupExpanded}' in nav
    assert 'aria-expanded={sectionExpanded}' in nav


def test_bos_light_surfaces():
    css = (SRC / "index.css").read_text(encoding="utf8")
    light = css.split('html[data-bos-theme="light"],', 1)[1].split('html[data-bos-theme="dark"]', 1)[0]
    surfaces = light.split("}", 1)[0]
    assert 'main[data-testid="main-content"]' in surfaces
    assert 'color-scheme: only light;' in surfaces
    assert 'background-color: hsl(var(--background))' in surfaces
    assert 'color: hsl(var(--foreground))' in surfaces
    assert 'background-color: hsl(var(--card))' in light


def test_bos_dark_palette():
    css = (SRC / "index.css").read_text(encoding="utf8")
    assert '[data-bos-theme="original"]' not in css
    assert 'html[data-bos-theme="light"]' in css
    palette = css.split('html[data-bos-theme="dark"] {', 1)[1].split("}", 1)[0]
    for token in ("background", "foreground", "card", "popover", "ring", "input", "border", "chart-1"):
        assert "--" + token + ":" in palette

    assert "prefers-reduced-motion:reduce" in css
    assert ":focus-visible" in css
