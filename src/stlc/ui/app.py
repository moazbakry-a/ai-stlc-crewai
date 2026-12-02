"""Streamlit dashboard: requirements -> plan -> design -> automation/execution -> report, with explicit human gates."""
from __future__ import annotations

import json
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from ..config.llm import llm_status_message
from ..config.settings import Settings
from ..domain import models as m
from ..domain.enums import ArtifactType, Decision, Gate, WorkflowStatus as S
from ..flows import engine
from ..flows.context import Context
from ..flows.orchestrator import Orchestrator, WorkflowError
from ..services.ingestion.parsers import SUPPORTED, UnsupportedInput, parse_file
from ..services.reporting.exporters import render_html
from ..services.reporting.matrix import traceability_rows
from ..services.validation.consistency import check_integrity

PAGES = ["Dashboard", "Requirements", "Test Plan", "Test Design", "Automation & Execution", "Reports & Traceability", "Settings & Audit"]


@st.cache_resource(show_spinner=False)
def get_orch() -> Orchestrator:
    return Orchestrator(Context.build(Settings.load()))


# ---------------------------------------------------------------------------------------------- shared widgets
def reviewer() -> str:
    return (st.session_state.get("reviewer") or "reviewer").strip()


def show_validation(v: m.ValidationResult | None) -> None:
    if not v or not v.findings:
        st.success("No validation findings.")
        return
    for f in v.findings:
        text = f"**{f.code}** - {f.message}"
        (st.error if f.level.value == "BLOCKER" else st.warning if f.level.value == "WARNING" else st.success)(text)


def run_in_background() -> None:
    orch = get_orch()
    if orch.start_background() is None:
        st.warning("Another background job is still running.")


def approval_form(gate: Gate, ref: m.ArtifactRef, approve_label: str = "Approve", warning: str = "") -> None:
    orch = get_orch()
    if engine.WAIT_GATE.get(orch.state().status) != gate:
        return
    st.markdown("#### Your decision")
    if warning:
        st.warning(warning)
    with st.form(f"decision_{gate.value}_{ref.artifact_id}_{ref.version}"):
        comments = st.text_area("Comments (required when rejecting)", key=f"c_{gate.value}_{ref.version}")
        c1, c2 = st.columns(2)
        ok = c1.form_submit_button(approve_label, type="primary")
        no = c2.form_submit_button("Reject")
    if ok or no:
        try:
            orch.decide(gate, ref, Decision.APPROVED if ok else Decision.REJECTED, reviewer(), comments)
            run_in_background()
            st.rerun()
        except Exception as e:      # noqa: BLE001  (stale version, missing comments, wrong state: all shown plainly)
            st.error(str(e))


def retry_form(gate: Gate) -> None:
    orch = get_orch()
    if orch.state().status != engine.BLOCKED[gate]:
        return
    st.error(orch.wait_text())
    with st.form(f"retry_{gate.value}"):
        guidance = st.text_area("Optional guidance for the next attempt (you remain in control; nothing retries automatically)")
        if st.form_submit_button("Retry this phase"):
            try:
                orch.retry_phase(gate, guidance, reviewer())
                run_in_background()
                st.rerun()
            except WorkflowError as e:
                st.error(str(e))


def version_picker(ref: m.ArtifactRef | None, label: str):
    if ref is None:
        return None
    vers = [a.version for a in get_orch().ctx.store.list_artifacts() if a.display_id == ref.artifact_id]
    v = st.selectbox(f"{label} version", sorted(vers, reverse=True), index=0, key=f"ver_{ref.artifact_id}")
    rec = get_orch().ctx.store.get_artifact(ref.artifact_id, v)
    if v != ref.version:
        st.caption(f"Viewing an older version ({v}); the current version is {ref.version}.")
    return rec


@st.fragment(run_every=3)
def live_status() -> None:
    orch = get_orch()
    cur = orch.state()
    job = orch.ctx.store.running_job()
    last = st.session_state.get("_last_status")
    st.session_state["_last_status"] = cur.status.value
    if job:
        st.info(f"Working in the background (job {job['id']}): {cur.status.value.replace('_', ' ').title()} ...")
    if last is not None and last != cur.status.value and not job:
        st.rerun()


