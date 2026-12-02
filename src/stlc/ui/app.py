"""Streamlit dashboard: requirements -> plan -> design -> automation/execution -> report, with explicit human gates."""
from __future__ import annotations

import json
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from ..config.llm import llm_config_problems, llm_status_message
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
from . import theme as T

PAGES = ["Dashboard", "Requirements", "Test Plan", "Test Design", "Automation & Execution", "Reports & Traceability", "Settings & Audit"]
ICONS = {"Dashboard": ":material/space_dashboard:", "Requirements": ":material/assignment:", "Test Plan": ":material/map:",
         "Test Design": ":material/account_tree:", "Automation & Execution": ":material/play_circle:",
         "Reports & Traceability": ":material/summarize:", "Settings & Audit": ":material/settings:"}
WIDE = {"width": "stretch", "hide_index": True}


@st.cache_resource(show_spinner=False)
def get_orch() -> Orchestrator:
    return Orchestrator(Context.build(Settings.load()))


# ---------------------------------------------------------------------------------------------- shared widgets
def reviewer() -> str:
    return (st.session_state.get("reviewer") or "reviewer").strip()


def show_validation(v: m.ValidationResult | None) -> None:
    if not v or not v.findings:
        st.success("No validation findings.", icon=":material/check_circle:")
        return
    order = {"BLOCKER": 0, "WARNING": 1}
    for f in sorted(v.findings, key=lambda x: order.get(x.level.value, 2)):
        text = f"**{f.code}** · {f.message}"
        if f.level.value == "BLOCKER":
            st.error(text, icon=":material/block:")
        elif f.level.value == "WARNING":
            st.warning(text, icon=":material/warning:")
        else:
            st.success(text, icon=":material/check_circle:")


def run_in_background() -> None:
    if get_orch().start_background() is None:
        st.warning("Another background job is still running.")


def approval_form(gate: Gate, ref: m.ArtifactRef, approve_label: str = "Approve", warning: str = "") -> None:
    orch = get_orch()
    if engine.WAIT_GATE.get(orch.state().status) != gate:
        return
    with st.container(border=True):
        st.markdown("#### :material/rate_review: Your decision")
        st.caption(f"Recorded against {ref.artifact_id} v{ref.version} (sha256 {ref.content_hash[:12]}…) as **{reviewer()}**.")
        if warning:
            st.warning(warning, icon=":material/gpp_maybe:")
        with st.form(f"decision_{gate.value}_{ref.artifact_id}_{ref.version}", border=False):
            comments = st.text_area("Comments", placeholder="Required when rejecting: say what must change.", key=f"c_{gate.value}_{ref.version}")
            c1, c2, _ = st.columns([1.3, 1, 3])
            ok = c1.form_submit_button(approve_label, type="primary", icon=":material/check:", width="stretch")
            no = c2.form_submit_button("Reject", icon=":material/close:", width="stretch")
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
    with st.container(border=True):
        st.error(orch.wait_text(), icon=":material/block:")
        with st.form(f"retry_{gate.value}", border=False):
            guidance = st.text_area("Guidance for the next attempt (optional)",
                                    help="You remain in control: nothing retries automatically.")
            if st.form_submit_button("Retry this phase", icon=":material/refresh:"):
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


def bullet(items: list[str]) -> str:
    return "\n".join(f"- {x}" for x in items) if items else "_None_"


@st.fragment(run_every=3)
def live_status() -> None:
    orch = get_orch()
    cur = orch.state()
    job = orch.ctx.store.running_job()
    last = st.session_state.get("_last_status")
    st.session_state["_last_status"] = cur.status.value
    if job:
        st.info(f"Working in the background · **{T.humanize(cur.status)}** · job {job['id']}", icon=":material/autorenew:")
    if last is not None and last != cur.status.value and not job:
        st.rerun()


# ---------------------------------------------------------------------------------------------- session dialogs
@st.dialog("Start a new testing session")
def new_session_dialog() -> None:
    orch = get_orch()
    st.write("Ends the current session and starts an empty one at **requirements intake**.")
    st.markdown("- Everything produced so far (artifacts, approvals, runs, reports, audit log) **stays stored** and is listed under "
                "*Settings & Audit → Sessions*.\n- The unconfirmed requirement draft is emptied.\n- Target settings are kept.")
    name = st.text_input("Name of the new session", placeholder="e.g. Sprint 14 regression")
    c1, c2 = st.columns(2)
    if c1.button("Start new session", type="primary", icon=":material/add:", width="stretch"):
        try:
            orch.start_new_session(reviewer(), name)
            st.session_state["_toast"] = "New testing session started."
            st.rerun()
        except WorkflowError as e:
            st.error(str(e))
    if c2.button("Cancel", width="stretch"):
        st.rerun()


