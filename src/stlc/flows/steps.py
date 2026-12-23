"""One method per automatic workflow status. Each performs the work, persists artifacts, and moves status via engine.py rules."""
from __future__ import annotations

import re
import time
from urllib.parse import urlparse

from ..agents.protocol import AgentError
from ..domain import models as m
from ..domain.enums import ArtifactType as A, Gate, LinkType, WorkflowStatus as S
from ..services import traceability as tr
from ..services.automation.browser_session import open_session_for
from ..services.automation.discovery import run_discovery
from ..services.automation.grounding import api_context_text
from ..services.design import normalize_design
from ..services.execution.loop import ExecutionLoop
from ..services.validation import validators as V
from . import engine


GATE_ITEM = {Gate.PHASE_1: "The test plan", Gate.PHASE_2: "The test design", Gate.PHASE_3_PRE_EXEC: "The scripts",
             Gate.PHASE_3: "The execution outcome", Gate.PHASE_4: "The closure report"}
_BROWSER_VERB = {"navigate": "Opening", "snapshot": "Reading", "find": "Checking locators on", "navigation": "Looking at the menus of",
                 "open": "Opening a menu on", "start": "Starting the browser on"}


def _path_of(entry: dict) -> str:
    url = entry.get("url") or str(entry.get("args", {}).get("path", ""))
    path = urlparse(url).path if "://" in url else url
    return (path or "/")[:60]


def browser_activity_text(entry: dict) -> str:
    """One short line for the live studio, e.g. 'Checking locators on /projects'."""
    if entry.get("error"):
        return f"Browser: {str(entry['error'])[:80]}"
    return f"{_BROWSER_VERB.get(entry.get('cmd', ''), 'Inspecting')} {_path_of(entry)}"