# ---------------------------------------------------------------------------------------------- pages
def page_dashboard() -> None:
    orch = get_orch()
    ctx, state = orch.ctx, orch.state()
    st.header("Dashboard")
    live_status()
    c1, c2, c3 = st.columns(3)
    c1.metric("Workflow status", state.status.value.replace("_", " ").title())
    c2.metric("AI", "configured" if orch.ai_ready() else "not configured")
    c3.metric("Target", ctx.project.get().env_label or "-")
    if not orch.ai_ready():
        st.warning(orch.llm_message() + " You can still browse stored artifacts and edit requirements.")
    st.info(orch.wait_text(state))
    if state.status == S.FAILED:
        st.error(state.last_error)
        if st.button("Resume", type="primary"):
            orch.resume_after_failure()
            run_in_background()
            st.rerun()
    elif engine.is_auto(state.status) and not ctx.store.running_job():
        if st.button("Run next steps", type="primary", help="Runs the automatic steps until the next human gate"):
            run_in_background()
            st.rerun()
    st.subheader("Progress")
    phases = [("Requirements baseline", state.baseline, Gate.BASELINE), ("Phase 1 - Test plan", state.plan, Gate.PHASE_1),
              ("Phase 2 - Test design", state.design, Gate.PHASE_2), ("Phase 3 - Automation approved to run", state.automation, Gate.PHASE_3_PRE_EXEC),
              ("Phase 3 - Execution outcome", state.outcome, Gate.PHASE_3), ("Phase 4 - Closure report", state.report, Gate.PHASE_4)]
    for label, ref, gate in phases:
        done = bool(ref and ctx.store.is_approved(gate, ref))
        st.write(("✅ " if done else "⬜ ") + label + (f"  `{ref.artifact_id} v{ref.version}`" if ref else ""))
    for g in (Gate.PHASE_1, Gate.PHASE_2, Gate.PHASE_3_PRE_EXEC, Gate.PHASE_3, Gate.PHASE_4):
        retry_form(g)
    st.subheader("Recent activity")
    st.dataframe([{"time": e["ts"], "event": e["event"], "by": e["actor"], "details": json.dumps(e["details"])[:140]} for e in ctx.store.audit_events(12)],
                 use_container_width=True)