@st.dialog("Start a new session and clear all data")
def clear_data_dialog() -> None:
    orch = get_orch()
    st.error("This **permanently deletes** the database (artifacts, approvals, audit log, sessions), generated scripts, run evidence, "
             "uploads, logs and exported reports.", icon=":material/delete_forever:")
    backup = st.checkbox("Write a database backup first (kept in data/backups)", value=True)
    keep = st.checkbox("Keep the target and authorisation settings", value=True)
    confirm = st.text_input("Type **CLEAR** to confirm")
    c1, c2 = st.columns(2)
    if c1.button("Clear data and start new", type="primary", icon=":material/delete:", disabled=confirm.strip() != "CLEAR", width="stretch"):
        try:
            info = orch.start_new_session_and_clear_data(reviewer(), keep_settings=keep, backup=backup)
            msg = "All data cleared; a new empty session started."
            if info["backup"]:
                msg += f" Backup: {info['backup']}"
            if info["not_removed"]:
                msg += f" ({len(info['not_removed'])} file(s) were in use and could not be removed.)"
            st.session_state["_toast"] = msg
            st.rerun()
        except WorkflowError as e:
            st.error(str(e))
    if c2.button("Cancel", width="stretch"):
        st.rerun()


# ---------------------------------------------------------------------------------------------- pages
def page_dashboard() -> None:
    orch = get_orch()
    ctx, state = orch.ctx, orch.state()
    session = ctx.store.current_session()
    T.page_header("Dashboard", "Where the testing cycle stands and what needs you next.", session.get("name", ""), T.status_pill(state.status))
    live_status()
    cfg = ctx.project.get()
    ai_ok = orch.ai_ready()
    s = ctx.settings
    T.cards([
        T.card("Workflow status", "", T.humanize(state.status), value_html=T.status_pill(state.status)),
        T.card("AI model", s.llm_model or "not configured", s.llm_provider or "set LLM_* in .env"),
        T.card("Target", cfg.env_label or "-", cfg.web_base_url or cfg.api_base_url or "no target configured"),
        T.card("Reviewer", reviewer(), "recorded on every approval"),
    ])
    st.write("")
    T.stepper(state, {})
    if not ai_ok:
        st.warning(orch.llm_message() + " You can still browse stored artifacts and edit requirements.", icon=":material/smart_toy:")
    T.next_action(orch.wait_text(state))
    busy = bool(ctx.store.running_job())
    if state.status == S.FAILED:
        st.error(state.last_error, icon=":material/error:")
        if st.button("Resume", type="primary", icon=":material/play_arrow:", disabled=busy):
            try:
                orch.resume_after_failure()
                run_in_background()
                st.rerun()
            except WorkflowError as e:
                st.error(str(e))
    elif engine.is_auto(state.status) and not busy:
        if st.button("Run next steps", type="primary", icon=":material/play_arrow:", help="Runs the automatic steps until the next human gate"):
            run_in_background()
            st.rerun()
    for g in (Gate.PHASE_1, Gate.PHASE_2, Gate.PHASE_3_PRE_EXEC, Gate.PHASE_3, Gate.PHASE_4):
        retry_form(g)

    left, right = st.columns([1.15, 1], gap="large")
    with left:
        st.markdown("##### Artifacts in this session")
        rows = []
        for label, ref, gate in [("Requirements baseline", state.baseline, Gate.BASELINE), ("Test plan", state.plan, Gate.PHASE_1),
                                 ("Test design", state.design, Gate.PHASE_2), ("Automation package", state.automation, Gate.PHASE_3_PRE_EXEC),
                                 ("Execution outcome", state.outcome, Gate.PHASE_3), ("Closure report", state.report, Gate.PHASE_4)]:
            approved = bool(ref and ctx.store.is_approved(gate, ref)) or (gate == Gate.BASELINE and ref is not None) \
                or (gate == Gate.PHASE_3_PRE_EXEC and state.approved_automation is not None)
            rows.append({"Artifact": label, "ID": f"{ref.artifact_id} v{ref.version}" if ref else "—",
                         "State": "Approved" if approved else ("Awaiting review" if ref and engine.WAIT_GATE.get(state.status) == gate else
                                                               ("Draft" if ref else "Not created"))})
        st.dataframe(rows, **WIDE)
        if state.outcome:
            st.markdown("##### Latest execution")
            T.totals(ctx.store.load(state.outcome).totals)
    with right:
        st.markdown("##### Recent activity")
        st.dataframe([{"Time (UTC)": e["ts"][11:19], "Event": e["event"].replace("_", " ").title(), "By": e["actor"]}
                      for e in ctx.store.audit_events(12)], **WIDE)


