"""Streamlit dashboard: requirements -> plan -> design -> automation/execution -> report, with explicit human gates."""
from __future__ import annotations

import hashlib
import inspect
import json
import re
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

from ..config.llm import llm_config_problems, llm_status_message
from ..config.settings import Settings
from ..domain import models as m
from ..domain.enums import ArtifactType, Decision, Gate, RegressionChange, TestOutcome, WorkflowStatus as S
from ..flows import engine
from ..flows.context import Context
from ..flows.orchestrator import Orchestrator, WorkflowError
from ..services.automation.static_checks import unified_diff
from ..services.compare import compare_content
from ..services.execution.regression import SELECTIONS, RegressionError
from ..services.execution.runner import RunnerError
from ..services.ingestion.layout import own_statements
from ..services.ingestion.parsers import MAX_BYTES, SUPPORTED, ParseResult, UnsupportedInput, parse_file
from ..services.reporting.defects import assertion_lines, defect_draft, defects_markdown, read_evidence
from ..services.reporting.exporters import render_html, report_with_decision
from ..services.reporting.matrix import traceability_rows
from ..services.validation.consistency import check_integrity
from . import studio as STUDIO
from . import theme as T

PAGES = ["Dashboard", "Requirements", "Test Plan", "Test Design", "Automation & Execution", "Reports & Traceability", "Regression", "Settings & Audit"]
ICONS = {"Dashboard": ":material/space_dashboard:", "Requirements": ":material/assignment:", "Test Plan": ":material/map:",
         "Test Design": ":material/account_tree:", "Automation & Execution": ":material/play_circle:",
         "Reports & Traceability": ":material/summarize:", "Regression": ":material/replay:", "Settings & Audit": ":material/settings:"}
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
    v = st.selectbox(f"{label} version", get_orch().ctx.store.artifact_versions(ref.artifact_id), index=0, key=f"ver_{ref.artifact_id}")
    rec = get_orch().ctx.store.get_artifact(ref.artifact_id, v)
    if v != ref.version:
        st.caption(f"Viewing an older version ({v}); the current version is {ref.version}.")
    return rec


def changes_since_previous(rec) -> None:
    """For a revised version: what is different from the one before, so nobody has to read the whole document again."""
    if rec is None or rec.version < 2:
        return
    old = get_orch().ctx.store.get_artifact(rec.display_id, rec.version - 1)
    if old is None:
        return
    rows = compare_content(old.content, rec.content)
    with st.expander(f"Changes since version {old.version} ({len(rows)})", expanded=bool(rows), icon=":material/difference:"):
        st.dataframe(rows, **WIDE) if rows else st.caption("The content is the same.")


def evidence_details(res: m.TestExecutionResult) -> None:
    """Everything recorded about one test that did not pass, in the order a person checks it."""
    secrets = get_orch().ctx.settings.secret_values()
    st.write(res.error_summary)
    if res.stack_trace:
        st.code(assertion_lines(res.stack_trace), language="text", wrap_lines=True)
    if http := read_evidence(res, ".http.txt", secrets):
        st.markdown("**API requests and responses**")
        st.code(http, language="http", wrap_lines=True)
    if page := read_evidence(res, ".aria.txt", secrets):
        st.markdown("**What the page showed**")
        st.code(page, language="yaml")
    for shot in [p for p in res.evidence_paths if p.endswith(".png") and Path(p).is_file()][:2]:
        st.image(shot, caption="Screenshot at the moment of failure")
    for i, trace in enumerate([p for p in res.evidence_paths if p.endswith("trace.zip") and Path(p).is_file()][:1]):
        st.download_button("Playwright trace", Path(trace).read_bytes(), file_name=f"{res.test_case_id}-trace.zip", key=f"trace_{res.run_id}_{res.test_case_id}_{i}",
                           icon=":material/download:", help="Open it at trace.playwright.dev or with: playwright show-trace <file>")
    st.caption(f"Run {res.run_id} · {res.test_function} · {res.attempt} execution(s)")


def bullet(items: list[str]) -> str:
    return "\n".join(f"- {x}" for x in items) if items else "_None_"


