"""Conservative detection of legacy unit literals; matches require review.

Historical signatures are test-only sentinels, not the operational catalog.
"""
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
FORBIDDEN = (
    "130MID",
    "130QRO",
    "130° MERIDA",
    "130° QUERETARO",
    "LA ESTELAR",
    "CIENFUEGOS",
    "ORIGEN",
    "ESTELAR",
)
SOURCE_ROOTS = ("backend", "frontend/src")
SOURCE_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx"}
NON_RUNTIME_DIRS = {".git", "venv", ".venv", "__pycache__", "node_modules"}
EXCLUDED_PREFIXES = (
    ("backend", "tests"),
    ("backend", "tests_guardrails"),
    ("backend", "auditorias_p4"),
)


def scan_unit_literals(repo_root=REPO_ROOT):
    """Return deterministic review candidates; never exit during import."""
    root = Path(repo_root)
    hits = []
    for relative_root in SOURCE_ROOTS:
        source_root = root / relative_root
        if not source_root.is_dir():
            raise FileNotFoundError(f"Missing source root: {relative_root}")
        for path in sorted(source_root.rglob("*")):
            relative = path.relative_to(root)
            parts = relative.parts
            if any(part in NON_RUNTIME_DIRS for part in parts[:-1]):
                continue
            if any(parts[:len(prefix)] == prefix for prefix in EXCLUDED_PREFIXES):
                continue
            if not path.is_file() or path.suffix not in SOURCE_SUFFIXES:
                continue
            text = path.read_text(encoding="utf-8")
            for term in FORBIDDEN:
                if term in text:
                    hits.append((relative.as_posix(), term))
    return hits


def test_no_hardcode_unidades():
    hits = scan_unit_literals()
    assert not hits, (
        f"{len(hits)} coincidencias de unidades para revisión; primeras 300:\n"
        + "\n".join(f"{path}: {term}" for path, term in hits[:300])
    )


if __name__ == "__main__":
    test_no_hardcode_unidades()
    print("OK - sin coincidencias de unidades")