def page_requirements() -> None:
    orch = get_orch()
    ctx, state = orch.ctx, orch.state()
    svc = ctx.requirements
    T.page_header("Requirements", "Import or write requirements, then confirm an immutable baseline to start the cycle.", "Input")
    if state.status == S.WAITING_FOR_CLARIFICATION:
        with st.container(border=True):
            st.markdown("#### :material/help: Blocking questions (one clarification round)")
            rd: m.RequirementsReadinessReport = ctx.store.load(state.readiness)
            st.warning(rd.clarification_request)
            for f in rd.blockers:
                st.error(f"**{f.requirement_id} {f.ac_id}** [{f.category.value}] {f.message}  \n*Why this blocks testing:* {f.why_blocks_testing}")
            with st.form("clarify", border=False):
                answer = st.text_area("Your answer (covers all questions above)")
                if st.form_submit_button("Submit answer", type="primary", icon=":material/send:"):
                    try:
                        orch.submit_clarification(answer, reviewer())
                        run_in_background()
                        st.rerun()
                    except WorkflowError as e:
                        st.error(str(e))
    if state.readiness:
        with st.expander("Latest readiness report", expanded=state.status == S.BLOCKED_REQUIREMENTS, icon=":material/fact_check:"):
            rd = ctx.store.load(state.readiness)
            st.write(f"**{rd.status.value}** (review {rd.review_number}) · {rd.summary}")
            for f in rd.blockers + rd.non_blocking_findings:
                (st.error if f.severity.value == "BLOCKER" else st.info)(f"{f.requirement_id} {f.ac_id} [{f.category.value}] {f.message}")

    draft = svc.get_draft()
    t_draft, t_import, t_manual = st.tabs([f"Draft ({len(draft.requirements)})", "Import file", "Add manually"])
    with t_import:
        up = st.file_uploader("Upload requirements (" + ", ".join(SUPPORTED) + ")", key="uploader")
        if up is not None and st.button("Parse and add to draft", icon=":material/upload_file:"):
            try:
                data = up.getvalue()
                ctx.settings.uploads_dir.mkdir(parents=True, exist_ok=True)
                (ctx.settings.uploads_dir / Path(up.name).name).write_bytes(data)
                parsed = parse_file(up.name, data)
                for w in parsed.warnings:
                    st.warning(w)
                ids = svc.add_parsed(parsed)
                st.success(f"Added {len(ids)} requirement(s)." if ids else "This exact file was already imported.")
            except UnsupportedInput as e:
                st.error(str(e))
    with t_manual:
        with st.form("manual_req"):
            t = st.text_input("Title")
            d = st.text_area("Description / user story")
            p = st.selectbox("Priority", [x.value for x in m.Priority], index=1)
            n = st.text_area("Notes")
            a = st.text_area("Acceptance criteria (one per line)")
            if st.form_submit_button("Add requirement", icon=":material/add:") and t.strip():
                svc.add_manual(t, d, p, n, a.splitlines())
                st.rerun()
    with t_draft:
        if not draft.requirements:
            st.info("The draft is empty. Import a file or add a requirement manually.", icon=":material/inbox:")
        if draft.openapi_summary:
            with st.expander("OpenAPI context (never called automatically)"):
                st.code(draft.openapi_summary)
        for r in draft.requirements:
            with st.expander(f"**{r.id}** · {r.title}  ·  {r.priority.value} · {len(r.acceptance_criteria)} AC"):
                with st.form(f"edit_{r.id}"):
                    title = st.text_input("Title", r.title)
                    desc = st.text_area("Description / story", r.description)
                    prio = st.selectbox("Priority", [x.value for x in m.Priority], index=[x.value for x in m.Priority].index(r.priority.value))
                    notes = st.text_area("Notes", r.notes)
                    acs = st.text_area("Acceptance criteria (one per line; existing IDs are kept in order)", "\n".join(x.text for x in r.acceptance_criteria))
                    if st.form_submit_button("Save", icon=":material/save:"):
                        svc.update_from_text(r.id, title, desc, prio, notes, acs.splitlines())
                        st.rerun()
                st.caption("AC IDs: " + ", ".join(x.id for x in r.acceptance_criteria) + (f" · source: {r.source.filename} {r.source.location}" if r.source else ""))
                if st.button("Remove", key=f"rm_{r.id}", icon=":material/delete:"):
                    svc.remove(r.id)
                    st.rerun()

    with st.container(border=True):
        st.markdown("#### :material/verified: Confirm baseline")
        st.caption("A confirmed baseline is immutable. Later edits create a NEW baseline version and restart the cycle (everything stays stored).")
        force = False
        if state.status not in engine.NEW_BASELINE_ALLOWED:
            force = st.checkbox("I understand: abandon the current cycle and start over with a new baseline")
        with st.form("confirm_baseline", border=False):
            ok = st.checkbox("These requirements were reviewed and approved by a stakeholder (business owner / product owner / analyst).")
            go = st.form_submit_button("Confirm baseline", type="primary", icon=":material/lock:")
        if go:
            try:
                orch.confirm_baseline(reviewer(), ok, force=force)
                run_in_background()
                st.rerun()
            except (ValueError, WorkflowError) as e:
                st.error(str(e))
        if state.baseline and st.button("Edit current baseline as a new draft", icon=":material/edit:"):
            svc.load_baseline_into_draft(state.baseline)
            st.rerun()


