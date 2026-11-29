"""Hermetic contract tests for sealed Scheduler permission metadata."""
from modules.worker_ingress import semantic_capabilities as sem


PROFILE = "SCHEDULER_LOCK_PERMISSIONS_METADATA"


def test_scheduler_lock_profile_scope():
    profile = sem.sql_readonly_profiles()[PROFILE]
    assert profile.read_only is True
    assert profile.source == "EDARSAHUB"
    assert profile.login_policy == "HRLectura"
    assert set(profile.bounded_contexts) == {"SCHEDULER", "WORKER_CONTROL_PLANE"}


def test_scheduler_lock_profile_queries_are_fixed_and_read_only():
    profile = sem.sql_readonly_profiles()[PROFILE]
    assert profile.queries == (
        {
            "name": "scheduler_lock_identity",
            "sql": "SELECT DB_NAME() AS database_name, SUSER_SNAME() AS login_name, USER_NAME() AS database_user",
        },
        {
            "name": "scheduler_lock_visibility",
            "sql": "SELECT OBJECT_ID('dbo.Scheduler_DistributedLocks', 'U') AS object_id",
        },
        {
            "name": "scheduler_lock_effective_permissions",
            "sql": "SELECT permission_name, subentity_name FROM sys.fn_my_permissions('dbo.Scheduler_DistributedLocks', 'OBJECT') ORDER BY permission_name, subentity_name",
        },
    )
    for query in profile.queries:
        assert sem._validate_readonly_sql_query(query) == query
