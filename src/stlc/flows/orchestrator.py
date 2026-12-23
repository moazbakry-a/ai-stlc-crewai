"""Application-level workflow API used by the Streamlit UI and the CLI. All state changes go through here."""
from __future__ import annotations

import logging
import shutil
import sys
import threading
import traceback
from collections.abc import Callable
from datetime import datetime

from ..agents.protocol import AgentError
from ..config.llm import llm_ready, llm_status_message
from ..config.logs import configure_logging, release_log_file
from ..config.settings import SPEC_MAX_CLARIFICATION_CYCLES, SPEC_MAX_REFINEMENTS
from ..database.store import now_iso
from ..domain import models as m
from ..domain.enums import Decision, Gate, WorkflowStatus as S
from ..services import traceability as tr
from ..services.automation.export import suite_zip
from ..services.execution.regression import RegressionError
from ..services.execution.runner import RunnerError
from ..services.ingestion.ai_reader import to_result
from ..services.ingestion.parsers import ParseResult
from ..services.reporting.exporters import existing_export, export_all
from . import engine
from .context import Context
from .steps import PhaseSteps

log = logging.getLogger("stlc")
MAX_STEPS_PER_ADVANCE = 60          # hard stop against any routing bug
HEARTBEAT_SECONDS = 30

WAIT_TEXT = {
    S.REQUIREMENTS_INTAKE: "Add requirements and confirm a baseline.",
    S.WAITING_FOR_CLARIFICATION: "Answer the blocking questions (Requirements page).",
    S.WAITING_FOR_PHASE_1_APPROVAL: "Approve or reject the Test Plan (Test Plan page).",
    S.WAITING_FOR_PHASE_2_APPROVAL: "Approve or reject the Test Design (Test Design page).",
    S.WAITING_FOR_AUTOMATION_EXECUTION_APPROVAL: "Review the generated scripts and authorise execution (Automation & Execution page).",
    S.WAITING_FOR_PHASE_3_APPROVAL: "Approve or reject the execution outcome (Automation & Execution page).",
    S.WAITING_FOR_PHASE_4_APPROVAL: "Approve or reject the closure report (Reports & Traceability page).",
    S.COMPLETED: "The STLC cycle is complete. Reports are available.",
}
RETRY_TARGET = {Gate.PHASE_1: S.TEST_PLAN_GENERATION, Gate.PHASE_2: S.TEST_DESIGN, Gate.PHASE_3_PRE_EXEC: S.AUTOMATION_GENERATION,
                Gate.PHASE_3: S.EXECUTION_AND_BOUNDED_SELF_HEALING, Gate.PHASE_4: S.CLOSURE_REPORT_GENERATION}


def _rmtree(folder, failures: list[str]) -> None:
    """Remove a folder, collecting (not raising) paths that cannot be removed, e.g. a file still open on Windows."""
    def record(_func, path, _exc):
        failures.append(str(path))
    if sys.version_info >= (3, 12):
        shutil.rmtree(folder, onexc=record)
    else:
        shutil.rmtree(folder, onerror=record)


class WorkflowError(Exception):
    """A user-facing, expected problem (wrong state, missing input...)."""