def _plan_block(plan: m.TestPlan) -> None:
    with st.container(border=True):
        st.markdown(f"**Objective** \n{plan.objective}")
        c1, c2 = st.columns(2)
        c1.markdown("**In scope**\n" + bullet(plan.scope_in))
        c2.markdown("**Out of scope**\n" + bullet(plan.scope_out))
        st.markdown(f"**Test types:** {', '.join(t.value for t in plan.test_types)}  ·  **Environment:** {plan.environment_summary or '-'}")
    t1, t2, t3, t4 = st.tabs(["Approach", "Criteria", "Risks", "Data & assumptions"])
    with t1:
        st.markdown("**Approach**\n\n" + plan.test_approach + "\n\n**Coverage approach**\n\n" + plan.coverage_approach)
        st.markdown("**Regression approach:** " + plan.regression_approach)
        if plan.deliverables:
            st.markdown("**Deliverables**\n" + bullet(plan.deliverables))
    with t2:
        c1, c2 = st.columns(2)
        c1.markdown("**Entry criteria**\n" + bullet(plan.entry_criteria))
        c2.markdown("**Exit criteria**\n" + bullet(plan.exit_criteria))
    with t3:
        if plan.risks:
            st.dataframe([{"Risk": r.description, "Mitigation": r.mitigation} for r in plan.risks], **WIDE)
        else:
            st.caption("No risks recorded.")
    with t4:
        for title, items in (("Test data needs", plan.test_data_needs), ("Assumptions", plan.assumptions), ("Known limitations", plan.known_limitations),
                             ("Open observations", plan.open_observations)):
            if items:
                st.markdown(f"**{title}**\n" + bullet(items))
    if plan.revision_note:
        st.info("Revision note: " + plan.revision_note, icon=":material/history:")


def page_plan() -> None:
    orch = get_orch()
    state = orch.state()
    T.page_header("Test Plan", "Scope, approach, criteria and risks proposed by the QA Lead agent.", "Phase 1")
    live_status()
    if not state.plan:
        st.info("No test plan yet. Confirm a requirements baseline first.", icon=":material/info:")
        return
    rec = version_picker(state.plan, "Plan")
    plan = rec.model()
    st.caption(f"{rec.display_id} v{rec.version} · sha256 {rec.content_hash[:12]}… · baseline {plan.baseline_id} v{plan.baseline_version}")
    _plan_block(plan)
    with st.expander("Automated validation", expanded=state.status == S.WAITING_FOR_PHASE_1_APPROVAL, icon=":material/rule:"):
        show_validation(state.last_validation if state.status == S.WAITING_FOR_PHASE_1_APPROVAL else None)
    for q in ctx_assessments("PHASE_1"):
        with st.expander("QA Lead qualitative review (advisory)", icon=":material/psychology:"):
            st.write(q.overall_assessment)
            st.write(q.recommendations)
    approval_form(Gate.PHASE_1, state.plan)
    retry_form(Gate.PHASE_1)