@st.fragment(run_every=3)
def live_status() -> None:
    orch = get_orch()
    cur = orch.state()
    job = orch.ctx.store.running_job()
    last, was_busy = st.session_state.get("_last_status"), st.session_state.get("_was_busy", False)
    st.session_state["_last_status"], st.session_state["_was_busy"] = cur.status.value, bool(job)
    if job:
        what = "Running the approved suite again" if job["kind"] == "regression" else T.humanize(cur.status)
        st.info(f"Working in the background · **{what}** · job {job['id']}", icon=":material/autorenew:")
    if not job and (was_busy or last is not None and last != cur.status.value):      # a regression run ends without a new workflow status
        st.rerun()


# ---------------------------------------------------------------------------------------------- live studio
@st.fragment(run_every=2)
def studio_panel() -> None:
    """The animated crew. Re-sent every 2 s; the component keeps its own animation state and only plays what is new."""
    orch = get_orch()
    try:
        scene = STUDIO.scene_for(orch)
    except Exception as e:      # noqa: BLE001 - the studio is a view; it must never take the dashboard down
        st.caption(f"The live studio is unavailable: {e}")
        return
    action = STUDIO.studio(scene)
    if not isinstance(action, dict) or action.get("n") == st.session_state.get("_studio_n"):
        return
    st.session_state["_studio_n"] = action.get("n")
    kind = action.get("action")
    if kind == "agent" and action.get("agent") in STUDIO.AGENTS:
        st.session_state["_studio_agent"] = action["agent"]
        st.rerun(scope="app")
    elif kind == "page" and action.get("page") in PAGES:
        st.session_state["_goto"] = action["page"]
        st.rerun(scope="app")
    elif kind == "validation":
        st.session_state["_studio_validation"] = True
        st.rerun(scope="app")
    elif kind == "run" and engine.is_auto(orch.state().status) and not orch.ctx.store.running_job():
        run_in_background()
    elif kind == "resume" and orch.state().status == S.FAILED and not orch.ctx.store.running_job():
        try:
            orch.resume_after_failure()
            run_in_background()
        except WorkflowError as e:
            st.toast(str(e), icon=":material/error:")


@st.dialog("Crew member", width="large")
def agent_dialog(agent: str) -> None:
    store = get_orch().ctx.store
    st.markdown(f"### {STUDIO.NAMES[agent]}")
    st.caption(STUDIO.ROLES[agent])
    rows = STUDIO.agent_history(store, agent)
    st.markdown("##### What it did in this session")
    if rows:
        st.dataframe([{"Time (UTC)": e["ts"][11:19], "What": e["text"], "Event": e["kind"].replace("_", " ").title()} for e in rows], **WIDE)
    else:
        st.caption("Nothing recorded yet in this session.")
    outs = STUDIO.agent_outputs(store, agent)[:12]
    st.markdown("##### What it produced (newest first)")
    if outs:
        st.dataframe([{"Artifact": f"{a.display_id} v{a.version}", "Type": a.type.value.replace("_", " ").title(),
                       "Created (UTC)": a.created_at[:19].replace("T", " ")} for a in outs], **WIDE)
    else:
        st.caption("No artifacts yet.")


@st.dialog("Validation desk", width="large")
def validation_dialog() -> None:
    orch = get_orch()
    st.caption("Rule-based checks (no AI) that every draft must pass before it reaches an approval gate.")
    st.markdown("##### Latest findings")
    show_validation(orch.state().last_validation)
    rows = [e for e in reversed(orch.ctx.store.activity_events(400)) if e["kind"] in ("VALIDATION", "AGENT_SENT_BACK")][:20]
    st.markdown("##### Recent checks in this session")
    if rows:
        st.dataframe([{"Time (UTC)": e["ts"][11:19], "Result": e["text"]} for e in rows], **WIDE)
    else:
        st.caption("No checks recorded yet in this session.")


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
    show_studio = st.toggle("Live studio", value=True, key="show_studio",
                            help="Every move in the studio comes from real events of this session. Click a crew member to see what it did.")
    if show_studio:
        studio_panel()
        if (agent := st.session_state.pop("_studio_agent", None)) in STUDIO.AGENTS:
            agent_dialog(agent)
        elif st.session_state.pop("_studio_validation", False):
            validation_dialog()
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
    if not show_studio:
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