def page_requirements() -> None:
    orch = get_orch()
    ctx, state = orch.ctx, orch.state()
    svc = ctx.requirements
    st.header("Requirements")
    if state.status == S.WAITING_FOR_CLARIFICATION:
        st.subheader("Blocking questions (one clarification round)")
        rd: m.RequirementsReadinessReport = ctx.store.load(state.readiness)
        st.warning(rd.clarification_request)
        for f in rd.blockers:
            st.error(f"**{f.requirement_id} {f.ac_id}** [{f.category.value}] {f.message}  \n*Why this blocks testing:* {f.why_blocks_testing}")
        with st.form("clarify"):
            answer = st.text_area("Your answer (covers all questions above)")
            if st.form_submit_button("Submit answer", type="primary"):
                try:
                    orch.submit_clarification(answer, reviewer())
                    run_in_background()
                    st.rerun()
                except WorkflowError as e:
                    st.error(str(e))
    if state.readiness:
        with st.expander("Latest readiness report", expanded=state.status == S.BLOCKED_REQUIREMENTS):
            rd = ctx.store.load(state.readiness)
            st.write(f"**{rd.status.value}** (review {rd.review_number}) - {rd.summary}")
            for f in rd.blockers + rd.non_blocking_findings:
                (st.error if f.severity.value == "BLOCKER" else st.info)(f"{f.requirement_id} {f.ac_id} [{f.category.value}] {f.message}")
    st.subheader("Import")
    up = st.file_uploader("Upload requirements (" + ", ".join(SUPPORTED) + ")", key="uploader")
    if up is not None and st.button("Parse and add to draft"):
        try:
            data = up.getvalue()
            (ctx.settings.uploads_dir).mkdir(parents=True, exist_ok=True)
            (ctx.settings.uploads_dir / Path(up.name).name).write_bytes(data)
            parsed = parse_file(up.name, data)
            for w in parsed.warnings:
                st.warning(w)
            ids = svc.add_parsed(parsed)
            st.success(f"Added {len(ids)} requirement(s)." if ids else "This exact file was already imported.")
        except UnsupportedInput as e:
            st.error(str(e))
    with st.expander("Add a requirement manually"):
        with st.form("manual_req"):
            t = st.text_input("Title")
            d = st.text_area("Description / user story")
            p = st.selectbox("Priority", [x.value for x in m.Priority], index=1)
            n = st.text_area("Notes")
            a = st.text_area("Acceptance criteria (one per line)")
            if st.form_submit_button("Add") and t.strip():
                svc.add_manual(t, d, p, n, a.splitlines())
                st.rerun()
    draft = svc.get_draft()
    st.subheader(f"Draft ({len(draft.requirements)} requirements)")
    if draft.openapi_summary:
        with st.expander("OpenAPI context (never called automatically)"):
            st.code(draft.openapi_summary)
    for r in draft.requirements:
        with st.expander(f"{r.id} - {r.title}  ({r.priority.value}, {len(r.acceptance_criteria)} AC)"):
            with st.form(f"edit_{r.id}"):
                title = st.text_input("Title", r.title)
                desc = st.text_area("Description / story", r.description)
                prio = st.selectbox("Priority", [x.value for x in m.Priority], index=[x.value for x in m.Priority].index(r.priority.value))
                notes = st.text_area("Notes", r.notes)
                acs = st.text_area("Acceptance criteria (one per line; existing IDs are kept in order)", "\n".join(x.text for x in r.acceptance_criteria))
                if st.form_submit_button("Save"):
                    svc.update_from_text(r.id, title, desc, prio, notes, acs.splitlines())
                    st.rerun()
            st.caption("AC IDs: " + ", ".join(x.id for x in r.acceptance_criteria) + (f" | source: {r.source.filename} {r.source.location}" if r.source else ""))
            if st.button("Remove", key=f"rm_{r.id}"):
                svc.remove(r.id)
                st.rerun()
    st.subheader("Confirm baseline")
    st.caption("A confirmed baseline is immutable. Later edits create a NEW baseline version and restart the cycle (everything stays stored).")
    force = False
    if state.status not in engine.NEW_BASELINE_ALLOWED:
        force = st.checkbox("I understand: abandon the current cycle and start over with a new baseline")
    with st.form("confirm_baseline"):
        ok = st.checkbox("These requirements were reviewed and approved by a stakeholder (business owner / product owner / analyst).")
        go = st.form_submit_button("Confirm baseline", type="primary")
    if go:
        try:
            orch.confirm_baseline(reviewer(), ok, force=force)
            run_in_background()
            st.rerun()
        except (ValueError, WorkflowError) as e:
            st.error(str(e))
    if state.baseline and st.button("Edit current baseline as a new draft"):
        svc.load_baseline_into_draft(state.baseline)
        st.rerun()


def _plan_block(plan: m.TestPlan) -> None:
    st.markdown(f"**Objective:** {plan.objective}")
    c1, c2 = st.columns(2)
    c1.markdown("**In scope**\n" + "\n".join(f"- {x}" for x in plan.scope_in))
    c2.markdown("**Out of scope**\n" + "\n".join(f"- {x}" for x in plan.scope_out))
    st.markdown(f"**Test types:** {', '.join(t.value for t in plan.test_types)}")
    st.markdown("**Approach**\n\n" + plan.test_approach + "\n\n**Coverage approach**\n\n" + plan.coverage_approach)
    st.markdown("**Environment:** " + plan.environment_summary)
    for title, items in (("Test data needs", plan.test_data_needs), ("Assumptions", plan.assumptions), ("Entry criteria", plan.entry_criteria),
                         ("Exit criteria", plan.exit_criteria), ("Deliverables", plan.deliverables), ("Known limitations", plan.known_limitations),
                         ("Open observations", plan.open_observations)):
        if items:
            st.markdown(f"**{title}**\n" + "\n".join(f"- {x}" for x in items))
    if plan.risks:
        st.markdown("**Risks**")
        st.dataframe([{"risk": r.description, "mitigation": r.mitigation} for r in plan.risks], use_container_width=True)
    st.markdown("**Regression approach:** " + plan.regression_approach)
    if plan.revision_note:
        st.info("Revision note: " + plan.revision_note)