def ctx_assessments(phase: str) -> list[m.QAPhaseAssessment]:
    return [a.model() for a in get_orch().ctx.store.list_artifacts(ArtifactType.QA_ASSESSMENT) if a.content.get("phase") == phase][-1:]


def page_design() -> None:
    orch = get_orch()
    state = orch.state()
    T.page_header("Test Design", "Scenarios, test cases and requirement coverage from the Test Design agent.", "Phase 2")
    live_status()
    if not state.design:
        st.info("The test design is created after the test plan is approved.", icon=":material/info:")
        return
    rec = version_picker(state.design, "Design")
    d: m.TestDesignPackage = rec.model()
    st.caption(f"{rec.display_id} v{rec.version} · plan {d.plan_id} v{d.plan_version} · baseline {d.baseline_id} v{d.baseline_version}")
    autos = sum(1 for t in d.test_cases if t.automation_candidate.value != "NO")
    uncovered = sum(1 for e in d.coverage_matrix if not e.test_case_ids)
    T.cards([T.card("Scenarios", str(len(d.scenarios))), T.card("Test cases", str(len(d.test_cases))),
             T.card("Automation candidates", str(autos)), T.card("Uncovered criteria", str(uncovered), "with a recorded reason")])
    st.write("")
    t1, t2, t3, t4 = st.tabs(["Test cases", "Scenarios", "Coverage matrix", "Open questions"])
    with t1:
        st.dataframe([{"ID": t.id, "v": t.version, "Title": t.title, "Scenario": t.scenario_id, "Type": t.test_type.value,
                       "Categories": ", ".join(c.value for c in t.categories), "Priority": t.priority.value, "REQ": ", ".join(t.requirement_ids),
                       "AC": ", ".join(t.ac_ids), "Automation": t.automation_candidate.value, "Regression": "yes" if t.regression_candidate else ""}
                      for t in d.test_cases], **WIDE)
        for t in d.test_cases:
            with st.expander(f"**{t.id}** · {t.title}"):
                st.write(t.objective)
                st.markdown("**Preconditions:** " + ("; ".join(t.preconditions) or "-"))
                st.dataframe([{"#": s.number, "Action": s.action, "Expected": s.expected_result} for s in t.steps], **WIDE)
                st.markdown(f"**Expected result:** {t.expected_result}")
                if t.exploratory_recommendation:
                    st.info("Exploratory charter (planning only, never executed): " + t.exploratory_rationale)
    with t2:
        st.dataframe([{"ID": s.id, "Title": s.title, "REQ": ", ".join(s.requirement_ids), "Cases": ", ".join(s.related_case_ids),
                       "Priority": s.priority.value} for s in d.scenarios], **WIDE)
    with t3:
        st.dataframe([{"REQ": e.requirement_id, "AC": e.ac_id, "Test cases": ", ".join(e.test_case_ids) or "—", "Uncovered reason": e.uncovered_reason}
                      for e in d.coverage_matrix], **WIDE)
    with t4:
        c1, c2 = st.columns(2)
        c1.markdown("**Open questions**\n" + bullet(d.open_questions))
        c2.markdown("**Assumptions**\n" + bullet(d.assumptions))
    if state.status == S.WAITING_FOR_PHASE_2_APPROVAL:
        with st.expander("Automated validation", expanded=True, icon=":material/rule:"):
            show_validation(state.last_validation)
    approval_form(Gate.PHASE_2, state.design)
    retry_form(Gate.PHASE_2)


