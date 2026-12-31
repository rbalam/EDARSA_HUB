#!/usr/bin/env python3
"""Check impact_analysis (M2.1): consumidores de los archivos cambiados. Solo lectura; no ejecuta código del repositorio."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path
from typing import Any

MAX_FILE_BYTES = 1_500_000
SCAN_ROOTS = ("backend/modules", "backend/core", "backend/routes", "frontend/src", "tools/mirror_sync", "core")
SKIP_PARTS = {"node_modules", "__pycache__", "build", "dist", ".git", "tests"}
TABLE_RE = re.compile(r"(?:\bdbo\.\[?|\b(?:FROM|JOIN|UPDATE|INTO)\s+\[?)([A-Z][A-Za-z0-9]*_[A-Za-z0-9_]{2,80})\]?")
ROUTE_RE = re.compile(r"@(?:router|app)\.(?:get|post|put|patch|delete)\(\s*[\"']([^\"']+)[\"']")
PREFIX_RE = re.compile(r"APIRouter\([^)]*prefix\s*=\s*[\"']([^\"']+)[\"']")
SHARED_CONTRACTS = {
    "SERVER_REGISTRY": ("server_registry", "servidores", "api_connections", "empresaservidor", "servidor_api"),
    "CATALOGOS": ("catalogo", "catalog"),
    "RBAC": ("rbac", "permisos", "usuario_roles", "usuario_permisos"),
    "FECHAS_FILTROS": ("date_range", "fecha_inicio", "rango_fechas", "filters", "filtros"),
    "SCHEDULER": ("scheduler",),
    "SINCRONIZADORES": ("sync_", "_sync", "sincroniz"),
    "DASHBOARDS_INFORMES": ("dashboard", "tablero", "reporte", "bsc", "kpi"),
    "FINANZAS_CONTABILIDAD": ("finanzas", "contab", "poliza", "costos", "cxp", "cxc"),
}
GIT_ENV = {"GIT_OPTIONAL_LOCKS": "0", "PATH": "/usr/bin:/bin"}
CODE_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx"}


def domain_of(path: str) -> str:
    parts = Path(path).parts
    if len(parts) >= 3 and parts[:2] == ("backend", "modules"):
        return parts[2].upper()
    if parts[:2] in {("backend", "core"), ("core", "rbac")} or parts[:1] == ("core",):
        return "CORE"
    if parts[:2] == ("tools", "mirror_sync"):
        return "WORKER_CONTROL_PLANE"
    if len(parts) >= 4 and parts[:3] == ("frontend", "src", "pages"):
        return "FRONTEND:" + Path(parts[3]).stem.split(".")[0].upper()
    if len(parts) >= 4 and parts[:3] == ("frontend", "src", "components"):
        return "FRONTEND:" + Path(parts[3]).stem.upper()
    return (parts[0] if parts else "ROOT").upper()


def _read(path: Path) -> str:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _corpus(repo: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for root in SCAN_ROOTS:
        base = repo / root
        if not base.is_dir():
            continue
        for p in base.rglob("*"):
            if p.suffix not in {".py", ".js", ".jsx", ".ts", ".tsx"} or SKIP_PARTS & set(p.parts):
                continue
            files[str(p.relative_to(repo))] = _read(p)
    return files


def _module_name(path: str) -> str | None:
    p = Path(path)
    if p.suffix != ".py":
        return None
    parts = list(p.with_suffix("").parts)
    if parts[:1] == ["backend"]:
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) if parts else None


def _routes(text: str) -> list[str]:
    prefixes = PREFIX_RE.findall(text) or [""]
    out = set()
    for prefix in prefixes:
        for route in ROUTE_RE.findall(text):
            full = (prefix.rstrip("/") + "/" + route.lstrip("/")).rstrip("/")
            static = re.split(r"\{", full)[0].rstrip("/")
            if len(static.strip("/")) >= 3:
                out.add(static)
    return sorted(out)


def _changed(repo: Path, base_sha: str | None) -> list[str]:
    if not base_sha:
        return []
    proc = subprocess.run(["git", "-C", str(repo), "diff", "--name-only", base_sha, "HEAD"], capture_output=True,
                          text=True, check=False, timeout=30, env=GIT_ENV)
    if proc.returncode != 0:
        raise ValueError("BASE_SHA_DIFF_UNAVAILABLE")
    return sorted({line.strip() for line in proc.stdout.splitlines() if line.strip()})


def analyze(repo: Path, changed: list[str]) -> dict[str, Any]:
    corpus = _corpus(repo)
    changed = [c for c in changed if (repo / c).is_file()]
    consumers: dict[str, dict[str, set]] = {}
    shared: set[str] = set()
    tables_by_change: dict[str, list[str]] = {}
    routes_by_change: dict[str, list[str]] = {}

    def add(file: str, reason: str) -> None:
        if file in changed:
            return
        entry = consumers.setdefault(domain_of(file), {"files": set(), "reasons": set()})
        entry["files"].add(file)
        entry["reasons"].add(reason)

    for path in changed:
        if Path(path).suffix not in CODE_SUFFIXES:
            continue
        text = _read(repo / path)
        low = (path + "\n" + text).lower()
        shared |= {k for k, words in SHARED_CONTRACTS.items() if any(w in low for w in words)}
        module = _module_name(path)
        if module:
            pattern = re.compile(rf"(?:from\s+{re.escape(module)}\s+import|import\s+{re.escape(module)}\b)")
            for f, t in corpus.items():
                if pattern.search(t):
                    add(f, f"IMPORT:{module}")
        tables = sorted(set(TABLE_RE.findall(text)))
        tables_by_change[path] = tables
        for table in tables:
            needle = re.compile(rf"\b{re.escape(table)}\b")
            for f, t in corpus.items():
                if f != path and needle.search(t):
                    add(f, f"TABLA:{table}")
        routes = _routes(text) if path.endswith(".py") else []
        routes_by_change[path] = routes
        for route in routes:
            for f, t in corpus.items():
                if f.startswith("frontend/") and route in t:
                    add(f, f"ENDPOINT:{route}")
    tests = sorted({str(p.relative_to(repo)) for p in (repo / "backend" / "tests").glob("test_*.py")
                    if any(token and token in _read(p) for token in
                           {(_module_name(c) or "") for c in changed} | {Path(c).stem for c in changed if Path(c).stem not in {"__init__", "routes", "service"}})}) if (repo / "backend" / "tests").is_dir() else []
    matrix = {d: {"files": sorted(v["files"])[:50], "file_count": len(v["files"]), "reasons": sorted(v["reasons"])[:30]}
              for d, v in sorted(consumers.items())}
    return {
        "status": "PASS",
        "mode": "READ_ONLY_IMPACT_ANALYSIS",
        "changed_files": changed,
        "changed_domains": sorted({domain_of(c) for c in changed}),
        "shared_contracts": sorted(shared),
        "tables_by_change": tables_by_change,
        "routes_by_change": routes_by_change,
        "consumer_matrix": matrix,
        "consumer_domains": sorted(matrix),
        "suggested_regression_tests": tests[:100],
        "functional_validation_required": sorted(matrix),
        "limitations": ["Análisis estático: no detecta consumo por SQL dinámico, rutas construidas en tiempo de ejecución ni efectos de datos compartidos."],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--base-sha")
    parser.add_argument("--paths-json")
    args = parser.parse_args()
    try:
        repo = Path(args.repo_root).resolve()
        paths = json.loads(args.paths_json) if args.paths_json else _changed(repo, args.base_sha)
        safe = [p for p in paths if isinstance(p, str) and not Path(p).is_absolute() and ".." not in Path(p).parts]
        result = analyze(repo, safe)
    except Exception as exc:
        print(json.dumps({"status": "FAIL", "error": f"{type(exc).__name__}:{exc}"}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