def page_plan() -> None:
    orch = get_orch()
    state = orch.state()
    st.header("Test Plan (Phase 1)")
    live_status()
    if not state.plan:
        st.info("No test plan yet. Confirm a requirements baseline first.")
        return
    rec = version_picker(state.plan, "Plan")
    _plan_block(rec.model())
    st.caption(f"{rec.display_id} v{rec.version} - sha256 {rec.content_hash[:12]}... - linked to baseline {rec.model().baseline_id} v{rec.model().baseline_version}")
    st.markdown("#### Automated validation")
    show_validation(state.last_validation if state.status == S.WAITING_FOR_PHASE_1_APPROVAL else None)
    approval_form(Gate.PHASE_1, state.plan)
    retry_form(Gate.PHASE_1)
    for q in ctx_assessments("PHASE_1"):
        with st.expander("QA Lead qualitative review (advisory)"):
            st.write(q.overall_assessment)
            st.write(q.recommendations)


def ctx_assessments(phase: str) -> list[m.QAPhaseAssessment]:
    return [a.model() for a in get_orch().ctx.store.list_artifacts(ArtifactType.QA_ASSESSMENT) if a.content.get("phase") == phase][-1:]


def page_design() -> None:
    orch = get_orch()
    ctx, state = orch.ctx, orch.state()
    st.header("Test Design (Phase 2)")
    live_status()
    if not state.design:
        st.info("The test design is created after the test plan is approved.")
        return
    rec = version_picker(state.design, "Design")
    d: m.TestDesignPackage = rec.model()
    st.caption(f"{rec.display_id} v{rec.version} - plan {d.plan_id} v{d.plan_version} - baseline {d.baseline_id} v{d.baseline_version}")
    t1, t2, t3, t4 = st.tabs(["Test cases", "Scenarios", "Coverage matrix", "Open questions / assumptions"])
    with t1:
        st.dataframe([{"ID": t.id, "v": t.version, "Title": t.title, "Scenario": t.scenario_id, "Type": t.test_type.value, "Categories": ", ".join(c.value for c in t.categories),
                       "Priority": t.priority.value, "REQ": ", ".join(t.requirement_ids), "AC": ", ".join(t.ac_ids), "Automation": t.automation_candidate.value,
                       "Regression": "yes" if t.regression_candidate else ""} for t in d.test_cases], use_container_width=True)
        for t in d.test_cases:
            with st.expander(f"{t.id} - {t.title}"):
                st.write(t.objective)
                st.markdown("**Preconditions:** " + ("; ".join(t.preconditions) or "-"))
                st.dataframe([{"#": s.number, "Action": s.action, "Expected": s.expected_result} for s in t.steps], use_container_width=True)
                st.markdown(f"**Expected result:** {t.expected_result}")
                if t.exploratory_recommendation:
                    st.info("Exploratory charter (planning only, never executed): " + t.exploratory_rationale)
    with t2:
        st.dataframe([{"ID": s.id, "Title": s.title, "REQ": ", ".join(s.requirement_ids), "Cases": ", ".join(s.related_case_ids), "Priority": s.priority.value} for s in d.scenarios], use_container_width=True)
    with t3:
        st.dataframe([{"REQ": e.requirement_id, "AC": e.ac_id, "Test cases": ", ".join(e.test_case_ids) or "-", "Uncovered reason": e.uncovered_reason} for e in d.coverage_matrix], use_container_width=True)
    with t4:
        st.write(d.open_questions or "None")
        st.write(d.assumptions or "None")
    if state.status == S.WAITING_FOR_PHASE_2_APPROVAL:
        st.markdown("#### Automated validation")
        show_validation(state.last_validation)
    approval_form(Gate.PHASE_2, state.design)
    retry_form(Gate.PHASE_2)