def page_automation() -> None:
    orch = get_orch()
    ctx, state = orch.ctx, orch.state()
    T.page_header("Automation & Execution", "Review the generated scripts, authorise the run, then judge the outcome.", "Phase 3")
    live_status()
    cfg = ctx.project.get()
    if not state.automation:
        st.info("Automation is generated after the test design is approved.", icon=":material/info:")
        return
    pkg: m.AutomationPackage = ctx.store.load(state.automation)
    t_scripts, t_outcome = st.tabs(["Scripts", "Execution outcome"])
    with t_scripts:
        st.caption(f"{pkg.artifact_id} v{pkg.version} · {len(pkg.records)} script file(s) · env var names used: {', '.join(pkg.env_var_names) or '-'}")
        with st.expander("Static validation", expanded=pkg.static_validation.has_blocker, icon=":material/rule:"):
            show_validation(pkg.static_validation)
        if pkg.generation_notes or pkg.known_limitations:
            with st.expander("Generation notes & browser inspection", icon=":material/travel_explore:"):
                st.markdown(bullet(pkg.generation_notes + [f"Limitation: {x}" for x in pkg.known_limitations]))
                for note in pkg.generation_notes:
                    if note.startswith("Browser inspection:") and "Log: " in note:
                        folder = Path(note.rsplit("Log: ", 1)[1].strip()).parent
                        shots = sorted(folder.glob("*.png")) if folder.is_dir() else []
                        if shots:
                            st.caption("Screenshots taken by the agent (password fields masked; never sent to the model)")
                            cols = st.columns(3)
                            for i, shot in enumerate(shots[:9]):
                                cols[i % 3].image(str(shot), caption=shot.stem)
        for rec in pkg.records:
            with st.expander(f"`{rec.file_path}` · {', '.join(t for f in rec.functions for t in f.test_case_ids)}", icon=":material/code:"):
                st.code(ctx.automation.workspace_of(pkg).read(rec.file_path), language="python")
                st.caption(f"{rec.script_id} · sha256 {rec.file_hash}")
        approval_form(Gate.PHASE_3_PRE_EXEC, state.automation, "Approve and authorise execution",
                      warning=f"Approving authorises THIS exact AI-generated code (package {pkg.artifact_id} v{pkg.version}) to run on this machine against "
                              f"web={cfg.web_base_url or '-'} api={cfg.api_base_url or '-'} ({cfg.env_label}). Nothing has been executed yet. Read the scripts first.")
        retry_form(Gate.PHASE_3_PRE_EXEC)
    with t_outcome:
        if not state.outcome:
            st.info("No execution yet. Approve the scripts to authorise a run.", icon=":material/info:")
            return
        out: m.ExecutionOutcome = ctx.store.load(state.outcome)
        T.totals(out.totals)
        st.dataframe([{"Test case": r.test_case_id, "Outcome": r.status.value, "Health": r.execution_health.value, "Attempts": r.attempt, "Run": r.run_id,
                       "Summary": r.error_summary[:160]} for r in out.final_results], **WIDE)
        for i in out.unresolved_issues:
            if i.category == "POTENTIAL_APPLICATION_DEFECT":
                st.error(f"**{i.test_case_id}** · potential application defect · {i.summary}", icon=":material/bug_report:")
            else:
                st.warning(f"**{i.test_case_id}** · {i.category.replace('_', ' ').lower()} · {i.summary}", icon=":material/warning:")
        if out.repair_history:
            st.markdown("##### Self-healing history")
            for h in out.repair_history:
                with st.expander(f"{h.repair_request_id} · {h.test_case_id} · attempt {h.attempt_number}: {h.status.value} → {h.outcome_after or 'n/a'}",
                                 icon=":material/healing:"):
                    st.write(h.summary)
                    if h.diff_reference and Path(h.diff_reference).is_file():
                        st.code(Path(h.diff_reference).read_text(encoding="utf-8"), language="diff")
        with st.expander("Runs and evidence", icon=":material/folder_open:"):
            for rid in out.run_ids:
                st.write(f"**{rid}**")
                for p in sorted({p for r in out.final_results if r.run_id == rid for p in r.evidence_paths}):
                    st.caption(p)
        if state.status == S.WAITING_FOR_PHASE_3_APPROVAL:
            with st.expander("Automated validation", expanded=True, icon=":material/rule:"):
                show_validation(state.last_validation)
        approval_form(Gate.PHASE_3, state.outcome)
        retry_form(Gate.PHASE_3)
        if state.status in (S.WAITING_FOR_PHASE_3_APPROVAL, S.BLOCKED_PHASE_3):
            with st.expander("The scripts themselves are wrong? Regenerate them (new version, needs your approval again)", icon=":material/restart_alt:"):
                with st.form("regen_automation", border=False):
                    guidance = st.text_area("Guidance for the Automation Engineer (e.g. login steps, real button labels, base path of the API)")
                    if st.form_submit_button("Regenerate automation scripts", icon=":material/autorenew:"):
                        try:
                            orch.regenerate_automation(guidance, reviewer())
                            run_in_background()
                            st.rerun()
                        except WorkflowError as e:
                            st.error(str(e))


