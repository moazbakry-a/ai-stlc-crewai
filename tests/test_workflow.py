import pytest

from conftest import approve, execute_all, reject, run_to_execution_gate, start
from stlc.agents.protocol import AgentError
from stlc.database.store import StaleApprovalError
from stlc.flows.orchestrator import WorkflowError
from stlc.domain.enums import ArtifactType, Decision, Gate, TestOutcome as O, ExecutionHealth as H, WorkflowStatus as S
from support.fake_gateway import FakeGateway


def test_happy_path_end_to_end(make):
    ctx, orch, gw = make()
    st = start(ctx, orch)
    assert st.status == S.WAITING_FOR_PHASE_1_APPROVAL
    assert ctx.store.load(st.plan).baseline_version == 1
    approve(orch, Gate.PHASE_1)
    assert orch.state().status == S.TEST_DESIGN
    st = orch.advance()
    assert st.status == S.WAITING_FOR_PHASE_2_APPROVAL
    design = ctx.store.load(st.design)
    assert [t.id for t in design.test_cases] == ["TC-001", "TC-002", "TC-003", "TC-004"]      # collision-safe IDs replaced the AI's temporary ones
    approve(orch, Gate.PHASE_2)
    st = orch.advance()
    assert st.status == S.WAITING_FOR_AUTOMATION_EXECUTION_APPROVAL
    assert not ctx.store.list_artifacts(ArtifactType.EXECUTION_RUN), "nothing may run before the human authorises execution"
    approve(orch, Gate.PHASE_3_PRE_EXEC)
    st = orch.advance()
    assert st.status == S.WAITING_FOR_PHASE_3_APPROVAL
    outcome = ctx.store.load(st.outcome)
    assert outcome.totals.passed == 4 and outcome.totals.failed == 0 and not outcome.repair_history
    approve(orch, Gate.PHASE_3)
    st = orch.advance()
    assert st.status == S.WAITING_FOR_PHASE_4_APPROVAL
    approve(orch, Gate.PHASE_4)
    assert orch.state().status == S.COMPLETED
    exported = sorted(p.name for p in (ctx.settings.artifacts_dir / "reports").rglob("*") if p.is_file())
    for expected in ("closure_report.html", "closure_report.pdf", "closure_report.json", "closure_report.xlsx", "test_cases.csv", "coverage.csv", "execution_results.csv"):
        assert expected in exported
    assert any(n.startswith("RUN-") for n in exported)               # junit copies
    report = ctx.store.load(orch.state().report)
    assert report.narrative.recommendation.value == "GO"
    assert any(x.name == "Acceptance-criteria coverage" and x.value == "100.0%" for x in report.coverage_metrics)
    assert len(ctx.store.list_approvals()) >= 6
    assert ctx.store.list_links(link_type="AUTOMATED_BY") and ctx.store.list_links(link_type="EXECUTED_IN")


def test_readiness_one_clarification_one_reassessment_then_stop(make):
    ctx, orch, gw = make(gateway=FakeGateway(readiness=("BLOCKED", "BLOCKED")))
    st = start(ctx, orch)
    assert st.status == S.WAITING_FOR_CLARIFICATION
    st = orch.submit_clarification("The expected behaviour is Z.")
    assert st.status == S.REQUIREMENTS_REASSESSMENT
    st = orch.advance()
    assert st.status == S.BLOCKED_REQUIREMENTS
    assert gw.calls.count("assess_readiness") == 2               # never a third review
    with pytest.raises(WorkflowError):
        orch.submit_clarification("another try")                  # no second clarification cycle


def test_clarification_then_ready_continues(make):
    ctx, orch, gw = make(gateway=FakeGateway(readiness=("BLOCKED", "READY")))
    start(ctx, orch)
    orch.submit_clarification("Answer")
    assert orch.advance().status == S.WAITING_FOR_PHASE_1_APPROVAL