def page_automation() -> None:
    orch = get_orch()
    ctx, state = orch.ctx, orch.state()
    st.header("Automation & Execution (Phase 3)")
    live_status()
    cfg = ctx.project.get()
    if not state.automation:
        st.info("Automation is generated after the test design is approved.")
        return
    pkg: m.AutomationPackage = ctx.store.load(state.automation)
    st.caption(f"{pkg.artifact_id} v{pkg.version} - {len(pkg.records)} script file(s) - env var names used: {', '.join(pkg.env_var_names) or '-'}")
    st.markdown("#### Static validation")
    show_validation(pkg.static_validation)
    for rec in pkg.records:
        with st.expander(f"{rec.script_id}: {rec.file_path}  ({', '.join(t for f in rec.functions for t in f.test_case_ids)})"):
            st.code(ctx.automation.workspace_of(pkg).read(rec.file_path), language="python")
            st.caption(f"sha256 {rec.file_hash}")
    approval_form(Gate.PHASE_3_PRE_EXEC, state.automation, "Approve and authorise execution",
                  warning=f"Approving authorises THIS exact AI-generated code (package {pkg.artifact_id} v{pkg.version}) to run on this machine against "
                          f"web={cfg.web_base_url or '-'} api={cfg.api_base_url or '-'} ({cfg.env_label}). Nothing has been executed yet. Read the scripts first.")
    retry_form(Gate.PHASE_3_PRE_EXEC)
    if state.outcome:
        out: m.ExecutionOutcome = ctx.store.load(state.outcome)
        st.markdown("#### Execution outcome")
        t = out.totals
        cols = st.columns(6)
        for col, (k, v) in zip(cols, [("Passed", t.passed), ("Failed", t.failed), ("Blocked", t.blocked), ("Skipped", t.skipped), ("Unstable", t.unstable), ("Not run", t.not_run)]):
            col.metric(k, v)
        st.dataframe([{"Test case": r.test_case_id, "Outcome": r.status.value, "Health": r.execution_health.value, "Attempts": r.attempt, "Run": r.run_id,
                       "Summary": r.error_summary[:160]} for r in out.final_results], use_container_width=True)
        if out.repair_history:
            st.markdown("#### Self-healing history")
            for h in out.repair_history:
                with st.expander(f"{h.repair_request_id} {h.test_case_id} attempt {h.attempt_number}: {h.status.value} -> {h.outcome_after or 'n/a'}"):
                    st.write(h.summary)
                    if h.diff_reference and Path(h.diff_reference).is_file():
                        st.code(Path(h.diff_reference).read_text(encoding="utf-8"), language="diff")
        for i in out.unresolved_issues:
            (st.error if i.category == "POTENTIAL_APPLICATION_DEFECT" else st.warning)(f"{i.test_case_id} [{i.category}] {i.summary}")
        with st.expander("Runs and evidence"):
            for rid in out.run_ids:
                st.write(f"**{rid}**")
                for p in sorted({p for r in out.final_results if r.run_id == rid for p in r.evidence_paths}):
                    st.caption(p)
        if state.status == S.WAITING_FOR_PHASE_3_APPROVAL:
            show_validation(state.last_validation)
        approval_form(Gate.PHASE_3, state.outcome)
        retry_form(Gate.PHASE_3)
        if state.status in (S.WAITING_FOR_PHASE_3_APPROVAL, S.BLOCKED_PHASE_3):
            with st.expander("The scripts themselves are wrong? Regenerate them (new version, needs your approval again)"):
                with st.form("regen_automation"):
                    guidance = st.text_area("Guidance for the Automation Engineer (e.g. login steps, real button labels, base path of the API)")
                    if st.form_submit_button("Regenerate automation scripts"):
                        try:
                            orch.regenerate_automation(guidance, reviewer())
                            run_in_background()
                            st.rerun()
                        except WorkflowError as e:
                            st.error(str(e))


def page_reports() -> None:
    orch = get_orch()
    ctx, state = orch.ctx, orch.state()
    st.header("Reports & Traceability (Phase 4)")
    live_status()
    t1, t2 = st.tabs(["Closure report", "Traceability matrix"])
    with t1:
        if not state.report:
            st.info("The closure report is generated after the execution outcome is approved.")
        else:
            rep: m.TestClosureReport = ctx.store.load(state.report)
            st.caption(f"{rep.report_id} v{rep.version}")
            components.html(render_html(rep), height=720, scrolling=True)
            if state.status == S.WAITING_FOR_PHASE_4_APPROVAL:
                show_validation(state.last_validation)
            approval_form(Gate.PHASE_4, state.report, "Approve final report")
            retry_form(Gate.PHASE_4)
            if state.status == S.COMPLETED:
                files = orch.export_reports()
                for name, path in files.items():
                    st.download_button(f"Download {name}", Path(path).read_bytes(), file_name=Path(path).name, key=f"dl_{name}")
    with t2:
        rows = traceability_rows(ctx.store, state)
        st.dataframe(rows, use_container_width=True) if rows else st.info("Nothing to trace yet.")