def page_reports() -> None:
    orch = get_orch()
    ctx, state = orch.ctx, orch.state()
    T.page_header("Reports & Traceability", "Closure report with deterministic metrics, and requirement-to-result traceability.", "Phase 4")
    live_status()
    t1, t2 = st.tabs(["Closure report", "Traceability matrix"])
    with t1:
        if not state.report:
            st.info("The closure report is generated after the execution outcome is approved.", icon=":material/info:")
        else:
            rep: m.TestClosureReport = ctx.store.load(state.report)
            st.caption(f"{rep.report_id} v{rep.version}")
            if state.status == S.COMPLETED:
                files = orch.export_reports()
                cols = st.columns(max(len(files), 1))
                for col, (name, path) in zip(cols, files.items()):
                    col.download_button(f"Download {name.upper()}", Path(path).read_bytes(), file_name=Path(path).name, key=f"dl_{name}",
                                        icon=":material/download:", width="stretch")
            with st.container(border=True):
                components.html(render_html(rep), height=720, scrolling=True)
            if state.status == S.WAITING_FOR_PHASE_4_APPROVAL:
                with st.expander("Automated validation", expanded=True, icon=":material/rule:"):
                    show_validation(state.last_validation)
            approval_form(Gate.PHASE_4, state.report, "Approve final report")
            retry_form(Gate.PHASE_4)
    with t2:
        rows = traceability_rows(ctx.store, state)
        st.dataframe(rows, **WIDE) if rows else st.info("Nothing to trace yet.", icon=":material/info:")


def page_settings() -> None:
    orch = get_orch()
    ctx = orch.ctx
    s = ctx.settings
    T.page_header("Settings & Audit", "Target under test, AI configuration, testing sessions and the append-only audit trail.", "Administration")
    t_target, t_api, t_ai, t_sessions, t_audit = st.tabs(["Target", "API specification", "AI & limits", "Sessions & data", "Audit log"])
    cfg = ctx.project.get()
    with t_target:
        with st.form("settings"):
            c1, c2 = st.columns(2)
            web = c1.text_input("Web base URL", cfg.web_base_url, help="e.g. http://localhost:3456")
            api = c2.text_input("API base URL", cfg.api_base_url, help="e.g. http://localhost:3456/api/v1")
            label = c1.text_input("Environment label (DEV, TEST, STAGING, QA, LOCAL)", cfg.env_label)
            names = c2.text_input("Credential env-var NAMES the tests may read (comma separated)", ", ".join(cfg.auth_env_var_names),
                                  help="Only names are stored; the values live in your environment or .env.")
            env_notes = st.text_area("Environment notes", cfg.environment_notes)
            data_notes = st.text_area("Test data notes (no secrets)", cfg.test_data_notes)
            auth = st.text_input("Auth description (no secrets)", cfg.auth_description)
            own = st.checkbox("I own this application or I am authorised to test it.", cfg.authorized_to_test)
            nonprod = st.checkbox("This is a development / test / staging environment, not production.", cfg.non_production_confirmed)
            discover = st.checkbox("Let the app inspect my target in a read-only browser (logs in with the test account): page snapshots before generation, "
                                   "and live browser tools the Automation Engineer uses to verify locators. Non-GET requests and other domains are blocked.",
                                   cfg.allow_ui_discovery)
            if st.form_submit_button("Save settings", type="primary", icon=":material/save:"):
                problems = ctx.project.save(m.ProjectConfig(web_base_url=web, api_base_url=api, env_label=label, environment_notes=env_notes,
                                                            test_data_notes=data_notes, auth_description=auth,
                                                            auth_env_var_names=[n.strip() for n in names.split(",") if n.strip()],
                                                            authorized_to_test=own, non_production_confirmed=nonprod, api_context=cfg.api_context,
                                                            allow_ui_discovery=discover))
                (st.warning("Saved, but: " + " ".join(problems)) if problems else st.success("Saved."))
    with t_api:
        st.caption(f"Current API context: {len(cfg.api_context):,} characters" +
                   (" (used as grounding for generated and repaired API tests)" if cfg.api_context else " (none)"))
        spec = st.file_uploader("OpenAPI / Swagger document (json or yaml)", key="api_spec")
        if spec is not None and st.button("Use as automation context", icon=":material/upload_file:"):
            try:
                parsed = parse_file(spec.name, spec.getvalue())
                if not parsed.openapi_summary:
                    st.error("This file is not an OpenAPI/Swagger document.")
                else:
                    ctx.project.save(cfg.model_copy(update={"api_context": parsed.openapi_summary}))
                    st.success(f"Stored an API summary of {len(parsed.openapi_summary):,} characters. Regenerate the automation scripts to use it.")
            except UnsupportedInput as e:
                st.error(str(e))
    with t_ai:
        (st.success if not llm_config_problems(s) else st.warning)(llm_status_message(s))
        st.dataframe([{"Limit": "Repair cycles per issue", "Value": f"{s.max_repair_cycles} (max 2)"},
                      {"Limit": "Flaky verification reruns", "Value": f"{s.flaky_verification_reruns} (max 2)"},
                      {"Limit": "Runner timeout", "Value": f"{s.runner_timeout_seconds} s"},
                      {"Limit": "LLM rate cap", "Value": f"{s.llm_max_rpm} requests/min"}], **WIDE)
        st.caption("Change these in .env and restart the dashboard.")
    with t_sessions:
        cur = ctx.store.current_session()
        st.markdown(f"**Current session:** {cur.get('name')} · started {(cur.get('started_at') or '')[:16].replace('T', ' ')} UTC")
        c1, c2, _ = st.columns([1, 1.3, 2])
        if c1.button("Start new session", icon=":material/add:", key="settings_new_session", width="stretch"):
            new_session_dialog()
        if c2.button("New session & clear data", icon=":material/delete_forever:", key="settings_clear", width="stretch"):
            clear_data_dialog()
        st.markdown("##### Session history")
        st.dataframe([{"Session": x["name"], "Started (UTC)": (x["started_at"] or "")[:16].replace("T", " "),
                       "Ended (UTC)": (x["ended_at"] or "")[:16].replace("T", " ") or "active", "Ended by": x["ended_by"] or "",
                       "Final status": T.humanize(x["end_status"]) if x["end_status"] else "", "Report": x["summary"].get("report", ""),
                       "Outcome": x["summary"].get("outcome", "")} for x in ctx.store.list_sessions()], **WIDE)
        st.markdown("##### Data")
        c1, c2, _ = st.columns([1, 1, 2])
        if c1.button("Create database backup", icon=":material/backup:", width="stretch"):
            st.success(f"Backup written to {ctx.store.backup(s.data_dir / 'backups' / 'stlc-backup.sqlite3')}")
        if c2.button("Run integrity check", icon=":material/verified_user:", width="stretch"):
            problems = check_integrity(ctx.store)
            (st.error("\n".join(problems)) if problems else st.success("Integrity check passed."))
    with t_audit:
        st.markdown("##### Approvals")
        st.dataframe([{"ID": a.approval_id, "Gate": a.gate.value, "Artifact": f"{a.artifact_id} v{a.artifact_version}", "Decision": a.decision.value,
                       "Reviewer": a.reviewer, "When (UTC)": a.timestamp, "Comments": a.comments} for a in ctx.store.list_approvals()], **WIDE)
        st.markdown("##### Audit log (append-only)")
        st.dataframe([{"Time (UTC)": e["ts"], "Event": e["event"], "By": e["actor"], "Gate": e["gate"], "Details": json.dumps(e["details"])[:200]}
                      for e in ctx.store.audit_events(200)], **WIDE)