def test_rejection_gets_one_refinement_then_manual_block_then_retry(make):
    ctx, orch, gw = make()
    st = start(ctx, orch)
    first = st.plan
    st = reject(orch, Gate.PHASE_1, "Add more risks")
    assert st.status == S.TEST_PLAN_REFINEMENT
    st = orch.advance()
    assert st.status == S.WAITING_FOR_PHASE_1_APPROVAL and st.plan.artifact_id == first.artifact_id and st.plan.version == 2
    assert "Add more risks" in gw.feedback_seen["plan"] and "triage_feedback" in gw.calls
    assert ctx.store.load(first).version == 1                     # the rejected version is preserved
    st = reject(orch, Gate.PHASE_1, "Still wrong")
    assert st.status == S.BLOCKED_PHASE_1                         # only ONE automatic refinement
    assert gw.calls.count("create_test_plan") == 2
    orch.advance()
    assert gw.calls.count("create_test_plan") == 2                # blocked: no hidden retries
    st = orch.retry_phase(Gate.PHASE_1, "Focus on login", "me")
    assert st.status == S.TEST_PLAN_GENERATION
    assert orch.advance().status == S.WAITING_FOR_PHASE_1_APPROVAL


def test_stale_and_duplicate_approvals(make):
    ctx, orch, gw = make()
    st = start(ctx, orch)
    bad = st.plan.model_copy(update={"content_hash": "deadbeef"})
    with pytest.raises(StaleApprovalError):
        orch.decide(Gate.PHASE_1, bad, Decision.APPROVED, "rev", "")
    orch.decide(Gate.PHASE_1, st.plan, Decision.APPROVED, "rev", "")
    n = len(ctx.store.list_approvals())
    orch.decide(Gate.PHASE_1, st.plan, Decision.APPROVED, "rev", "")           # double click
    assert len(ctx.store.list_approvals()) == n and orch.state().status == S.TEST_DESIGN


def test_rejection_requires_comments(make):
    ctx, orch, gw = make()
    st = start(ctx, orch)
    with pytest.raises(ValueError):
        orch.decide(Gate.PHASE_1, st.plan, Decision.REJECTED, "rev", "   ")


def test_execution_classification_and_bounded_self_healing(make):
    gw = FakeGateway(behaviors={0: "pass", 1: "assert_fail", 2: "script_error", 3: "flaky"})
    ctx, orch, gw = make(gateway=gw)
    st = execute_all(ctx, orch)
    assert st.status == S.WAITING_FOR_PHASE_3_APPROVAL
    out = ctx.store.load(st.outcome)
    by = {r.test_case_id: r for r in out.final_results}
    assert by["TC-001"].status == O.PASSED
    assert by["TC-002"].status == O.FAILED and by["TC-002"].execution_health == H.OK     # reliable assertion failure = potential defect
    assert by["TC-003"].status == O.PASSED and by["TC-004"].status == O.PASSED
    assert gw.calls.count("repair") == 2                           # the assertion failure was NEVER offered for repair
    assert [h.test_case_id for h in out.repair_history] == ["TC-003", "TC-004"]
    assert out.totals.passed == 3 and out.totals.failed == 1
    assert [i.category for i in out.unresolved_issues] == ["POTENTIAL_APPLICATION_DEFECT"]
    approved = ctx.store.load(st.approved_automation)
    assert approved.version == 1 and out.final_automation_version == 3
    assert not ctx.automation.verify_integrity(approved)           # the approved v1 files are untouched
    v2 = ctx.store.get_artifact("AUT-001", 2).model()
    assert v2.parent_version == 1 and (ctx.settings.artifacts_dir / "automation" / "AUT-001" / "v2" / "diffs").is_dir()
    runs = ctx.store.list_artifacts(ArtifactType.EXECUTION_RUN)
    assert len(runs) >= 4                                          # initial + verification reruns + post-repair


def test_repair_guard_rejects_weakened_assertions(make):
    gw = FakeGateway(behaviors={0: "weaken"})
    ctx, orch, gw = make(gateway=gw)
    st = execute_all(ctx, orch)
    out = ctx.store.load(st.outcome)
    r = out.final_results[0]
    assert r.status == O.BLOCKED and r.execution_health == H.AUTOMATION_SCRIPT_ERROR
    assert gw.calls.count("repair") == 2                           # the cycle limit, not more
    assert ctx.store.get_artifact("AUT-001", 2) is None             # a weakened repair never becomes a version
    assert all(h.status.value == "UNRESOLVED" for h in out.repair_history)


