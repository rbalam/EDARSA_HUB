#!/usr/bin/env python3
"""Check consumer_regression_tests: corre las suites sugeridas por impact_analysis y separa fallas nuevas de preexistentes."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

MAX_SUITES = 25
FAILED_RE = re.compile(r"^FAILED (\S+?)(?: - |$)", re.M)
GIT_ENV = {"GIT_OPTIONAL_LOCKS": "0", "PATH": "/usr/bin:/bin"}


def _pytest(root: Path, targets: list[str], timeout: int) -> tuple[int, list[str], str]:
    backend = root / "backend"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(backend), str(root), str(backend / "tests")]), "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rf", *targets],
                          cwd=backend, capture_output=True, text=True, check=False, timeout=timeout, env=env)
    out = proc.stdout + proc.stderr
    return proc.returncode, sorted(set(FAILED_RE.findall(out))), out[-4000:]


def _base_tree(repo: Path, base_sha: str, dest: Path) -> None:
    clone = subprocess.run(["git", "clone", "-q", "--shared", "--no-checkout", str(repo), str(dest)],
                           capture_output=True, check=False, timeout=180, env=GIT_ENV)
    checkout = clone.returncode == 0 and subprocess.run(
        ["git", "-C", str(dest), "checkout", "-q", "--detach", base_sha],
        capture_output=True, check=False, timeout=180, env=GIT_ENV).returncode == 0
    if not checkout:
        raise ValueError("BASE_CHECKOUT_UNAVAILABLE")
    env_file = repo / "backend" / ".env"
    if env_file.is_file():
        shutil.copy2(env_file, dest / "backend" / ".env")


def run(repo: Path, base_sha: str | None, paths: list[str], timeout: int = 900) -> dict[str, Any]:
    suites = [p[len("backend/"):] if p.startswith("backend/") else p for p in paths if p.endswith(".py")]
    suites = [s for s in dict.fromkeys(suites) if (repo / "backend" / s).is_file()][:MAX_SUITES]
    if not suites:
        return {"status": "PASS", "mode": "CONSUMER_REGRESSION_TESTS", "executed": [], "result": "NOT_REQUIRED",
                "new_failures": [], "preexisting_failures": []}
    code, failed, tail = _pytest(repo, suites, timeout)
    if code not in (0, 1):
        return {"status": "FAIL", "mode": "CONSUMER_REGRESSION_TESTS", "executed": suites, "result": "PYTEST_ERROR",
                "returncode": code, "output_tail": tail, "new_failures": [], "preexisting_failures": []}
    pre: list[str] = []
    new = list(failed)
    if failed and base_sha:
        with tempfile.TemporaryDirectory(prefix="edarsahub-consumer-base-") as tmp:
            base_root = Path(tmp) / "base"
            _base_tree(repo, base_sha, base_root)
            existing = [f for f in failed if (base_root / "backend" / f.split("::")[0]).is_file()]
            base_code, base_failed, base_tail = _pytest(base_root, existing, timeout) if existing else (0, [], "")
            if base_code not in (0, 1):
                return {"status": "FAIL", "mode": "CONSUMER_REGRESSION_TESTS", "executed": suites,
                        "result": "BASE_UNAVAILABLE", "returncode": base_code, "output_tail": base_tail,
                        "new_failures": failed, "preexisting_failures": []}
            pre = sorted(set(failed) & set(base_failed))
            new = sorted(set(failed) - set(base_failed))
    return {"status": "FAIL" if new else "PASS", "mode": "CONSUMER_REGRESSION_TESTS", "executed": suites,
            "result": "NEW_FAILURES" if new else ("ONLY_PREEXISTING_FAILURES" if pre else "ALL_PASSED"),
            "new_failures": new, "preexisting_failures": pre, "truncated_to": MAX_SUITES}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--base-sha")
    parser.add_argument("--paths-json", required=True)
    args = parser.parse_args()
    try:
        result = run(Path(args.repo_root).resolve(), args.base_sha, json.loads(args.paths_json))
    except Exception as exc:
        print(json.dumps({"status": "FAIL", "error": f"{type(exc).__name__}:{exc}"}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
