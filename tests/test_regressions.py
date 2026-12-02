"""Regression tests for bugs found in the pipeline review (one test per bug)."""
import sqlite3

import pytest

from conftest import approve, execute_all, reject, run_to_execution_gate
from stlc.config.settings import parse_dotenv
from stlc.database.store import BOOT_TOKEN, Store, now_iso
from stlc.domain import models as m
from stlc.domain.enums import ArtifactType, ExecutionHealth as H, Gate, TestOutcome as O, WorkflowStatus as S
from stlc.services.execution.classifier import Classification
from stlc.services.execution.loop import evidence_belongs_to, index_raw_results, pick_worst
from stlc.services.execution.runner import RawResult, parse_junit
from support.fake_gateway import FakeGateway


# 1 ------------------------------------------------------------------------------------------------------------------------
def test_rerun_of_approved_version_can_still_repair_after_earlier_repairs(make):
    """Retry of Phase 3 re-runs the approved v1 while v2 already exists from the first run's repair."""
    gw = FakeGateway(behaviors={0: "pass", 1: "script_error"})
    ctx, orch, gw = make(gateway=gw)
    st = execute_all(ctx, orch)
    first = ctx.store.load(st.outcome)
    assert first.final_automation_version == 2
    reject(orch, Gate.PHASE_3, "run it again")                       # no AI refinement for Phase 3 -> BLOCKED_PHASE_3
    assert orch.state().status == S.BLOCKED_PHASE_3
    orch.retry_phase(Gate.PHASE_3, "")
    st = orch.advance()
    out = ctx.store.load(st.outcome)
    assert [h.status.value for h in out.repair_history] == ["REPAIRED"]   # used to be "repair agent unavailable"
    assert out.final_automation_version == 3
    v3 = ctx.store.get_artifact("AUT-001", 3).model()
    assert v3.version == 3 and v3.workspace_dir.endswith("v3")
    assert not ctx.automation.verify_integrity(v3)                   # DB version and folder agree


# 2 ------------------------------------------------------------------------------------------------------------------------
def test_failing_parameter_set_is_not_hidden_by_a_later_passing_one():
    results = [RawResult("tests/test_a.py", "test_x", "failed", message="assert 1 == 2"),
               RawResult("tests/test_a.py", "test_x", "passed")]
    raw_by, by_fn = index_raw_results(results)
    assert raw_by[("tests/test_a.py", "test_x")].outcome == "failed"
    assert by_fn["test_x"].outcome == "failed"


# 3 ------------------------------------------------------------------------------------------------------------------------
def test_skipped_function_does_not_hide_a_failed_one():
    skipped = (Classification(O.SKIPPED, H.OK, "skip"), None, ("f", "a", "s"))
    failed = (Classification(O.FAILED, H.OK, "assert"), None, ("f", "b", "s"))
    passed = (Classification(O.PASSED, H.OK, "ok"), None, ("f", "c", "s"))
    assert pick_worst([passed, skipped, failed]) is failed
    assert pick_worst([passed, skipped]) is skipped


# 4 ------------------------------------------------------------------------------------------------------------------------
def test_leftover_folder_from_a_crashed_generation_does_not_block_resume(make):
    ctx, orch, _ = make()
    leftover = ctx.settings.artifacts_dir / "automation" / "AUT-001" / "v1"
    leftover.mkdir(parents=True)
    (leftover / "junk.txt").write_text("half-written")
    st = run_to_execution_gate(ctx, orch)
    assert st.status == S.WAITING_FOR_AUTOMATION_EXECUTION_APPROVAL
    assert not (leftover / "junk.txt").exists()


# 5 ------------------------------------------------------------------------------------------------------------------------
def test_crash_between_approval_and_transition_leaves_nothing_half_done(make, monkeypatch):
    ctx, orch, _ = make()
    run_to_execution_gate(ctx, orch)
    real = ctx.store.set_workflow

    def boom(state):
        raise RuntimeError("process died")
    monkeypatch.setattr(ctx.store, "set_workflow", boom)
    with pytest.raises(RuntimeError):
        approve(orch, Gate.PHASE_3_PRE_EXEC)
    monkeypatch.setattr(ctx.store, "set_workflow", real)
    assert not [a for a in ctx.store.list_approvals() if a.gate == Gate.PHASE_3_PRE_EXEC]   # rolled back together
    st = approve(orch, Gate.PHASE_3_PRE_EXEC)                                                # the gate still works
    assert st.status == S.EXECUTION_AND_BOUNDED_SELF_HEALING