def test_environment_errors_are_reported_not_repaired(make):
    gw = FakeGateway(behaviors={0: "env_error"})
    ctx, orch, gw = make(gateway=gw)
    st = execute_all(ctx, orch)
    out = ctx.store.load(st.outcome)
    assert out.final_results[0].execution_health == H.ENVIRONMENT_ERROR and out.environment_issues
    assert "repair" not in gw.calls
    assert len(ctx.store.list_artifacts(ArtifactType.EXECUTION_RUN)) == 1      # no pointless reruns


def test_unrepairable_script_error_stops_after_agent_gives_up(make):
    gw = FakeGateway(behaviors={0: "unfixable"})
    ctx, orch, gw = make(gateway=gw)
    st = execute_all(ctx, orch)
    assert gw.calls.count("repair") == 1                            # agent said UNRESOLVED: the issue is closed
    assert ctx.store.load(st.outcome).unresolved_issues[0].category == "AUTOMATION_SCRIPT_ERROR"


def test_ai_failure_is_recoverable(make):
    gw = FakeGateway(fail_on={"assess_readiness": AgentError("quota exceeded")})
    ctx, orch, gw = make(gateway=gw)
    st = start(ctx, orch)
    assert st.status == S.FAILED and st.failed_from == S.REQUIREMENTS_READINESS and "quota" in st.last_error
    gw.fail_on.clear()
    orch.resume_after_failure()
    assert orch.advance().status == S.WAITING_FOR_PHASE_1_APPROVAL


def test_unauthorised_target_is_blocked_before_the_human_is_asked(make):
    ctx, orch, gw = make(authorised=False)
    st = run_to_execution_gate(ctx, orch)
    assert st.status == S.BLOCKED_AUTOMATION and "authoris" in st.message.lower()
    assert not ctx.store.list_artifacts(ArtifactType.EXECUTION_RUN)


def test_execution_is_refused_if_authorisation_is_revoked_after_approval(make):
    ctx, orch, gw = make()
    run_to_execution_gate(ctx, orch)
    cfg = ctx.project.get()
    ctx.project.save(cfg.model_copy(update={"authorized_to_test": False}))          # user changes Settings after the pre-check
    approve(orch, Gate.PHASE_3_PRE_EXEC)
    st = orch.advance()
    assert st.status == S.FAILED and "authoris" in st.last_error.lower()
    assert not ctx.store.list_artifacts(ArtifactType.EXECUTION_RUN)
    ctx.project.save(cfg)                                                           # fix settings, then resume
    orch.resume_after_failure()
    assert orch.advance().status == S.WAITING_FOR_PHASE_3_APPROVAL


def test_static_validation_blocker_gets_one_regeneration_then_blocks(make):
    class BadAutomation(FakeGateway):
        def create_automation(self, design, candidate_ids, cfg, feedback="", grounding=""):
            d = super().create_automation(design, candidate_ids, cfg, feedback, grounding)
            d.files[0].content = "import subprocess\n" + d.files[0].content
            return d
    ctx, orch, gw = make(gateway=BadAutomation())
    gw.automation = ctx.automation
    st = run_to_execution_gate(ctx, orch)
    assert st.status == S.BLOCKED_AUTOMATION and gw.calls.count("create_automation") == 2
    assert "allow-list" in st.message


def test_secrets_are_redacted_from_run_logs(make, monkeypatch):
    monkeypatch.setenv("STLC_TEST_PASSWORD", "hunter2hunter")
    ctx, orch, gw = make()
    execute_all(ctx, orch)
    logs = [p.read_text() for p in (ctx.settings.artifacts_dir / "execution").rglob("stdout.log")]
    assert logs and all("hunter2hunter" not in t for t in logs) and any("[REDACTED]" in t for t in logs)