def page_settings() -> None:
    orch = get_orch()
    ctx = orch.ctx
    st.header("Settings & Audit")
    st.subheader("Target under test")
    cfg = ctx.project.get()
    with st.form("settings"):
        web = st.text_input("Web base URL", cfg.web_base_url, help="e.g. http://localhost:3456")
        api = st.text_input("API base URL", cfg.api_base_url, help="e.g. http://localhost:3456/api/v1")
        label = st.text_input("Environment label (DEV, TEST, STAGING, QA, LOCAL)", cfg.env_label)
        env_notes = st.text_area("Environment notes", cfg.environment_notes)
        data_notes = st.text_area("Test data notes (no secrets)", cfg.test_data_notes)
        auth = st.text_input("Auth description (no secrets)", cfg.auth_description)
        names = st.text_input("Credential env-var NAMES the tests may read (comma separated; values live in your environment)", ", ".join(cfg.auth_env_var_names))
        own = st.checkbox("I own this application or I am authorised to test it.", cfg.authorized_to_test)
        nonprod = st.checkbox("This is a development / test / staging environment, not production.", cfg.non_production_confirmed)
        discover = st.checkbox("Let the app take read-only snapshots of my target's pages (logs in with the test account) so generated UI tests use real labels instead of guesses.", cfg.allow_ui_discovery)
        if st.form_submit_button("Save settings", type="primary"):
            problems = ctx.project.save(m.ProjectConfig(web_base_url=web, api_base_url=api, env_label=label, environment_notes=env_notes, test_data_notes=data_notes,
                                                        auth_description=auth, auth_env_var_names=[n.strip() for n in names.split(",") if n.strip()],
                                                        authorized_to_test=own, non_production_confirmed=nonprod, api_context=cfg.api_context, allow_ui_discovery=discover))
            (st.warning("Saved, but: " + " ".join(problems)) if problems else st.success("Saved."))
    st.subheader("API specification (recommended for API tests)")
    spec = st.file_uploader("OpenAPI / Swagger document (json or yaml)", key="api_spec")
    if spec is not None and st.button("Use as automation context"):
        try:
            parsed = parse_file(spec.name, spec.getvalue())
            if not parsed.openapi_summary:
                st.error("This file is not an OpenAPI/Swagger document.")
            else:
                ctx.project.save(cfg.model_copy(update={"api_context": parsed.openapi_summary}))
                st.success(f"Stored an API summary of {len(parsed.openapi_summary)} characters. Regenerate the automation scripts to use it.")
        except UnsupportedInput as e:
            st.error(str(e))
    st.caption(f"Current API context: {len(cfg.api_context)} characters" + (" (used as grounding for generated and repaired API tests)" if cfg.api_context else " (none)"))
    st.subheader("AI configuration")
    st.write(llm_status_message(ctx.settings))
    s = ctx.settings
    st.caption(f"Limits: repair cycles {s.max_repair_cycles} (max 2), flaky verification reruns {s.flaky_verification_reruns} (max 2), runner timeout {s.runner_timeout_seconds}s, "
               f"LLM rate cap {s.llm_max_rpm} requests/min. Change them in .env.")
    st.subheader("Data")
    c1, c2 = st.columns(2)
    if c1.button("Create database backup"):
        st.success(f"Backup written to {ctx.store.backup(s.data_dir / 'backups' / 'stlc-backup.sqlite3')}")
    if c2.button("Run integrity check"):
        problems = check_integrity(ctx.store)
        (st.error("\n".join(problems)) if problems else st.success("Integrity check passed."))
    st.caption("The reviewer name recorded on approvals is set in the sidebar.")
    st.subheader("Approvals")
    st.dataframe([a.model_dump(mode="json") for a in ctx.store.list_approvals()], use_container_width=True)
    st.subheader("Audit log (append-only)")
    st.dataframe([{"time": e["ts"], "event": e["event"], "by": e["actor"], "gate": e["gate"], "details": json.dumps(e["details"])[:200]} for e in ctx.store.audit_events(200)],
                 use_container_width=True)


def main() -> None:
    st.set_page_config(page_title="AI-powered STLC", page_icon="🧪", layout="wide")
    st.sidebar.title("AI-powered STLC")
    st.sidebar.caption("CrewAI Flow + 4 agents. Humans approve every gate.")
    page = st.sidebar.radio("Navigate", PAGES, key="page")
    st.sidebar.text_input("Reviewer name", value="reviewer", key="reviewer")
    {"Dashboard": page_dashboard, "Requirements": page_requirements, "Test Plan": page_plan, "Test Design": page_design,
     "Automation & Execution": page_automation, "Reports & Traceability": page_reports, "Settings & Audit": page_settings}[page]()
