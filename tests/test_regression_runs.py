"""Running an approved suite again, the defect drafts and the standalone export of the scripts."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from conftest import approve, execute_all

from stlc.domain import models as m
from stlc.domain.enums import ArtifactType, Framework, Gate, RegressionChange as C, TestOutcome as O, WorkflowStatus as S
from stlc.flows.orchestrator import WorkflowError
from stlc.services.automation.export import ExportError
from stlc.services.execution.regression import RegressionError, compare
from stlc.services.execution.runner import RunnerError
from support.fake_gateway import FakeGateway
from support.fake_webapp import FakeWebApp


def finish(ctx, orch):
    execute_all(ctx, orch)
    approve(orch, Gate.PHASE_3)
    orch.advance()
    return approve(orch, Gate.PHASE_4)


def behave(ctx, **kinds):
    """Change how the 'application' behaves for the next run: behave(ctx, test_tc_001="assert_fail")."""
    (ctx.settings.artifacts_dir / "fake_override.json").write_text(json.dumps(kinds))


def rerun(orch, selection="all"):
    suite = orch.ctx.regression.approved_suites()[0]
    orch.start_regression(suite, selection, "sam", background=False)
    assert orch.ctx.store.last_job()["status"] == "DONE", orch.ctx.store.last_job()
    rep = orch.ctx.regression.history(suite)[-1]
    return rep, {c.test_case_id: c.change for c in rep.changes}


@pytest.mark.parametrize("before,after,expected", [
    (O.PASSED, O.PASSED, C.STILL_PASSING), (O.PASSED, O.FAILED, C.NEWLY_FAILING), (O.FAILED, O.FAILED, C.STILL_FAILING), (O.FAILED, O.PASSED, C.FIXED),
    (O.BLOCKED, O.PASSED, C.NOW_PASSING), (None, O.PASSED, C.NOW_PASSING), (O.BLOCKED, O.FAILED, C.NEWLY_FAILING), (O.PASSED, O.BLOCKED, C.INCONCLUSIVE),
    (O.FAILED, O.UNSTABLE, C.INCONCLUSIVE)])
def test_a_change_is_only_claimed_when_the_result_supports_it(before, after, expected):
    assert compare(before, after) == expected


def test_regression_reports_what_broke_and_what_was_fixed_and_leaves_the_approved_cycle_alone(make):
    ctx, orch, gw = make(gateway=FakeGateway(behaviors={1: "assert_fail"}))
    st = finish(ctx, orch)
    ai_calls, approved_outcome = list(gw.calls), ctx.store.get_artifact(st.outcome.artifact_id, st.outcome.version).content_hash
    behave(ctx, test_tc_001="assert_fail", test_tc_002="pass", test_tc_003="env_error")
    rep, change = rerun(orch)
    assert change == {"TC-001": C.NEWLY_FAILING, "TC-002": C.FIXED, "TC-003": C.INCONCLUSIVE, "TC-004": C.STILL_PASSING}
    assert rep.requested_by == "sam" and rep.regression_id == "REG-001" and rep.totals.failed == 1
    assert next(r for r in rep.results if r.test_case_id == "TC-001").attempt == 3               # a failure is verified before it is called a regression
    after = orch.state()
    assert after.status == S.COMPLETED and after.outcome == st.outcome and gw.calls == ai_calls    # no AI, no new approval, nothing overwritten
    assert ctx.store.get_artifact(st.outcome.artifact_id, st.outcome.version).content_hash == approved_outcome
    events = {e["event"]: e["actor"] for e in ctx.store.audit_events()}
    assert events["REGRESSION_STARTED"] == "sam" and "REGRESSION_FINISHED" in events

    behave(ctx, test_tc_002="pass")                                                                # everything works now
    rep, change = rerun(orch, "not_passed")
    assert change == {"TC-001": C.FIXED, "TC-003": C.NOW_PASSING}                                  # only what did not pass last time
    assert ctx.regression.select(ctx.regression.approved_suites()[0], "not_passed") == []
    with pytest.raises(RegressionError, match="passed last time"):
        orch.start_regression(ctx.regression.approved_suites()[0], "not_passed", "sam")
    rep, change = rerun(orch, "candidates")
    assert change == {"TC-001": C.STILL_PASSING}                                                   # the design marks one regression candidate
    assert not ctx.store.running_job()


def test_the_repaired_version_whose_results_were_approved_is_the_one_that_runs(make):
    ctx, orch, _ = make(gateway=FakeGateway(behaviors={0: "script_error"}))
    st = finish(ctx, orch)
    assert ctx.store.load(st.outcome).final_automation_version == 2
    rep, change = rerun(orch)
    assert rep.automation_version == 2 and set(change.values()) == {C.STILL_PASSING}


def test_regression_is_refused_without_approval_authorisation_or_intact_files(make):
    ctx, orch, _ = make()
    st = execute_all(ctx, orch)
    assert ctx.regression.approved_suites() == []
    with pytest.raises(RegressionError, match="approved"):
        ctx.regression.run(st.outcome, "all", ctx.project.get(), "sam")
    approve(orch, Gate.PHASE_3)
    suite = ctx.regression.approved_suites()[0]
    cfg = ctx.project.get()
    ctx.project.save(cfg.model_copy(update={"authorized_to_test": False}))
    with pytest.raises(RunnerError, match="authoris"):
        orch.start_regression(suite, "all", "sam")
    ctx.project.save(cfg)
    script = ctx.automation.package_dir("AUT-001", 1) / "tests" / "test_web.py"
    script.write_text(script.read_text() + "\n# edited after approval\n")
    orch.start_regression(suite, "all", "sam", background=False)
    assert ctx.store.last_job()["status"] == "FAILED" and "changed since" in ctx.store.last_job()["error"]
    assert not ctx.store.list_artifacts(ArtifactType.REGRESSION_REPORT)
    with pytest.raises(ExportError, match="changed since"):
        orch.suite_zip()


def test_regression_command_exit_codes(make, settings, monkeypatch, capsys):
    from stlc.cli import main as cli
    ctx, orch, _ = make()
    monkeypatch.setattr(cli, "_orch", lambda ctx=None: orch)
    assert cli.main(["regression"]) == 2 and "no approved suite" in capsys.readouterr().out
    finish(ctx, orch)
    assert cli.main(["regression"]) == 0
    behave(ctx, test_tc_001="env_error")
    assert cli.main(["regression"]) == 2                                                            # blocked is neither good nor bad news
    behave(ctx, test_tc_001="assert_fail")
    assert cli.main(["regression", "--select", "candidates"]) == 1 and "newly failing" in capsys.readouterr().out


# ---------------------------------------------------------------------------------------------- defect drafts
def test_defect_draft_holds_what_a_developer_needs_and_no_secret(make, monkeypatch):
    monkeypatch.setenv("STLC_TEST_PASSWORD", "hunter2hunter")
    ctx, orch, _ = make(gateway=FakeGateway(behaviors={0: "assert_fail"}))
    execute_all(ctx, orch)
    out = ctx.store.load(orch.state().outcome)
    log = ctx.settings.artifacts_dir / "x.http.txt"
    log.write_text('POST http://localhost:3456/api/v1/projects body={"password": "hunter2hunter"}\n-> 200\n```{"id": 1}```')
    out.final_results[0].evidence_paths.append(str(log))
    from stlc.services.reporting.defects import defects_markdown
    design, base = ctx.store.load(orch.state().design), ctx.store.load(orch.state().baseline)
    text = defects_markdown(ctx.store, out, design, base, "LOCAL", "http://localhost:3456", ctx.settings.secret_values())
    for part in ("1 test(s) failed reliably", "TC-001", "Suggested severity | High", "AC-001", "Given X00, then Y00", "1. Perform the action", "assert 200 == 201",
                 "reproduced in 3/3", "RUN-", "POST http://localhost:3456/api/v1/projects"):
        assert part in text, part
    assert "hunter2hunter" not in text and "TC-002" not in text
    assert "````text" in text                                                                       # evidence that contains ``` cannot break out of its block
    approve(orch, Gate.PHASE_3)
    orch.advance()
    approve(orch, Gate.PHASE_4)
    assert "TC-001" in orch.export_reports(reuse=True)["defects"].read_text()


def test_defect_file_says_so_when_there_is_nothing_to_report(make):
    ctx, orch, _ = make()
    finish(ctx, orch)
    assert "nothing to report" in orch.export_reports(reuse=True)["defects"].read_text()


# ---------------------------------------------------------------------------------------------- standalone suite
def test_exported_suite_needs_approval_and_contains_no_secret_value(make, monkeypatch):
    monkeypatch.setenv("STLC_TEST_PASSWORD", "hunter2hunter")
    ctx, orch, _ = make()
    with pytest.raises(WorkflowError, match="approved"):
        orch.suite_zip()
    finish(ctx, orch)
    name, data = orch.suite_zip()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        files = {n.split("/", 1)[1]: z.read(n).decode() for n in z.namelist()}
    assert name == "AUT-001_v1.zip" and {"README.md", "conftest.py", "pytest.ini", "requirements.txt", ".env.example", "traceability.csv", "tests/test_web.py"} <= set(files)
    assert "STLC_TEST_PASSWORD=\n" in files[".env.example"] and all("hunter2hunter" not in t for t in files.values())
    assert "TC-001,REQ-001,AC-001,tests/test_web.py,test_tc_001" in files["traceability.csv"].replace("\r", "")


def test_exported_suite_runs_on_its_own_with_plain_pytest(make, tmp_path):
    ctx, orch, _ = make()
    finish(ctx, orch)
    code = '@pytest.mark.testcase("TC-001")\ndef test_login_page(api_client):\n    assert "Sign in" in api_client.get("/login").text\n'
    draft = m.AutomationDraft(files=[m.DraftFile(path="tests/test_api.py", content="import pytest\n\n" + code, framework=Framework.HTTPX,
                                                 functions=[m.FunctionMap(test_function="test_login_page", test_case_ids=["TC-001"])])])
    ref, _ = ctx.automation.create_package(draft, orch.state().design, ctx.store.load(orch.state().design), ctx.project.get())
    _, data = orch.suite_zip(ref)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        z.extractall(tmp_path / "suite")
    app = FakeWebApp()
    try:
        env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "STLC_WEB_BASE_URL": app.url, "STLC_API_BASE_URL": app.url}
        proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "--base-url", app.url], cwd=next((tmp_path / "suite").iterdir()), env=env,
                              capture_output=True, text=True, timeout=60, check=False)
    finally:
        app.close()
    assert proc.returncode == 0 and "1 passed" in proc.stdout, proc.stdout + proc.stderr


# ---------------------------------------------------------------------------------------------- dashboard
def test_regression_page_and_downloads_render_and_do_not_fill_the_audit_log(make, settings, monkeypatch):
    pytest.importorskip("streamlit")
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    ctx, orch, _ = make(gateway=FakeGateway(behaviors={1: "assert_fail", 2: "script_error"}))
    finish(ctx, orch)
    behave(ctx, test_tc_001="assert_fail")
    rerun(orch)
    rerun(orch, "candidates")
    monkeypatch.setenv("STLC_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("STLC_DB_PATH", str(settings.db_path))
    monkeypatch.setenv("LLM_PROVIDER", "")
    monkeypatch.chdir(settings.data_dir.parent)
    st.cache_resource.clear()
    at = AppTest.from_file(str(Path(__file__).parent.parent / "app.py"), default_timeout=60).run()
    at.sidebar.radio[0].set_value("Regression").run()
    assert not at.exception, at.exception
    assert any("TC-001" in e.value for e in at.main.get("expander")[0].markdown) or any("TC-001" in e.label for e in at.expander)
    at.sidebar.radio[0].set_value("Automation & Execution").run()
    assert not at.exception, at.exception
    assert any("potential application defect" in e.label for e in at.expander)
    before = sum(e["event"] == "REPORT_EXPORTED" for e in ctx.store.audit_events(-1))
    for _ in range(3):
        at.sidebar.radio[0].set_value("Reports & Traceability").run()
        assert not at.exception, at.exception
    assert before == 1 == sum(e["event"] == "REPORT_EXPORTED" for e in ctx.store.audit_events(-1))
