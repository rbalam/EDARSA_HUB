import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BRIDGE = ROOT / "tools" / "mirror_sync" / "universal_job_bridge.py"
DISPATCHER = ROOT / "tools" / "mirror_sync" / "universal_job_dispatcher.py"

def load_bridge():
    spec = importlib.util.spec_from_file_location("gate6_bridge", BRIDGE)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod

def valid_job():
    return {
        "schema":"edarsahub.worker-job.v2",
        "job_id":"gate6-test-job",
        "target_repo":"rbalam/EDARSA_HUB",
        "target_branch":"Edarsahub_Desarrollo",
        "production_allowed":False,
        "objective":"test",
        "human_summary_language":"es",
        "mode":"SQL_MIGRATION_DEVELOPMENT",
        "actions":[],
        "migration_path":"backend/database/migrations/20260914_gate6.sql",
        "migration_sha256":"a"*64,
        "confirm_sql_migration":True,
        "preflight_audit_profile":"api_factory_persistence_state_v1",
        "post_audit_profile":"api_factory_persistence_state_v1",
    }

def test_bridge_accepts_named_audit_migration_contract():
    mod = load_bridge()
    assert mod.validate(valid_job()) == []

def test_bridge_rejects_inline_sql_and_command():
    mod = load_bridge()
    job = valid_job(); job["sql"] = "CREATE TABLE x(id int)"; job["command"] = "sqlcmd"
    errors = mod.validate(job)
    assert "SQL_MIGRATION_FORBIDDEN_FIELD:sql" in errors
    assert "SQL_MIGRATION_FORBIDDEN_FIELD:command" in errors

def test_bridge_rejects_inline_audit_checks():
    mod = load_bridge()
    q = {"type":"sql_readonly_audit","queries":[{"name":"identity","sql":"SELECT 1"}]}
    job = valid_job(); job["preflight_checks"]=[q]; job["checks"]=[q]
    assert "SQL_MIGRATION_INLINE_SQL_FORBIDDEN" in mod.validate(job)

def test_bridge_requires_named_pre_and_post_profiles():
    mod = load_bridge()
    job = valid_job(); job.pop("preflight_audit_profile"); job.pop("post_audit_profile")
    errors = mod.validate(job)
    assert "SQL_MIGRATION_PREFLIGHT_PROFILE_REQUIRED" in errors
    assert "SQL_MIGRATION_POST_PROFILE_REQUIRED" in errors

def test_bridge_rejects_noncanonical_path_and_bad_hash():
    mod = load_bridge()
    job = valid_job(); job["migration_path"]="../evil.sql"; job["migration_sha256"]="bad"
    errors = mod.validate(job)
    assert "SQL_MIGRATION_PATH_INVALID" in errors
    assert "SQL_MIGRATION_SHA256_INVALID" in errors

def test_dispatcher_contract_is_closed_and_ordered():
    text = DISPATCHER.read_text(encoding="utf-8")
    block = text.split("if mode == SQL_MIGRATION_DEVELOPMENT_MODE:",1)[1].split("if mode == MPRO_FULL_HISTORY_MODE:",1)[0]
    assert "build_readonly_audit_checks(preflight_profile)" in block
    assert "build_readonly_audit_checks(post_profile)" in block
    assert "SQL_MIGRATION_INLINE_SQL_FORBIDDEN" in block
    pre = block.index("for check in preflight_checks:")
    migration = block.index("sql_migration_development.py")
    post = block.index("for check in checks:")
    assert pre < migration < post
    assert "shell=True" not in block
    assert "--migration-path" in block
    assert "--migration-sha256" in block
    assert "--confirm" in block
    assert block.count("_revalidate_sql_migration_authorization(") == 2
    first_guard = block.index("_revalidate_sql_migration_authorization(")
    second_guard = block.index("_revalidate_sql_migration_authorization(", first_guard + 1)
    execution = block.index("execution = run(")
    assert first_guard < pre < second_guard < execution < post
    guard = text.split("def _revalidate_sql_migration_authorization(", 1)[1].split("\ndef ", 1)[0]
    assert 'job.get("confirm_use_existing_sql_writer") is not False' in guard
    assert "SQL_MIGRATION_CANONICAL_WRITER_FORBIDDEN" in guard
    assert "--allow-canonical-sql-writer" not in block
    assert "CERTIFIED_OPERATIONAL" in block

def test_dispatcher_does_not_touch_production_contract():
    text = DISPATCHER.read_text(encoding="utf-8")
    block = text.split("if mode == SQL_MIGRATION_DEVELOPMENT_MODE:",1)[1].split("if mode == MPRO_FULL_HISTORY_MODE:",1)[0]
    assert "Edarsahub_Produccion" not in block
    assert "production_allowed=True" not in block
