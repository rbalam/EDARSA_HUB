"""M4 — Convergencia Git/Worker/MCP para Worker Console. Solo lectura: detecta desviaciones, nunca publica ni corrige."""
from __future__ import annotations

import os
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlparse

from .governance_review import REPO_ROOT, STATE_ROOT

BRANCH = "Edarsahub_Desarrollo"
PLATFORM_MANAGED = {".emergent/system_deps.txt"}
GIT_ENV = {"GIT_OPTIONAL_LOCKS": "0", "PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/root")}


def _git_raw(*args: str) -> str:
    proc = subprocess.run(["git", "-C", str(REPO_ROOT), *args], capture_output=True, text=True, check=False,
                          timeout=20, env=GIT_ENV)
    return proc.stdout.rstrip("\r\n") if proc.returncode == 0 else ""


def _git(*args: str) -> str:
    return _git_raw(*args).strip()


def classify_paths(paths: List[str]) -> str:
    if not paths:
        return "NINGUNO"
    return "SOLO_PLATAFORMA" if all(p in PLATFORM_MANAGED for p in paths) else "NO_REVISADO"


def _lock_holders(lock: Path) -> List[int]:
    holders = []
    target = str(lock.resolve()) if lock.exists() else str(lock)
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            for fd in (proc / "fd").iterdir():
                if os.readlink(fd) == target:
                    holders.append(int(proc.name))
                    break
        except OSError:
            continue
    return holders


def lock_state(lock: Path) -> Dict[str, Any]:
    if not lock.exists():
        return {"present": False, "state": "LIBRE"}
    age = int(time.time() - lock.stat().st_mtime)
    holders = _lock_holders(lock)
    state = "ACTIVO" if holders or age < 120 else "ABANDONADO_CANDIDATO"
    return {"present": True, "age_seconds": age, "size": lock.stat().st_size, "holders": holders, "state": state,
            "action": "Mover a evidencia con revisión humana; nunca borrar" if state == "ABANDONADO_CANDIDATO" else None}


def _mcp_upstream() -> Dict[str, Any]:
    url = os.environ.get("EDARSAHUB_MCP_UPSTREAM_URL")
    if not url:
        return {"configured": False, "state": "NO_CONFIGURADO"}
    parsed = urlparse(url)
    try:
        with socket.create_connection((parsed.hostname, parsed.port or 80), timeout=2):
            return {"configured": True, "state": "DISPONIBLE", "host": parsed.hostname, "port": parsed.port}
    except OSError:
        return {"configured": True, "state": "NO_DISPONIBLE", "host": parsed.hostname, "port": parsed.port}


def _local_commits(origin: str) -> List[Dict[str, Any]]:
    out = []
    for sha in _git("rev-list", f"{origin}..HEAD").splitlines()[:20]:
        files = [f for f in _git("show", "--name-only", "--format=", sha).splitlines() if f]
        out.append({"sha": sha[:12], "author": _git("show", "-s", "--format=%ae", sha),
                    "subject": _git("show", "-s", "--format=%s", sha)[:120], "files": files[:20],
                    "classification": classify_paths(files)})
    return out


def verdict(local: List[Dict[str, Any]], behind: int, dirty_class: str, lock: Dict[str, Any]) -> str:
    if any(c["classification"] == "NO_REVISADO" for c in local) or dirty_class == "NO_REVISADO":
        return "DESVIACION_NO_REVISADA"
    if lock.get("state") == "ABANDONADO_CANDIDATO":
        return "BLOQUEO_ABANDONADO"
    if local or behind or dirty_class == "SOLO_PLATAFORMA":
        return "DESVIACION_PLATAFORMA"
    return "ALINEADO"


def convergence_status() -> Dict[str, Any]:
    origin = f"origin/{BRANCH}"
    head = _git("rev-parse", "HEAD")
    origin_sha = _git("rev-parse", origin)
    counts = (_git("rev-list", "--left-right", "--count", f"HEAD...{origin}") or "0 0").split()
    ahead, behind = int(counts[0]), int(counts[1])
    dirty = [line[3:] for line in _git_raw("status", "--porcelain=v1").splitlines() if len(line) > 3]
    local = _local_commits(origin) if ahead else []
    lock = lock_state(REPO_ROOT / ".git" / "index.lock")
    stale = sorted(p.name for p in STATE_ROOT.glob("git-writer.lock.stale.*"))
    processing = sorted(p.name for p in (STATE_ROOT / "processing").glob("*.json")) if (STATE_ROOT / "processing").is_dir() else []
    dirty_class = classify_paths(dirty)
    return {
        "head": head[:12], "origin": origin_sha[:12], "branch": BRANCH, "ahead": ahead, "behind": behind,
        "local_commits": local, "dirty_paths": dirty[:50], "dirty_classification": dirty_class,
        "index_lock": lock,
        "worker": {"processing": processing, "writer_lock_active": (STATE_ROOT / "git-writer.lock.d").exists(),
                   "stale_writer_locks": len(stale)},
        "mcp_upstream": _mcp_upstream(),
        "jarvis": {"runtime": "IN_PROCESS_BACKEND", "head": head[:12]},
        "verdict": verdict(local, behind, dirty_class, lock),
        "auto_publish": False,
    }
