from pathlib import Path


def test_breadcrumb_keyboard_focus_contract():
    source = (Path(__file__).resolve().parents[2] / 'frontend/src/components/ui/breadcrumb.jsx').read_text()
    assert 'hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring' in source
    assert 'aria-current="page"' in source
    assert 'const Comp = asChild ? Slot : "a"' in source