class Orchestrator:
    def __init__(self, ctx: Context, mode: str = "flow"):
        """mode='flow' uses the CrewAI Flow (production). mode='direct' calls the same steps without CrewAI (unit tests only)."""
        self.ctx, self.mode = ctx, mode
        self.steps = PhaseSteps(ctx)
        self._flow_cls = None

    # ------------------------------------------------------------------ queries
    def state(self) -> m.WorkflowState:
        return self.ctx.store.get_workflow()

    def wait_text(self, st: m.WorkflowState | None = None) -> str:
        st = st or self.state()
        if st.status in engine.STOPPED_STATUSES and st.status != S.COMPLETED:
            return st.message or st.status.value
        return st.message if st.message and engine.is_auto(st.status) else WAIT_TEXT.get(st.status, st.message or st.status.value)

    def llm_message(self) -> str:
        return llm_status_message(self.ctx.settings)

    def ai_ready(self) -> bool:
        return self.ctx.gateway is not None and (llm_ready(self.ctx.settings) if hasattr(self.ctx.gateway, "ready") else True)

    def _ensure_idle(self) -> None:
        if self.ctx.store.running_job():
            raise WorkflowError("A background job is running; wait until it finishes.")

    # ------------------------------------------------------------------ requirement files
    def read_with_ai(self, parsed: ParseResult) -> ParseResult:
        """Let the QA Lead sort a file the rules cannot follow. Nothing is stored: the person compares the result with the file and adds it."""
        if not self.ai_ready():
            raise WorkflowError(self.llm_message())
        if not parsed.text.strip():
            raise WorkflowError("There is no text to read in this file.")
        self._ensure_idle()
        try:
            found = self.ctx.gateway.extract_requirements(parsed.text)
        except AgentError as e:
            raise WorkflowError(str(e)) from e
        out = to_result(found, parsed)
        self.ctx.store.audit("REQUIREMENTS_READ_WITH_AI", details={"file": parsed.source.filename, "requirements": len(out.items),
                                                                   "criteria": sum(len(i.acceptance_criteria) for i in out.items)})
        return out

    # ------------------------------------------------------------------ human actions
    def confirm_baseline(self, reviewer: str, stakeholder_review_confirmed: bool, force: bool = False) -> m.WorkflowState:
        c, st = self.ctx, self.state()
        if st.status not in engine.NEW_BASELINE_ALLOWED and not force:
            raise WorkflowError(f"A baseline cannot be confirmed while the workflow is {st.status.value}. Tick 'abandon the current cycle' to start over (everything stays stored).")
        self._ensure_idle()
        lineage = st.baseline.artifact_id if st.baseline else None
        old = c.store.load(st.baseline) if st.baseline else None
        ref, _ = c.requirements.confirm_baseline(reviewer, stakeholder_review_confirmed, lineage)
        if old is not None:
            impact = tr.baseline_impact(old, c.store.load(ref), c.store.list_links())
            c.store.audit("BASELINE_IMPACT", actor=reviewer, details=impact)
        fresh = m.WorkflowState(baseline=ref, status=S.REQUIREMENTS_READINESS, message="Baseline confirmed; assessing readiness.")
        c.store.audit("NEW_CYCLE_STARTED", actor=reviewer, details={"baseline": ref.model_dump(), "previous_status": st.status.value})
        return c.store.set_workflow(fresh)

    def submit_clarification(self, response: str, reviewer: str = "user") -> m.WorkflowState:
        c, st = self.ctx, self.state()
        if st.status != S.WAITING_FOR_CLARIFICATION:
            raise WorkflowError("No clarification is currently requested.")
        if not response.strip():
            raise WorkflowError("Please write your answer to the blocking questions.")
        open_req = [x for x in c.store.list_clarifications(st.baseline.artifact_id) if x["status"] == "OPEN"]
        if not open_req or st.clarification_cycles >= SPEC_MAX_CLARIFICATION_CYCLES:
            raise WorkflowError("There is no open clarification request (only one clarification cycle is allowed per baseline).")
        if not c.store.answer_clarification(open_req[-1]["id"], response.strip()):
            return st                                         # already answered (double click)
        c.store.audit("CLARIFICATION_ANSWERED", actor=reviewer, details={"id": open_req[-1]["id"]})
        c.store.activity("DECISION", "reviewer", f"{reviewer} answered the QA Lead's questions", gate="CLARIFICATION", decision="ANSWERED",
                         reviewer=reviewer)
        st = st.model_copy(update={"clarification_cycles": st.clarification_cycles + 1})
        return c.store.set_workflow(st.model_copy(update={"status": S.REQUIREMENTS_REASSESSMENT, "message": "Reassessing with your answers (the single reassessment)."}))

    def decide(self, gate: Gate, ref: m.ArtifactRef, decision: Decision, reviewer: str, comments: str = "") -> m.WorkflowState:
        # The approval record and the workflow transition are written in ONE transaction: a crash in between can no longer
        # leave a stored approval with the workflow still waiting at the gate (which made the gate impossible to pass).
        with self.ctx.store.tx():
            st = self._decide_in_tx(gate, ref, decision, reviewer, comments)
        if st.status == S.COMPLETED and gate == Gate.PHASE_4 and decision == Decision.APPROVED:
            try:
                self.export_reports()
            except Exception as e:     # noqa: BLE001 - the approval is already recorded; a full disk must not make it look refused
                log.error("report export failed: %s", traceback.format_exc())
                self.ctx.store.audit("REPORT_EXPORT_FAILED", details={"error": f"{type(e).__name__}: {str(e)[:200]}"})
        return self.state()

    def _decide_in_tx(self, gate: Gate, ref: m.ArtifactRef, decision: Decision, reviewer: str, comments: str) -> m.WorkflowState:
        c = self.ctx
        rec, created = c.approvals.decide(gate, ref, decision, reviewer, comments)
        st = self.state()
        if not created:
            return st                                         # idempotent: transition already applied
        used = st.refinements.get(gate.value, 0)
        nxt, consumed = engine.after_decision(gate, decision, used, SPEC_MAX_REFINEMENTS)
        upd: dict = {"status": nxt}
        if decision == Decision.APPROVED:
            if gate == Gate.PHASE_3_PRE_EXEC:
                upd["approved_automation"] = st.automation
            upd["message"] = f"{gate.value} approved ({rec.approval_id})."
        else:
            if consumed:
                st.refinements[gate.value] = used + 1
                st.pending_feedback[gate.value] = comments.strip()
                st.pending_feedback[gate.value + "_source"] = "human"
                upd["message"] = "Rejected: one AI refinement cycle will run with your comments."
            else:
                upd["message"] = (f"Rejected and no automatic refinement is left for {gate.value}. Correct the cause manually, then use 'Retry this phase' "
                                  "(optionally with written guidance).")
        c.store.set_workflow(st.model_copy(update=upd))
        c.store.audit("GATE_TRANSITION", actor=reviewer, gate=gate.value, details={"decision": decision.value, "next": nxt.value})
        return self.state()

    def retry_phase(self, gate: Gate, guidance: str, reviewer: str = "user") -> m.WorkflowState:
        """Explicit human retry from a BLOCKED_* status (resets that phase's automatic-retry budget). Never automatic."""
        c, st = self.ctx, self.state()
        self._ensure_idle()
        blocked = engine.BLOCKED.get(gate)
        if st.status != blocked:
            raise WorkflowError(f"{gate.value} is not blocked (workflow is {st.status.value}).")
        st.refinements.pop(gate.value, None)
        st.validation_retries.pop(gate.value, None)
        if guidance.strip():
            st.pending_feedback[gate.value] = guidance.strip()
            st.pending_feedback[gate.value + "_source"] = "human"
        c.store.audit("MANUAL_RETRY", actor=reviewer, gate=gate.value, details={"guidance": guidance[:300]})
        c.store.activity("DECISION", "reviewer", f"{reviewer} asked for another attempt", gate=gate.value, decision="RETRY", reviewer=reviewer)
        return c.store.set_workflow(st.model_copy(update={"status": RETRY_TARGET[gate], "message": "Retrying this phase at your request."}))

    def regenerate_automation(self, guidance: str, reviewer: str = "user") -> m.WorkflowState:
        """After an unsatisfactory execution: write a NEW automation version (the old one and its runs stay stored) that needs a fresh approval."""
        c, st = self.ctx, self.state()
        if st.status not in (S.BLOCKED_PHASE_3, S.WAITING_FOR_PHASE_3_APPROVAL):
            raise WorkflowError(f"Scripts can be regenerated from the execution outcome stage, not while the workflow is {st.status.value}.")
        self._ensure_idle()
        gate = Gate.PHASE_3_PRE_EXEC
        st.refinements.pop(gate.value, None)
        st.validation_retries.pop(gate.value, None)
        if guidance.strip():
            st.pending_feedback[gate.value] = guidance.strip()
            st.pending_feedback[gate.value + "_source"] = "human"
        c.store.audit("AUTOMATION_REGENERATION_REQUESTED", actor=reviewer, gate=gate.value, details={"guidance": guidance[:300], "previous_outcome": st.outcome.model_dump() if st.outcome else None})
        return c.store.set_workflow(st.model_copy(update={"status": S.AUTOMATION_GENERATION, "approved_automation": None, "outcome": None,
                                                          "message": "Regenerating the automation scripts as a new version; you must approve them again before anything runs."}))

    def resume_after_failure(self) -> m.WorkflowState:
        c, st = self.ctx, self.state()
        if st.status != S.FAILED or st.failed_from is None:
            raise WorkflowError("Nothing to resume.")
        self._ensure_idle()
        c.store.audit("RESUMED", details={"from": st.failed_from.value})
        c.store.activity("RESUMED", "system", "Resumed after a technical problem", status=st.failed_from.value)
        return c.store.set_workflow(st.model_copy(update={"status": st.failed_from, "failed_from": None, "last_error": "", "message": "Resuming."}))

    # ------------------------------------------------------------------ testing sessions
    def session_summary(self, st: m.WorkflowState | None = None) -> dict:
        st = st or self.state()
        out: dict = {"final_status": st.status.value}
        for name in ("baseline", "plan", "design", "approved_automation", "outcome", "report"):
            ref = getattr(st, name)
            if ref is not None:
                out[name] = f"{ref.artifact_id} v{ref.version}"
        if st.outcome:
            try:
                out["totals"] = self.ctx.store.load(st.outcome).totals.model_dump()
            except Exception:     # noqa: BLE001 - a summary must never block ending a session
                pass
        return out

    def start_new_session(self, reviewer: str = "user", name: str = "") -> m.WorkflowState:
        """End the current testing session and start an empty one. Everything already produced stays stored and auditable
        (artifacts are immutable); the requirement draft is emptied and the workflow returns to requirements intake."""
        self._ensure_idle()
        c = self.ctx
        summary = self.session_summary()
        with c.store.tx():
            old = c.store.current_session()
            new = c.store.end_session_and_start_new(reviewer, name, summary)
            c.requirements.clear_draft()
            c.store.audit("SESSION_STARTED", actor=reviewer, details={"ended": old.get("name"), "started": new["name"], "previous": summary})
        return self.state()

    def start_new_session_and_clear_data(self, reviewer: str = "user", keep_settings: bool = True, backup: bool = True) -> dict:
        """Permanently delete the database, generated scripts, run evidence, uploads, logs and exported reports, then start empty.
        Optionally writes a database backup first (data/backups, never cleared) and keeps the target/authorisation settings."""
        self._ensure_idle()
        c, s = self.ctx, self.ctx.settings
        backup_path = None
        if backup:
            backup_path = c.store.backup(s.data_dir / "backups" / f"stlc-before-clear-{datetime.now().strftime('%Y%m%d-%H%M%S')}.sqlite3")
        cfg = c.project.get() if keep_settings else None
        c.store.wipe()
        not_removed: list[str] = []
        release_log_file()
        for folder in (s.artifacts_dir, s.uploads_dir, s.logs_dir):
            if folder.exists():
                _rmtree(folder, not_removed)
        s.ensure_dirs()
        configure_logging(s)
        if cfg is not None:
            c.project.save(cfg)
        info = {"backup": str(backup_path) if backup_path else None, "kept_settings": keep_settings, "not_removed": not_removed[:20]}
        c.store.audit("DATA_CLEARED", actor=reviewer, details=info)
        return info

    # ------------------------------------------------------------------ running
    def _flow_step(self) -> None:
        if self._flow_cls is None:
            from ..agents.definitions import configure_crewai_environment
            configure_crewai_environment()            # telemetry/tracing off BEFORE crewai is imported
            from .stlc_flow import STLCFlow          # imports crewai
            self._flow_cls = STLCFlow
        flow = self._flow_cls()
        flow.phase_steps = self.steps
        flow.kickoff()

    def advance(self, max_steps: int = MAX_STEPS_PER_ADVANCE) -> m.WorkflowState:
        """Run automatic steps until a human gate, a blocked/terminal state, or a technical failure."""
        for _ in range(max_steps):
            st = self.state()
            if not engine.is_auto(st.status):
                return st
            if self.ctx.gateway is not None and hasattr(self.ctx.gateway, "ready") and not self.ctx.gateway.ready():
                return self.steps._fail(st, st.status, llm_status_message(self.ctx.settings))
            try:
                if self.mode == "direct":
                    self.steps.step(st.status)
                else:
                    self._flow_step()
            except AgentError as e:
                self.steps._fail(self.state(), st.status, str(e))
            except Exception as e:     # noqa: BLE001  (unexpected bug: log the traceback, show a short message, keep the state recoverable)
                log.error("workflow step crashed: %s", traceback.format_exc())
                self.steps._fail(self.state(), st.status, f"Unexpected error: {type(e).__name__}: {str(e)[:200]} (see data/logs)")
            if self.state().status == st.status and engine.is_auto(st.status):
                return self.steps._fail(self.state(), st.status, "The workflow did not progress (routing guard).")
        return self.steps._fail(self.state(), self.state().status, "Step limit reached (routing guard).")

    def _run_job(self, job: int, work: Callable[[], object] | None = None) -> None:
        """Run `work` (default: advance()) for a claimed job, sending a heartbeat so other processes see it is alive."""
        stop = threading.Event()

        def beat() -> None:
            while not stop.wait(HEARTBEAT_SECONDS):
                try:
                    self.ctx.store.heartbeat_job(job)
                except Exception:     # noqa: BLE001 - a missed heartbeat must never break the job
                    log.warning("job heartbeat failed", exc_info=True)
        threading.Thread(target=beat, name=f"stlc-job-{job}-heartbeat", daemon=True).start()
        err = ""
        try:
            (work or self.advance)()
        except (RegressionError, RunnerError) as e:       # expected refusals: the message is for the user
            err = str(e)
        except Exception as e:     # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
            log.error("background job failed: %s", traceback.format_exc())
        finally:
            stop.set()
            self.ctx.store.finish_job(job, "FAILED" if err else "DONE", err)

    # ------------------------------------------------------------------ regression runs and the suite as files
    def start_regression(self, outcome: m.ArtifactRef, selection: str, requested_by: str, background: bool = True) -> int:
        """Run an approved suite again. Pressing the button (or the command) is the authorisation; it is recorded with the person's name."""
        c = self.ctx
        c.runner.check_authorised(c.project.get())                     # refuse now, not from inside a background job
        if not c.regression.select(outcome, selection):
            raise RegressionError("No test matches this selection." + (" Every test passed last time." if selection == "not_passed" else ""))
        job = c.store.start_job("regression")
        if job is None:
            raise WorkflowError("A background job is running; wait until it finishes.")

        def work() -> None:
            c.regression.run(outcome, selection, c.project.get(), requested_by)
        if background:
            threading.Thread(target=self._run_job, args=(job, work), name=f"stlc-job-{job}", daemon=True).start()
        else:
            self._run_job(job, work)
        return job

    def suite_zip(self, ref: m.ArtifactRef | None = None) -> tuple[str, bytes]:
        """-> (file name, zip) of the approved scripts. After an approved run that is the version whose results were approved."""
        c, st = self.ctx, self.state()
        if ref is None:
            outcome = c.store.load(st.outcome) if st.outcome and c.store.is_approved(Gate.PHASE_3, st.outcome) else None
            rec = c.store.get_artifact(outcome.automation_id, outcome.final_automation_version) if outcome else None
            ref = rec.ref if rec else st.approved_automation
        if ref is None:
            raise WorkflowError("There are no approved scripts yet. Approve the automation package first.")
        return f"{ref.artifact_id}_v{ref.version}.zip", suite_zip(c.store, c.automation, ref, now_iso()[:10])

    def start_background(self, kind: str = "advance") -> int | None:
        """Long AI/execution work runs in a daemon thread; the UI polls the persisted status. Returns job id or None if busy."""
        job = self.ctx.store.start_job(kind)
        if job is None:
            return None
        threading.Thread(target=self._run_job, args=(job,), name=f"stlc-job-{job}", daemon=True).start()
        return job

    def run_foreground(self, kind: str = "advance") -> int | None:
        """Same as start_background but blocking (CLI). Returns None if another job (e.g. the dashboard's) is running."""
        job = self.ctx.store.start_job(kind)
        if job is None:
            return None
        self._run_job(job)
        return job

    # ------------------------------------------------------------------ exports
    def export_reports(self, reuse: bool = False):
        """Write the report files. reuse=True returns the files of an earlier export while they are still up to date."""
        st = self.state()
        if not st.report:
            raise WorkflowError("There is no closure report yet.")
        done = existing_export(self.ctx.store, self.ctx.settings, st.report) if reuse else None
        return done or export_all(self.ctx.store, self.ctx.settings, st.report)