# 6 ------------------------------------------------------------------------------------------------------------------------
def test_closure_flaky_list_ignores_repairs_from_other_cycles(make):
    ctx, orch, _ = make()
    execute_all(ctx, orch)
    ctx.store.save_repair(m.RepairRequest(repair_request_id="REP-999", failure_category=H.FLAKY_TEST, summary="old cycle",
                                          test_case_id="TC-999", automation_id="AUT-000", automation_version=1, run_id="RUN-000",
                                          script_path="tests/test_old.py"))
    approve(orch, Gate.PHASE_3)
    st = orch.advance()
    report = ctx.store.load(st.report)
    assert "TC-999" not in report.flaky_tests


# 7 ------------------------------------------------------------------------------------------------------------------------
def test_job_of_another_live_process_blocks_and_a_dead_one_is_reaped(tmp_path):
    s = Store(tmp_path / "j.sqlite3")
    s.init()
    with sqlite3.connect(tmp_path / "j.sqlite3") as c:
        c.execute("INSERT INTO jobs(kind, status, owner, started_at, heartbeat) VALUES ('cli','RUNNING','other-process',?,?)",
                  (now_iso(), now_iso()))
    assert s.start_job("ui") is None and s.running_job() is not None        # live CLI job: the dashboard must wait
    with sqlite3.connect(tmp_path / "j.sqlite3") as c:
        c.execute("UPDATE jobs SET heartbeat='2000-01-01T00:00:00+00:00' WHERE owner='other-process'")
    job = s.start_job("ui")
    assert job is not None and s.running_job()["owner"] == BOOT_TOKEN       # dead process: reaped


def test_old_database_without_heartbeat_column_is_migrated(tmp_path):
    db = tmp_path / "old.sqlite3"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, status TEXT NOT NULL, owner TEXT NOT NULL, "
                  "started_at TEXT NOT NULL, finished_at TEXT, error TEXT)")
    s = Store(db)
    s.init()
    assert s.start_job("x") is not None


# minor ---------------------------------------------------------------------------------------------------------------------
def test_evidence_matching_uses_the_whole_test_name():
    assert evidence_belongs_to("/r/evidence/test-login.aria.txt", "test_login")
    assert evidence_belongs_to("/r/evidence/tests-test-a-py-test-login-chromium/trace.zip", "test_login")
    assert not evidence_belongs_to("/r/evidence/test-login-admin.aria.txt", "test_login")
    assert not evidence_belongs_to("/r/evidence/tests-test-a-py-test-login-admin-chromium/trace.zip", "test_login")


def test_assertion_failure_wins_over_a_teardown_error(tmp_path):
    junit = tmp_path / "junit.xml"
    junit.write_text('<testsuites><testsuite><testcase classname="tests.test_a" name="test_x">'
                     '<failure message="assert 200 == 201">E assert 200 == 201</failure>'
                     '<error message="failed on teardown with NameError">NameError</error></testcase></testsuite></testsuites>')
    (r,) = parse_junit(junit)
    assert r.outcome == "failed" and r.message == "assert 200 == 201" and "teardown" in r.trace


def test_dotenv_keeps_quoted_values_with_hash(tmp_path):
    f = tmp_path / ".env"
    f.write_text('A="ab #cd"\nB=plain # comment\nexport C=1\n')
    assert parse_dotenv(f) == {"A": "ab #cd", "B": "plain", "C": "1"}


def test_unexpected_discovery_output_does_not_crash(settings):
    from stlc.services.automation.discovery import run_discovery
    import sys
    cfg = m.ProjectConfig(web_base_url="http://localhost:1", authorized_to_test=True, non_production_confirmed=True, allow_ui_discovery=True)
    text, err = run_discovery(cfg, settings, command=[sys.executable, "-c", "print('[1, 2]')"])
    assert text == "" and "unexpected" in err
    text, err = run_discovery(cfg, settings, command=[sys.executable, "-c", "print('{\"pages\": [{\"url\": \"u\"}]}')"])
    assert "u" in text


def test_llm_overload_is_retried_but_quota_and_guardrail_errors_are_not():
    from stlc.agents.gateway import call_with_retry, friendly_error
    slept, tries = [], []

    def flaky():
        tries.append(1)
        if len(tries) < 3:
            raise RuntimeError("Task execution failed: 503 UNAVAILABLE. This model is currently experiencing high demand.")
        return "ok"
    assert call_with_retry(flaky, sleep=slept.append) == "ok" and len(tries) == 3 and slept == [20, 60]

    for msg in ("429 RESOURCE_EXHAUSTED quota", "Task failed guardrail validation after 1 retries", "401 invalid api key"):
        tries.clear()

        def bad(m=msg):
            tries.append(1)
            raise RuntimeError(m)
        with pytest.raises(RuntimeError):
            call_with_retry(bad, sleep=slept.append)
        assert len(tries) == 1

    def always():
        raise RuntimeError("503 UNAVAILABLE high demand")
    with pytest.raises(RuntimeError) as e:
        call_with_retry(always, sleep=lambda s: None)
    assert "temporarily overloaded" in friendly_error(e.value, [])