# older Streamlit versions cannot show the limit; the parser enforces it anyway
UPLOAD_LIMIT = {"max_upload_size": MAX_BYTES // 1_000_000} if "max_upload_size" in inspect.signature(st.file_uploader).parameters else {}


def as_text(text: str) -> str:
    """Text from a file, shown as it is: nothing in it is taken as Markdown, an image or an icon."""
    text = re.sub(r"([\\`*_{}\[\]<>#$|~:])", r"\\\1", text.strip()).replace("\n", " ")
    return re.sub(r"^(\d*)([.)+-])", r"\1\\\2", text)               # "1. Purpose" is no list


def import_panel(orch: Orchestrator) -> None:
    """Upload or paste -> see what was recognised -> add. Nothing is stored before the last step."""
    svc, ss = orch.ctx.requirements, st.session_state
    turn = ss.setdefault("import_turn", 0)                  # new widget keys after an import: an empty form for the next file
    how = st.segmented_control("Source", ["Upload a file", "Paste text"], default="Upload a file", key="import_how", label_visibility="collapsed")
    if how == "Paste text":
        pasted = st.text_area("Paste requirements in any layout, for example from an e-mail, Jira or Confluence", height=220, key=f"paste_{turn}")
        data = pasted.strip().encode()
        name = f"pasted text {hashlib.sha256(data).hexdigest()[:8]}.md"
    else:
        up = st.file_uploader("Upload requirements (" + ", ".join(SUPPORTED) + ")", key=f"uploader_{turn}", **UPLOAD_LIMIT,
                              help="No fixed layout is needed: headings, numbered chapters, tables, user stories, Given/When/Then, or plain lines.")
        name, data = (up.name, up.getvalue()) if up is not None else ("", b"")
    if not data:
        return
    key = hashlib.sha256(name.encode() + data).hexdigest()
    if ss.get("import_key") != key:
        try:
            ss["import_result"] = parse_file(name, data)
        except UnsupportedInput as e:
            st.error(str(e))
            return
        ss["import_key"], ss["import_read"] = key, ss.get("import_read", 0) + 1
    parsed: ParseResult = ss["import_result"]
    by_ai = any(i.location == "read by AI" for i in parsed.items)
    bare = sum(not i.acceptance_criteria for i in parsed.items)
    if parsed.items:
        st.markdown(f"##### Found {len(parsed.items)} requirement(s) with {sum(len(i.acceptance_criteria) for i in parsed.items)} acceptance criteria")
        st.caption("Check that this matches your file, and untick what is not a requirement. You can edit everything in the draft afterwards.")
    for w in parsed.warnings:
        st.warning(as_text(w), icon=":material/warning:")
    if bare:
        st.warning(f"{bare} requirement(s) have no acceptance criteria. Without them nothing can be tested.", icon=":material/rule:")
    if any(s.file_hash == parsed.source.file_hash for s in svc.get_draft().sources):
        st.info("This exact file is already in the draft. Remove its requirements first to import it again.", icon=":material/info:")
        return
    if by_ai and st.button("Undo the AI reading", icon=":material/undo:"):
        ss["import_key"] = ""
        st.rerun()
    if parsed.text and not by_ai:
        can = orch.ai_ready()
        if parsed.doubtful:
            st.info("Is something missing or wrong? AI can read the file instead. Every criterion is then compared with your file, and what is not in it is left out."
                    if can else "Is something missing or wrong? With an AI model configured (.env), the app can also read free text.", icon=":material/smart_toy:")
        if can and st.button("Read it with AI", icon=":material/smart_toy:", help="Sends the text of this file to your configured AI model. Nothing is added to the draft yet."):
            try:
                with st.spinner("The QA Lead is reading the file…"):
                    ss["import_result"] = orch.read_with_ai(parsed)
                ss["import_read"] += 1
                st.rerun()
            except WorkflowError as e:
                st.error(str(e))
    said = {n: own_statements(it.title, it.description) for n, it in enumerate(parsed.items) if not it.acceptance_criteria}
    usable = sum(bool(v) for v in said.values())
    if usable and st.checkbox(f"Use the requirement's own sentences as its acceptance criteria ({usable} of {bare} without criteria)", key=f"own_{ss['import_read']}",
                              help="For files that only say 'The system shall …'. The sentences are copied word for word."):
        parsed = parsed.model_copy(update={"items": [it.model_copy(update={"acceptance_criteria": said[n]}) if said.get(n) else it for n, it in enumerate(parsed.items)]})
    keep = []
    if parsed.items:
        rows = sum(3 + len(i.acceptance_criteria) for i in parsed.items)
        with st.container(border=True, **({"height": 520} if rows > 16 else {})):
            for n, it in enumerate(parsed.items):
                mark = ("1 criterion" if len(it.acceptance_criteria) == 1 else f"{len(it.acceptance_criteria)} criteria") if it.acceptance_criteria else ":orange[no criteria]"
                if st.checkbox(f"**{as_text(it.title)}** · {it.priority.value} · {mark}", value=True, key=f"keep_{ss['import_read']}_{n}"):
                    keep.append(it)
                if it.description:
                    st.caption(as_text(it.description[:300]))
                if it.acceptance_criteria:
                    st.markdown("\n".join(f"{i}. {as_text(a)}" for i, a in enumerate(it.acceptance_criteria, 1)))
                if it.hint:
                    st.caption(f":material/info: {it.hint}")
    if parsed.skipped:
        with st.expander(f"Not taken as a requirement ({len(parsed.skipped)})", icon=":material/playlist_remove:"):
            st.caption("Headings, chapters and lines that were left out. If a requirement is among them, add it under 'Add manually'.")
            st.markdown("\n".join(f"- {as_text(t[:300])}" for t in parsed.skipped[:200]))
    if parsed.openapi_summary:
        st.code(parsed.openapi_summary[:4000])
    if not keep and not parsed.openapi_summary:
        return
    if st.button(f"Add {len(keep)} requirement(s) to the draft" if keep else "Add the API description to the draft", type="primary", icon=":material/add:"):
        orch.ctx.settings.uploads_dir.mkdir(parents=True, exist_ok=True)
        (orch.ctx.settings.uploads_dir / Path(name).name).write_bytes(data)
        ids = svc.add_parsed(parsed.model_copy(update={"items": keep}))
        ss["_toast"] = f"Added {len(ids)} requirement(s) to the draft." if ids else "API description added to the draft."
        ss["import_turn"], ss["import_key"] = turn + 1, ""
        st.rerun()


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
        import_panel(orch)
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
                    acs = st.text_area("Acceptance criteria (one per line; a line keeps its ID when you move or reword it)", "\n".join(x.text for x in r.acceptance_criteria))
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
    changes_since_previous(rec)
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
    changes_since_previous(rec)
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


def suite_download(orch: Orchestrator) -> None:
    if not orch.state().approved_automation:
        return
    try:
        name, data = orch.suite_zip()
    except Exception as e:      # noqa: BLE001 - e.g. a script file was changed on disk: say so, keep the page usable
        st.warning(f"The scripts cannot be exported: {e}")
        return
    st.download_button("Download the approved scripts", data, file_name=name, mime="application/zip", icon=":material/folder_zip:",
                       help="Plain pytest + Playwright with a README. Runs in any repository or CI without this application.")


def outcome_issues(ctx: Context, out: m.ExecutionOutcome) -> None:
    results = {r.test_case_id: r for r in out.final_results}
    pkg = ctx.store.get_artifact(out.automation_id, out.final_automation_version)
    design_rec = ctx.store.get_artifact(pkg.content["design_id"], pkg.content["design_version"]) if pkg else None
    design: m.TestDesignPackage | None = design_rec.model() if design_rec else None
    base_rec = ctx.store.get_artifact(design.baseline_id, design.baseline_version) if design else None
    baseline = base_rec.model() if base_rec else None
    cases = {t.id: t for t in design.test_cases} if design else {}
    cfg, secrets = ctx.project.get(), ctx.settings.secret_values()
    target = cfg.web_base_url or cfg.api_base_url
    for i in out.unresolved_issues:
        defect = i.category == "POTENTIAL_APPLICATION_DEFECT"
        label = "potential application defect" if defect else i.category.replace("_", " ").lower()
        res = results.get(i.test_case_id)
        with st.expander(f"**{i.test_case_id}** · {label} · {i.summary[:140]}", icon=":material/bug_report:" if defect else ":material/warning:"):
            if res is None:
                continue
            if defect:
                t_ev, t_draft = st.tabs(["Evidence", "Defect draft"])
                with t_draft:
                    text = defect_draft(res, cases.get(i.test_case_id), baseline, cfg.env_label, target, secrets)
                    st.caption("Assembled from the approved test case and the recorded evidence. Check it before you file it.")
                    st.code(text, language="markdown", wrap_lines=True)
                with t_ev:
                    evidence_details(res)
            else:
                evidence_details(res)
    if any(r.status == TestOutcome.FAILED for r in out.final_results):
        st.download_button("Download all defect drafts", defects_markdown(ctx.store, out, design, baseline, cfg.env_label, target, secrets),
                           file_name=f"defects_{out.artifact_id}_v{out.version}.md", mime="text/markdown", icon=":material/download:")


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
        if pkg.version > 1 and (before := ctx.store.get_artifact(pkg.artifact_id, pkg.version - 1)):
            diff = unified_diff(ctx.automation.files_of(before.model()), ctx.automation.files_of(pkg))
            with st.expander(f"Changes since version {pkg.version - 1}", icon=":material/difference:"):
                st.code(diff or "The script files are the same.", language="diff")
        for rec in pkg.records:
            with st.expander(f"`{rec.file_path}` · {', '.join(t for f in rec.functions for t in f.test_case_ids)}", icon=":material/code:"):
                st.code(ctx.automation.workspace_of(pkg).read(rec.file_path), language="python")
                st.caption(f"{rec.script_id} · sha256 {rec.file_hash}")
        approval_form(Gate.PHASE_3_PRE_EXEC, state.automation, "Approve and authorise execution",
                      warning=f"Approving authorises THIS exact AI-generated code (package {pkg.artifact_id} v{pkg.version}) to run on this machine against "
                              f"web={cfg.web_base_url or '-'} api={cfg.api_base_url or '-'} ({cfg.env_label}). Nothing has been executed yet. Read the scripts first.")
        retry_form(Gate.PHASE_3_PRE_EXEC)
        suite_download(orch)
    with t_outcome:
        if not state.outcome:
            st.info("No execution yet. Approve the scripts to authorise a run.", icon=":material/info:")
            return
        out: m.ExecutionOutcome = ctx.store.load(state.outcome)
        T.totals(out.totals)
        st.dataframe([{"Test case": r.test_case_id, "Outcome": r.status.value, "Health": r.execution_health.value, "Attempts": r.attempt, "Run": r.run_id,
                       "Summary": r.error_summary[:160]} for r in out.final_results], **WIDE)
        outcome_issues(ctx, out)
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


DOWNLOAD_LABELS = {"html": "Report (HTML)", "pdf": "Report (PDF)", "xlsx": "Report (Excel)", "json": "Report (JSON)", "defects": "Defects (Markdown)",
                   "csv_test_cases": "Test cases (CSV)", "csv_coverage": "Coverage (CSV)", "csv_results": "Results (CSV)"}


def report_downloads(orch: Orchestrator) -> None:
    try:
        files = orch.export_reports(reuse=True)
    except Exception as e:      # noqa: BLE001 - the report is approved and stored; only its files could not be written
        st.error(f"The report files could not be written: {type(e).__name__}: {e}. Free some disk space or check the data folder, then reload this page.")
        return
    main_files = {k: p for k, p in files.items() if not k.startswith("junit_")}
    cols = st.columns(4)
    for i, (name, path) in enumerate(main_files.items()):
        cols[i % 4].download_button(DOWNLOAD_LABELS.get(name, name), Path(path).read_bytes(), file_name=Path(path).name, key=f"dl_{name}",
                                    icon=":material/download:", width="stretch")
    junit = {k: p for k, p in files.items() if k.startswith("junit_")}
    if junit:
        with st.expander(f"JUnit XML of each run ({len(junit)})", icon=":material/lab_profile:"):
            for name, path in junit.items():
                st.download_button(Path(path).name, Path(path).read_bytes(), file_name=Path(path).name, key=f"dl_{name}", icon=":material/download:")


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
                report_downloads(orch)
            with st.container(border=True):
                components.html(render_html(report_with_decision(ctx.store, state.report)), height=720, scrolling=True)
            if state.status == S.WAITING_FOR_PHASE_4_APPROVAL:
                with st.expander("Automated validation", expanded=True, icon=":material/rule:"):
                    show_validation(state.last_validation)
            approval_form(Gate.PHASE_4, state.report, "Approve final report")
            retry_form(Gate.PHASE_4)
    with t2:
        rows = traceability_rows(ctx.store, state)
        st.dataframe(rows, **WIDE) if rows else st.info("Nothing to trace yet.", icon=":material/info:")


CHANGE_TEXT = {RegressionChange.NEWLY_FAILING: "Newly failing", RegressionChange.STILL_FAILING: "Still failing", RegressionChange.FIXED: "Fixed",
               RegressionChange.NOW_PASSING: "Now passing", RegressionChange.STILL_PASSING: "Still passing", RegressionChange.INCONCLUSIVE: "Inconclusive"}


def page_regression() -> None:
    orch = get_orch()
    ctx = orch.ctx
    T.page_header("Regression", "Run an approved suite again after a fix or a new build, and see what changed.", "After approval")
    live_status()
    suites = ctx.regression.approved_suites()
    if not suites:
        st.info("A suite can be run again once its execution outcome is approved (Automation & Execution page).", icon=":material/info:")
        return
    ref = suites[0]
    if len(suites) > 1:
        ref = st.selectbox("Suite", suites, format_func=lambda r: f"{r.artifact_id} v{r.version}", help="Every execution outcome that was approved, newest first.")
    out: m.ExecutionOutcome = ctx.store.load(ref)
    cfg = ctx.project.get()
    job, last = ctx.store.running_job(), ctx.store.last_job()
    with st.container(border=True):
        st.markdown(f"**{out.automation_id} v{out.final_automation_version}** · the scripts behind the approved outcome {ref.artifact_id} v{ref.version}")
        selection = st.radio("What to run", list(SELECTIONS), format_func=lambda k: f"{SELECTIONS[k]} ({len(ctx.regression.select(ref, k))})", key="reg_selection")
        st.caption(f"Runs on this machine against web={cfg.web_base_url or '-'} api={cfg.api_base_url or '-'} ({cfg.env_label}), recorded as requested by {reviewer()}. "
                   "No AI is used and nothing is repaired.")
        if st.button("Run now", type="primary", icon=":material/replay:", disabled=bool(job)):
            try:
                orch.start_regression(ref, selection, reviewer())
                st.rerun()
            except (RegressionError, RunnerError, WorkflowError) as e:
                st.error(str(e))
        if last and last["kind"] == "regression" and last["status"] == "FAILED":
            st.error(f"The last regression run stopped: {last['error']}", icon=":material/error:")
    runs = ctx.regression.history(ref)
    if not runs:
        st.info("This suite has not been run again yet.", icon=":material/info:")
        return
    chosen = st.selectbox("Result", list(reversed(runs)), format_func=lambda r: f"{r.regression_id} · {r.finished_at[:16].replace('T', ' ')} UTC · {SELECTIONS.get(r.selection, r.selection)}")
    T.totals(chosen.totals)
    broke = [c.test_case_id for c in chosen.changes if c.change == RegressionChange.NEWLY_FAILING]
    fixed = [c.test_case_id for c in chosen.changes if c.change == RegressionChange.FIXED]
    unclear = [c.test_case_id for c in chosen.changes if c.change == RegressionChange.INCONCLUSIVE]
    if broke:
        st.error(f"Newly failing: {', '.join(broke)}", icon=":material/trending_down:")
    if fixed:
        st.success(f"Fixed: {', '.join(fixed)}", icon=":material/check_circle:")
    if unclear:
        st.warning(f"No clear result: {', '.join(unclear)}", icon=":material/help:")
    if not (broke or fixed or unclear):
        st.info("Nothing changed since the last known results.", icon=":material/check_circle:")
    st.dataframe([{"Test case": c.test_case_id, "Before": T.humanize(c.before) if c.before else "No result", "From": c.before_source, "Now": T.humanize(c.after),
                   "Change": CHANGE_TEXT[c.change]} for c in chosen.changes], **WIDE)
    for r in chosen.results:
        if r.status != TestOutcome.PASSED:
            with st.expander(f"**{r.test_case_id}** · {T.humanize(r.status.value)} · {r.error_summary[:140]}", icon=":material/search:"):
                evidence_details(r)
    if len(runs) > 1:
        st.markdown("##### History")
        first = {r.test_case_id: r.status.value for r in out.final_results}
        shown = runs[-8:]
        tables = [{r.test_case_id: r.status.value for r in rep.results} for rep in shown]
        st.dataframe([{"Test case": tc, "Approved run": T.humanize(first[tc]) if tc in first else "",
                       **{rep.regression_id: T.humanize(t[tc]) if tc in t else "" for rep, t in zip(shown, tables, strict=True)}} for tc in out.selected_test_ids], **WIDE)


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
        if st.session_state.get("_goto") in PAGES:          # navigation requested by a click in the live studio
            st.session_state["page"] = st.session_state.pop("_goto")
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
     "Automation & Execution": page_automation, "Reports & Traceability": page_reports, "Regression": page_regression, "Settings & Audit": page_settings}[page]()