class PhaseSteps:
    def __init__(self, ctx):
        self.ctx = ctx
        self._table = {
            S.REQUIREMENTS_READINESS: lambda st: self.readiness(st, 1), S.REQUIREMENTS_REASSESSMENT: lambda st: self.readiness(st, 2),
            S.TEST_PLAN_GENERATION: lambda st: self.plan(st, False), S.TEST_PLAN_REFINEMENT: lambda st: self.plan(st, True),
            S.TEST_PLAN_VALIDATION: self.validate_plan, S.TEST_DESIGN: lambda st: self.design(st, False),
            S.TEST_DESIGN_REFINEMENT: lambda st: self.design(st, True), S.TEST_DESIGN_VALIDATION: self.validate_design,
            S.AUTOMATION_GENERATION: self.automation, S.AUTOMATION_STATIC_VALIDATION: self.validate_automation,
            S.EXECUTION_AND_BOUNDED_SELF_HEALING: self.execute, S.EXECUTION_RESULT_VALIDATION: self.validate_outcome,
            S.CLOSURE_REPORT_GENERATION: lambda st: self.closure(st, False), S.CLOSURE_REFINEMENT: lambda st: self.closure(st, True),
            S.CLOSURE_REPORT_VALIDATION: self.validate_closure,
        }

    def step(self, status: S) -> m.WorkflowState:
        """Run exactly one transition from the persisted status."""
        st = self.ctx.store.get_workflow()
        if st.status != status:
            return st                                  # state moved since the Flow read it (double trigger): do nothing
        if status not in self._table:
            return st
        try:
            return self._table[status](st)
        except AgentError as e:
            return self._fail(st, status, str(e))

    # ------------------------------------------------------------------ helpers
    def _save(self, st: m.WorkflowState, status: S, message: str = "") -> m.WorkflowState:
        st = st.model_copy(update={"status": status, "message": message, "last_error": "", "failed_from": None})
        self.ctx.store.audit("STATUS_CHANGED", details={"status": status.value, "message": message[:200]})
        return self.ctx.store.set_workflow(st)

    def _fail(self, st: m.WorkflowState, from_status: S, message: str) -> m.WorkflowState:
        st = st.model_copy(update={"status": S.FAILED, "failed_from": from_status, "last_error": message, "message": message})
        self.ctx.store.audit("STEP_FAILED", details={"from": from_status.value, "error": message[:300]})
        return self.ctx.store.set_workflow(st)

    def _gw(self):
        if self.ctx.gateway is None:
            raise AgentError("No AI gateway is configured.")
        return self.ctx.gateway

    def _feedback(self, st: m.WorkflowState, gate: Gate, artifact_json: str = "") -> str:
        """Human rejection comments go through the QA Lead's change-request triage; validator feedback is used as-is."""
        text = st.pending_feedback.get(gate.value, "")
        if text and st.pending_feedback.get(gate.value + "_source") == "human":
            try:
                a = self._gw().triage_feedback(gate.value, artifact_json[:1500], text)
                return f"Reviewer comments: {text}\nQA Lead summary: {a.summary}\nRequired changes:\n- " + "\n- ".join(a.required_changes) + \
                       ("\nOut of scope (do not do): " + "; ".join(a.out_of_scope_requests) if a.out_of_scope_requests else "")
            except AgentError:
                return text
        return text

    def _clear_feedback(self, st: m.WorkflowState, gate: Gate) -> None:
        st.pending_feedback.pop(gate.value, None)
        st.pending_feedback.pop(gate.value + "_source", None)

    def _qa_review(self, phase: str, ref: m.ArtifactRef, model, validation: m.ValidationResult) -> None:
        """Optional qualitative review: only when warnings justify the extra LLM call. Never blocks or approves anything."""
        if not validation.warnings or self.ctx.gateway is None:
            return
        try:
            a = self._gw().review_phase_quality(phase, model.model_dump_json(), validation)
            self.ctx.store.save_artifact(A.QA_ASSESSMENT, a.model_copy(update={"reviewed": [ref]}), created_by="qa_lead")
        except Exception as e:      # noqa: BLE001 - advisory only
            self.ctx.store.audit("QA_REVIEW_SKIPPED", details={"phase": phase, "reason": str(e)[:200]})

    def _validation_outcome(self, st: m.WorkflowState, gate: Gate, v: m.ValidationResult, wait_message: str) -> m.WorkflowState:
        used = st.validation_retries.get(gate.value, 0)
        nxt, consumed = engine.after_validation(gate, v.has_blocker, used)
        st = st.model_copy(update={"last_validation": v})
        result = "sent_back" if consumed else ("blocked" if v.has_blocker else "passed")
        what = GATE_ITEM.get(gate, "The draft")
        text = {"passed": f"{what} passed every check" + (f" ({len(v.warnings)} warning(s))" if v.warnings else ""),
                "sent_back": f"{what} sent back for one automatic fix: {len(v.blockers)} blocker(s)",
                "blocked": f"{what} still has {len(v.blockers)} blocker(s): needs you"}[result]
        self.ctx.store.activity("VALIDATION", "validation", text, gate=gate.value, result=result, blockers=len(v.blockers),
                                warnings=len(v.warnings), first=(v.blockers[0].message[:160] if v.blockers else ""))
        if consumed:
            st.validation_retries[gate.value] = used + 1
            st.pending_feedback[gate.value] = "Automated validation found blockers:\n- " + "\n- ".join(f.message for f in v.blockers)
            st.pending_feedback[gate.value + "_source"] = "validation"
            return self._save(st, nxt, "Automated validation found blockers; one automatic correction attempt is running.")
        if v.has_blocker:
            return self._save(st, nxt, "Automated validation still has blockers after the allowed correction. Fix the inputs/settings and use 'Retry this phase'. "
                                       + "; ".join(f.message for f in v.blockers)[:500])
        return self._save(st, nxt, wait_message)

    # ------------------------------------------------------------------ Phase 1
    def readiness(self, st: m.WorkflowState, review_number: int) -> m.WorkflowState:
        c = self.ctx
        baseline: m.RequirementsBaseline = c.store.load(st.baseline)
        response = ""
        if review_number == 2:
            answered = [x for x in c.store.list_clarifications(baseline.artifact_id) if x["status"] == "ANSWERED"]
            response = answered[-1]["response_text"] if answered else ""
        report = self._gw().assess_readiness(baseline, c.project.get(), review_number, response)
        report = report.model_copy(update={"baseline_id": baseline.artifact_id, "baseline_version": baseline.version, "review_number": review_number})
        v = V.validate_readiness(report, baseline)
        if v.has_blocker:
            return self._fail(st, S.REQUIREMENTS_READINESS if review_number == 1 else S.REQUIREMENTS_REASSESSMENT,
                              "The readiness report failed deterministic validation: " + "; ".join(f.message for f in v.blockers)[:400])
        ref = c.store.save_artifact(A.READINESS_REPORT, report, created_by="qa_lead")
        st = st.model_copy(update={"readiness": ref, "readiness_reviews": st.readiness_reviews + 1})
        nxt = engine.after_readiness(review_number, report.status, st.clarification_cycles)
        if nxt == S.WAITING_FOR_CLARIFICATION:
            c.store.add_clarification(st.baseline, review_number, report.clarification_request)
            return self._save(st, nxt, "Blocking questions need your answer (one clarification cycle is allowed per baseline).")
        if nxt == S.BLOCKED_REQUIREMENTS:
            return self._save(st, nxt, "Requirements are still blocked after the single reassessment: " + "; ".join(f.message for f in report.blockers)[:400]
                              + " Edit the requirements and confirm a NEW baseline.")
        return self._save(st, nxt, "Requirements are ready; generating the test plan.")

    def plan(self, st: m.WorkflowState, refine: bool) -> m.WorkflowState:
        c = self.ctx
        baseline = c.store.load(st.baseline)
        readiness = c.store.load(st.readiness)
        prev = c.store.load(st.plan) if refine and st.plan else None
        feedback = self._feedback(st, Gate.PHASE_1, prev.model_dump_json() if prev else "")
        plan = self._gw().create_test_plan(baseline, readiness, c.project.get(), feedback, prev)
        plan = plan.model_copy(update={"baseline_id": st.baseline.artifact_id, "baseline_version": st.baseline.version})   # IDs are owned by the app, not the LLM
        ref = c.store.save_artifact(A.TEST_PLAN, plan, display_id=st.plan.artifact_id if refine and st.plan else None, created_by="qa_lead")
        c.store.add_links([m.TraceabilityLink(source_artifact_id=ref.artifact_id, source_artifact_type="TEST_PLAN", target_artifact_id=st.baseline.artifact_id,
                                              target_artifact_type="REQUIREMENTS_BASELINE", link_type=LinkType.DERIVED_FROM, source_version=ref.version,
                                              target_version=st.baseline.version)])
        st = st.model_copy(update={"plan": ref})
        self._clear_feedback(st, Gate.PHASE_1)
        return self._save(st, S.TEST_PLAN_VALIDATION, "Validating the test plan.")

    def validate_plan(self, st: m.WorkflowState) -> m.WorkflowState:
        c = self.ctx
        plan: m.TestPlan = c.store.load(st.plan)
        v = V.validate_plan(plan, c.store.load(st.baseline), c.store.load(st.readiness))
        self._qa_review("PHASE_1", st.plan, plan, v)
        return self._validation_outcome(st, Gate.PHASE_1, v, "The test plan is waiting for your approval (Test Plan page).")

    # ------------------------------------------------------------------ Phase 2
    def design(self, st: m.WorkflowState, refine: bool) -> m.WorkflowState:
        c = self.ctx
        baseline, plan = c.store.load(st.baseline), c.store.load(st.plan)
        prev = c.store.load(st.design) if refine and st.design else None
        feedback = self._feedback(st, Gate.PHASE_2, prev.model_dump_json() if prev else "")
        raw = self._gw().design_tests(baseline, plan, c.project.get(), feedback, prev)
        pkg = normalize_design(raw, prev, c.store, baseline, st.plan)
        ref = c.store.save_artifact(A.TEST_DESIGN, pkg, display_id=st.design.artifact_id if refine and st.design else None, created_by="test_design")
        saved: m.TestDesignPackage = c.store.load(ref)
        c.store.add_links(tr.design_links(saved) + [m.TraceabilityLink(
            source_artifact_id=ref.artifact_id, source_artifact_type="TEST_DESIGN", target_artifact_id=st.plan.artifact_id, target_artifact_type="TEST_PLAN",
            link_type=LinkType.DERIVED_FROM, source_version=ref.version, target_version=st.plan.version)])
        st = st.model_copy(update={"design": ref})
        self._clear_feedback(st, Gate.PHASE_2)
        return self._save(st, S.TEST_DESIGN_VALIDATION, "Validating the test design.")

    def validate_design(self, st: m.WorkflowState) -> m.WorkflowState:
        c = self.ctx
        design: m.TestDesignPackage = c.store.load(st.design)
        v = V.validate_design(design, c.store.load(st.baseline), c.settings.secret_values())
        self._qa_review("PHASE_2", st.design, design, v)
        return self._validation_outcome(st, Gate.PHASE_2, v, "The test design is waiting for your approval (Test Design page).")

    # ------------------------------------------------------------------ Phase 3
    def _grounding(self, design: m.TestDesignPackage, cands: list[str], cfg: m.ProjectConfig) -> str:
        """Real facts for the Automation Engineer: API spec excerpt + (opt-in) live ARIA snapshots of the target."""
        c, parts = self.ctx, []
        words = {w for t in design.test_cases if t.id in set(cands) for w in re.findall(r"[a-z]{4,}", (t.title + " " + " ".join(s.action for s in t.steps)).lower())}
        api = api_context_text(c.store, cfg, design.baseline_id, design.baseline_version, keywords=words)
        if api:
            parts.append("API CONTEXT (use these exact methods, paths and body fields; * = required):\n" + api)
        if cfg.web_base_url:
            c.store.activity("DISCOVERY", "automation_engineer", "Taking snapshots of the live app")
        ui, err = run_discovery(cfg, c.settings)
        if ui:
            parts.append("LIVE UI SNAPSHOTS (read-only, captured from the target just now; copy labels/placeholders/roles from here):\n" + ui)
        if err:
            c.store.audit("DISCOVERY_PROBLEM", details={"error": err[:300]})
        return "\n\n".join(parts)

    def automation(self, st: m.WorkflowState) -> m.WorkflowState:
        c = self.ctx
        design: m.TestDesignPackage = c.store.load(st.design)
        cands = [t.id for t in design.test_cases if tr.is_automation_candidate(t)]
        if not cands:
            return self._save(st, S.BLOCKED_AUTOMATION, "The approved design has no automation candidates, so there is nothing to automate. Adjust the design (new baseline/plan) or close the cycle.")
        cfg = c.project.get()
        feedback = self._feedback(st, Gate.PHASE_3_PRE_EXEC)
        grounding = self._grounding(design, cands, cfg)
        folder = c.settings.artifacts_dir / "automation" / "inspections" / time.strftime("%Y%m%dT%H%M%S")
        browser, why = open_session_for(cfg, c.settings, design, cands, folder)
        if browser is not None:
            browser.listener = lambda e: c.store.activity("BROWSER", "automation_engineer", browser_activity_text(e), cmd=e["cmd"],
                                                          path=_path_of(e), error=bool(e["error"]))
        if why:
            c.store.audit("BROWSER_SESSION_UNAVAILABLE", details={"reason": why[:300]})
        try:
            gw = self._gw()
            draft = gw.create_automation(design, cands, cfg, feedback, grounding, browser=browser) if browser else \
                gw.create_automation(design, cands, cfg, feedback, grounding)
        finally:
            if browser is not None:
                browser.close()
        if browser is not None:                     # facts from the session's own log, not from the model's account of it
            visited = sorted({e["url"] for e in browser.log if e["url"] and not e["error"]})
            draft.generation_notes = list(draft.generation_notes) + [
                f"Browser inspection: {browser.calls} call(s), {len(visited)} page(s): {', '.join(visited)[:600]}. Log: {folder / 'inspection_log.json'}"]
            if browser.pages_inspected() == 0:
                draft.generation_notes.append("WARNING: the agent did not inspect the live UI; locators were not verified against it.")
            c.store.audit("BROWSER_INSPECTION", details={"calls": browser.calls, "pages": visited[:30], "folder": str(folder)})
        elif why:
            draft.generation_notes = list(draft.generation_notes) + [f"WARNING: no live browser inspection - {why[:300]}"]
        lineage = st.automation.artifact_id if st.automation else None
        ref, _ = c.automation.create_package(draft, st.design, design, cfg, lineage=lineage)
        st = st.model_copy(update={"automation": ref})
        self._clear_feedback(st, Gate.PHASE_3_PRE_EXEC)
        return self._save(st, S.AUTOMATION_STATIC_VALIDATION, "Running static validation on the generated scripts.")

    def validate_automation(self, st: m.WorkflowState) -> m.WorkflowState:
        pkg: m.AutomationPackage = self.ctx.store.load(st.automation)
        return self._validation_outcome(st, Gate.PHASE_3_PRE_EXEC, pkg.static_validation,
                                        "Review the generated scripts and authorise running them (Automation & Execution page). Nothing has been executed yet.")

    def execute(self, st: m.WorkflowState) -> m.WorkflowState:
        c = self.ctx
        cfg = c.project.get()
        problems = c.project.problems(cfg)
        if problems:
            return self._fail(st, S.EXECUTION_AND_BOUNDED_SELF_HEALING, "Execution settings need attention: " + " ".join(problems))
        loop = ExecutionLoop(c.store, c.settings, c.automation, c.runner, c.gateway)
        try:
            oref, _ = loop.execute(st.approved_automation, c.store.load(st.design), cfg)
        except Exception as e:      # RunnerError / OSError: a technical failure, never silently swallowed
            return self._fail(st, S.EXECUTION_AND_BOUNDED_SELF_HEALING, f"Execution could not run: {e}")
        return self._save(st.model_copy(update={"outcome": oref}), S.EXECUTION_RESULT_VALIDATION, "Validating execution results.")

    def validate_outcome(self, st: m.WorkflowState) -> m.WorkflowState:
        c = self.ctx
        outcome: m.ExecutionOutcome = c.store.load(st.outcome)
        known = {a.display_id for a in c.store.list_artifacts(A.EXECUTION_RUN)}
        v = V.validate_outcome(outcome, c.store.load(st.design), known)
        return self._validation_outcome(st, Gate.PHASE_3, v, "The execution outcome is waiting for your approval (Automation & Execution page).")

    # ------------------------------------------------------------------ Phase 4
    def closure(self, st: m.WorkflowState, refine: bool) -> m.WorkflowState:
        c = self.ctx
        bundle = c.closure.collect(st)
        crit = c.closure.exit_criteria(bundle)
        feedback = self._feedback(st, Gate.PHASE_4)
        narrative = self._gw().create_closure_narrative(c.closure.facts_for_llm(bundle, crit), crit, feedback)
        report = c.closure.build(bundle, st, narrative)
        ref = c.store.save_artifact(A.CLOSURE_REPORT, report, display_id=st.report.artifact_id if refine and st.report else None, created_by="qa_lead")
        st = st.model_copy(update={"report": ref})
        self._clear_feedback(st, Gate.PHASE_4)
        return self._save(st, S.CLOSURE_REPORT_VALIDATION, "Validating the closure report.")

    def validate_closure(self, st: m.WorkflowState) -> m.WorkflowState:
        c = self.ctx
        report: m.TestClosureReport = c.store.load(st.report)
        bundle = c.closure.collect(st)
        cov, exe = c.closure.metrics(bundle)
        v = V.validate_closure(report, cov + exe, c.closure.exit_criteria(bundle), c.settings.secret_values())
        return self._validation_outcome(st, Gate.PHASE_4, v, "The closure report is waiting for your final approval (Reports & Traceability page).")