def test_new_baseline_starts_new_cycle_and_records_impact(make):
    ctx, orch, gw = make()
    start(ctx, orch)
    with pytest.raises(WorkflowError):
        orch.confirm_baseline("me", True)                           # mid-cycle without the explicit override
    ctx.requirements.load_baseline_into_draft(orch.state().baseline)
    d = ctx.requirements.get_draft()
    d.requirements[0].description = "changed"
    ctx.requirements.save_draft(d)
    st = orch.confirm_baseline("me", True, force=True)
    assert st.baseline.version == 2 and st.baseline.artifact_id == "BL-001" and st.status == S.REQUIREMENTS_READINESS
    assert any(e["event"] == "BASELINE_IMPACT" for e in ctx.store.audit_events())


def test_markers_written_as_titles_are_corrected_and_recorded(make):
    ctx, orch, gw = make(gateway=FakeGateway(marker_style="title"))
    st = run_to_execution_gate(ctx, orch)
    assert st.status == S.WAITING_FOR_AUTOMATION_EXECUTION_APPROVAL          # accepted after deterministic correction
    pkg = ctx.store.load(st.automation)
    assert [t for r in pkg.records for f in r.functions for t in f.test_case_ids] == ["TC-001", "TC-002", "TC-003", "TC-004"]
    assert any("normalised" in n for n in pkg.generation_notes) and not pkg.static_validation.has_blocker


def test_unrelated_marker_text_is_still_rejected_with_a_clear_message(make):
    ctx, orch, gw = make(gateway=FakeGateway(marker_style="garbage"))
    st = run_to_execution_gate(ctx, orch)
    assert st.status == S.BLOCKED_AUTOMATION and "not an approved automation candidate" in st.message


def test_relative_data_dir_still_finds_the_junit_results(tmp_path, monkeypatch):
    """Regression: a relative --junitxml path was resolved inside the run workspace, so results were never found."""
    from pathlib import Path
    from conftest import build
    from stlc.config.settings import Settings
    monkeypatch.chdir(tmp_path)
    rel = Settings(data_dir=Path("reldata"), db_path=Path("reldata/t.sqlite3"), web_base_url="http://localhost:3456", api_base_url="http://localhost:3456/api/v1",
                   env_label="LOCAL", runner_timeout_seconds=60)
    ctx, orch, gw = build(rel)
    st = execute_all(ctx, orch)
    out = ctx.store.load(st.outcome)
    assert out.totals.passed == 4, out.totals                                   # parsed from junit.xml, not guessed from console text
    assert (tmp_path / "reldata" / "artifacts" / "execution" / "RUN-001" / "junit.xml").is_file()
    assert not (tmp_path / "reldata" / "artifacts" / "execution" / "RUN-001" / "workspace" / "reldata").exists()


def test_failure_snapshot_reaches_the_repair_request(make):
    ctx, orch, gw = make(gateway=FakeGateway(behaviors={0: "script_error"}))
    execute_all(ctx, orch)
    assert gw.snapshots and "heading \"Login\"" in gw.snapshots[0] and gw.snapshots[0].startswith("URL: ")


def test_regenerate_automation_creates_a_new_version_needing_new_approval(make):
    ctx, orch, gw = make()
    st = execute_all(ctx, orch)
    assert st.status == S.WAITING_FOR_PHASE_3_APPROVAL and st.approved_automation.version == 1
    st = orch.regenerate_automation("Log in first with the env credentials", "me")
    assert st.status == S.AUTOMATION_GENERATION and st.approved_automation is None and st.outcome is None
    st = orch.advance()
    assert st.status == S.WAITING_FOR_AUTOMATION_EXECUTION_APPROVAL and st.automation.version == 2     # new version: it must be approved again
    assert "Log in first" in gw.feedback_seen["automation"]
    assert not ctx.automation.verify_integrity(ctx.store.get_artifact("AUT-001", 1).model())            # v1 and its runs are preserved
    with pytest.raises(WorkflowError):
        orch.regenerate_automation("again")                                                              # only from the execution-outcome stage
    approve(orch, Gate.PHASE_3_PRE_EXEC)
    assert orch.advance().status == S.WAITING_FOR_PHASE_3_APPROVAL