def sidebar() -> str:
    orch = get_orch()
    with st.sidebar:
        T.brand()
        T.session_box(orch.ctx.store.current_session(), orch.state().status)
        page = st.radio("Navigate", PAGES, key="page", label_visibility="collapsed", format_func=lambda p: f"{ICONS[p]}  {p}")
        st.divider()
        st.text_input("Reviewer name", value="reviewer", key="reviewer", help="Recorded on every approval and session change.")
        with st.expander("Session", icon=":material/event_repeat:"):
            busy = bool(orch.ctx.store.running_job())
            if st.button("Start new session", icon=":material/add:", width="stretch", disabled=busy):
                new_session_dialog()
            if st.button("New session & clear data", icon=":material/delete_forever:", width="stretch", disabled=busy):
                clear_data_dialog()
            if busy:
                st.caption("Available when the background job finishes.")
    return page


def main() -> None:
    st.set_page_config(page_title="AI-powered STLC", page_icon=":material/biotech:", layout="wide")
    T.inject_css()
    page = sidebar()
    if st.session_state.get("_toast"):
        st.toast(st.session_state.pop("_toast"), icon=":material/check_circle:")
    {"Dashboard": page_dashboard, "Requirements": page_requirements, "Test Plan": page_plan, "Test Design": page_design,
     "Automation & Execution": page_automation, "Reports & Traceability": page_reports, "Settings & Audit": page_settings}[page]()
