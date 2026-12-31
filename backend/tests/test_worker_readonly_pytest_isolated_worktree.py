"""Contract tests for M4 Gate 3: READ_ONLY pytest executes in an ephemeral clean detached worktree when /app is dirty."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DISPATCHER = ROOT / "tools" / "mirror_sync" / "universal_job_dispatcher.py"


def test_dispatcher_isolates_readonly_pytest_at_exact_base_sha_under_dirty_shared_checkout():
    src = DISPATCHER.read_text(encoding="utf-8")
    assert "edarsahub-ro-pytest-" in src
    assert 'git("worktree", "add", "--detach", str(ro_wt), base_sha, cwd=ROOT, check=False)' in src
    assert 'check_result["isolated_readonly_worktree"] = True' in src
    assert 'git("worktree", "remove", "--force", str(ro_wt), cwd=ROOT, check=False)' in src
    assert "READONLY_PYTEST_REVISION_MISMATCH:" in src
    assert "if wt_head != base_sha or wt_dirty:" in src
