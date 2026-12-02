"""'Start new session' and 'Start new session and clear data'."""
import pytest

from conftest import add_requirements, execute_all
from stlc.domain.enums import ArtifactType, WorkflowStatus as S
from stlc.flows.orchestrator import WorkflowError


def test_new_session_resets_the_workflow_but_keeps_history(make):
    ctx, orch, _ = make()
    first = ctx.store.current_session()
    st = execute_all(ctx, orch)
    outcome = st.outcome
    add_requirements(ctx, n_reqs=1)                                  # an unconfirmed draft left behind
    st = orch.start_new_session("alice", "Sprint 2 regression")
    assert st.status == S.REQUIREMENTS_INTAKE and st.baseline is None and st.outcome is None
    assert ctx.requirements.get_draft().requirements == []
    sessions = ctx.store.list_sessions()
    assert sessions[0]["name"] == "Sprint 2 regression" and sessions[0]["ended_at"] is None
    ended = next(x for x in sessions if x["id"] == first["id"])
    assert ended["end_status"] == "WAITING_FOR_PHASE_3_APPROVAL" and ended["ended_by"] == "alice"
    assert ended["summary"]["outcome"] == f"{outcome.artifact_id} v{outcome.version}" and "totals" in ended["summary"]
    assert ctx.store.load(outcome).totals                             # artifacts of the old session are still there
    assert ctx.settings.artifacts_dir.joinpath("automation", "AUT-001", "v1").is_dir()
    assert ctx.project.get().authorized_to_test                       # settings are kept
    # the new session works end to end and keeps counting IDs (no clash with the old session)
    st = execute_all(ctx, orch)
    assert st.status == S.WAITING_FOR_PHASE_3_APPROVAL
    assert {a.display_id for a in ctx.store.list_artifacts(ArtifactType.AUTOMATION_PACKAGE)} == {"AUT-001", "AUT-002"}


def test_clear_data_deletes_everything_but_a_backup_and_settings(make):
    ctx, orch, _ = make()
    execute_all(ctx, orch)
    info = orch.start_new_session_and_clear_data("bob", keep_settings=True, backup=True)
    assert orch.state().status == S.REQUIREMENTS_INTAKE
    assert ctx.store.list_artifacts() == [] and ctx.store.list_approvals() == []
    assert not any(ctx.settings.artifacts_dir.joinpath("automation").iterdir())
    assert {e["event"] for e in ctx.store.audit_events()} == {"DATA_CLEARED", "PROJECT_CONFIG_SAVED"}   # old audit trail is gone
    assert info["backup"] and __import__("pathlib").Path(info["backup"]).is_file()
    assert ctx.project.get().authorized_to_test
    assert ctx.store.next_id("REQ") == "REQ-001"                      # numbering restarts
    assert len(ctx.store.list_sessions()) == 1


def test_clear_data_can_also_forget_settings_and_skip_backup(make):
    ctx, orch, _ = make()
    info = orch.start_new_session_and_clear_data("bob", keep_settings=False, backup=False)
    assert info["backup"] is None and not ctx.project.get().authorized_to_test
    assert not (ctx.settings.data_dir / "backups").exists()


def test_sessions_cannot_be_switched_while_a_job_runs(make):
    ctx, orch, _ = make()
    job = ctx.store.start_job("advance")
    with pytest.raises(WorkflowError):
        orch.start_new_session("x")
    with pytest.raises(WorkflowError):
        orch.start_new_session_and_clear_data("x")
    ctx.store.finish_job(job, "DONE")
    orch.start_new_session("x")


def test_cli_new_session(tmp_path, monkeypatch):
    from stlc.cli import main as cli
    monkeypatch.setenv("STLC_DATA_DIR", str(tmp_path / "d"))
    monkeypatch.setenv("STLC_DB_PATH", str(tmp_path / "d" / "c.sqlite3"))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["new-session", "--name", "Nightly"]) == 0
    assert cli.main(["new-session", "--clear-data", "--yes", "--no-backup"]) == 0
    from stlc.database.store import Store
    assert [s["name"] for s in Store(tmp_path / "d" / "c.sqlite3").list_sessions()] == ["Session 1"]


def test_every_page_renders_with_a_populated_cycle_and_session_dialog_works(make, settings, monkeypatch):
    """Real Streamlit AppTest against a database that holds a full cycle up to the execution outcome."""
    pytest.importorskip("streamlit")
    from pathlib import Path
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    from stlc.ui.app import PAGES
    ctx, orch, _ = make()
    execute_all(ctx, orch)
    monkeypatch.setenv("STLC_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("STLC_DB_PATH", str(settings.db_path))
    monkeypatch.setenv("LLM_PROVIDER", "")
    monkeypatch.chdir(settings.data_dir.parent)
    st.cache_resource.clear()
    at = AppTest.from_file(str(Path(__file__).parent.parent / "app.py"), default_timeout=60).run()
    assert not at.exception, at.exception
    for page in PAGES:
        at.sidebar.radio[0].set_value(page).run()
        assert not at.exception, (page, at.exception)
    at.sidebar.radio[0].set_value("Dashboard").run()
    next(b for b in at.sidebar.button if b.label == "Start new session").click().run()
    assert not at.exception
    assert any(b.label == "Start new session" for b in at.button)  # the dialog opened (its confirm runs as a fragment in the browser;
    # the action behind it is covered by test_new_session_resets_the_workflow_but_keeps_history)
