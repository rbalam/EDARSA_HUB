#!/usr/bin/env python3
"""Check static_lint (M2): ruff + oxlint sobre archivos cambiados; separa errores nuevos de preexistentes contra base_sha."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

PY_SUFFIXES = {".py"}
JS_SUFFIXES = {".js", ".jsx", ".ts", ".tsx"}
RUFF_SELECT = "F,E9"
OXLINT_CONFIG = {
    "env": {"browser": True, "node": True, "es2022": True, "jest": True},
    "rules": {"no-undef": "error", "react/jsx-no-undef": "error"},
}
GIT_ENV = {"GIT_OPTIONAL_LOCKS": "0", "PATH": "/usr/bin:/bin"}


def _tool(env_name: str, name: str, known: str) -> str | None:
    explicit = os.environ.get(env_name)
    if explicit and Path(explicit).is_file():
        return explicit
    found = shutil.which(name)
    if found:
        return found
    return known if Path(known).is_file() else None


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False, timeout=30, env=GIT_ENV)


def changed_paths(repo: Path, base_sha: str | None) -> list[str]:
    if not base_sha:
        return []
    proc = _git(repo, "diff", "--name-only", "--diff-filter=ACMR", base_sha, "HEAD")
    if proc.returncode != 0:
        raise ValueError("BASE_SHA_DIFF_UNAVAILABLE")
    return sorted({line.strip() for line in proc.stdout.decode().splitlines() if line.strip()})


def _safe(path: str) -> bool:
    p = Path(path)
    return bool(path) and not p.is_absolute() and ".." not in p.parts and (not p.parts or p.parts[0] != ".git")


def _ruff(tool: str, root: Path, files: list[str]) -> list[dict[str, Any]]:
    if not files:
        return []
    proc = subprocess.run([tool, "check", "--select", RUFF_SELECT, "--output-format", "json", "--no-cache", *files],
                          cwd=root, capture_output=True, text=True, check=False, timeout=180)
    items = json.loads(proc.stdout or "[]")
    return [{"tool": "ruff", "file": os.path.relpath(i.get("filename", ""), root), "code": i.get("code") or "E999",
             "message": i.get("message", ""), "line": (i.get("location") or {}).get("row")} for i in items]


def _oxlint(tool: str, root: Path, files: list[str]) -> list[dict[str, Any]]:
    if not files:
        return []
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as cfg:
        json.dump(OXLINT_CONFIG, cfg)
    try:
        proc = subprocess.run([tool, "-c", cfg.name, "-f", "json", *files], cwd=root, capture_output=True,
                              text=True, check=False, timeout=180)
    finally:
        os.unlink(cfg.name)
    data = json.loads(proc.stdout or "{}")
    out = []
    for d in data.get("diagnostics") or []:
        if d.get("severity") != "error":
            continue
        span = ((d.get("labels") or [{}])[0].get("span") or {})
        out.append({"tool": "oxlint", "file": os.path.relpath(str(Path(root, d.get("filename", ""))), root),
                    "code": d.get("code", ""), "message": d.get("message", ""), "line": span.get("line")})
    return out


def _base_copy(repo: Path, base_sha: str, files: list[str], dest: Path) -> list[str]:
    present = []
    for f in files:
        proc = _git(repo, "show", f"{base_sha}:{f}")
        if proc.returncode == 0:
            target = dest / f
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(proc.stdout)
            present.append(f)
    return present


def _key(item: dict[str, Any]) -> tuple:
    return (item["tool"], item["file"], item["code"], item["message"])


def run(repo: Path, base_sha: str | None, paths: list[str] | None) -> dict[str, Any]:
    files = [p for p in (paths if paths else changed_paths(repo, base_sha)) if _safe(p) and (repo / p).is_file()]
    py = [f for f in files if Path(f).suffix in PY_SUFFIXES]
    js = [f for f in files if Path(f).suffix in JS_SUFFIXES and f.startswith("frontend/")]
    tools = {"ruff": _tool("EDARSAHUB_RUFF_BIN", "ruff", "/opt/plugins-venv/bin/ruff"),
             "oxlint": _tool("EDARSAHUB_OXLINT_BIN", "oxlint", "/usr/bin/oxlint")}
    tool_status = {"ruff": "NOT_REQUIRED" if not py else ("EXECUTED" if tools["ruff"] else "UNAVAILABLE"),
                   "oxlint": "NOT_REQUIRED" if not js else ("EXECUTED" if tools["oxlint"] else "UNAVAILABLE")}
    head: list[dict[str, Any]] = []
    base: list[dict[str, Any]] = []
    if tools["ruff"] and py:
        head += _ruff(tools["ruff"], repo, py)
    if tools["oxlint"] and js:
        head += _oxlint(tools["oxlint"], repo, js)
    if base_sha and head:
        with tempfile.TemporaryDirectory(prefix="edarsahub-lint-base-") as tmp:
            root = Path(tmp)
            if tools["ruff"] and py:
                base += _ruff(tools["ruff"], root, _base_copy(repo, base_sha, py, root))
            if tools["oxlint"] and js:
                base += _oxlint(tools["oxlint"], root, _base_copy(repo, base_sha, js, root))
    budget = Counter(_key(b) for b in base)
    new, pre = [], []
    for item in head:
        k = _key(item)
        if budget[k] > 0:
            budget[k] -= 1
            pre.append(item)
        else:
            new.append(item)
    unavailable = [t for t, s in tool_status.items() if s == "UNAVAILABLE"]
    status = "FAIL" if new or unavailable else "PASS"
    return {"status": status, "mode": "READ_ONLY_STATIC_LINT", "base_sha": base_sha, "files": files,
            "tool_status": tool_status, "rules": {"ruff": RUFF_SELECT, "oxlint": sorted(OXLINT_CONFIG["rules"])},
            "new_errors": new[:200], "preexisting_errors": pre[:200],
            "summary": {"new": len(new), "preexisting": len(pre), "unavailable_tools": unavailable}}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--base-sha")
    parser.add_argument("--paths-json")
    args = parser.parse_args()
    try:
        paths = json.loads(args.paths_json) if args.paths_json else None
        result = run(Path(args.repo_root).resolve(), args.base_sha, paths)
    except Exception as exc:
        print(json.dumps({"status": "FAIL", "error": f"{type(exc).__name__}:{exc}"}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
