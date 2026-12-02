"""Closure report facts. EVERY number is computed here from persisted records; the QA Lead LLM only writes the narrative."""
from __future__ import annotations

import json
from dataclasses import dataclass

from ...database.store import Store, now_iso
from ...domain import models as m
from ...domain.enums import CriterionStatus as C, ExecutionHealth as H
from .. import traceability as tr


@dataclass
class Bundle:
    baseline: m.RequirementsBaseline
    plan: m.TestPlan
    design: m.TestDesignPackage
    automation: m.AutomationPackage
    outcome: m.ExecutionOutcome


class ClosureService:
    def __init__(self, store: Store):
        self.store = store

    def collect(self, state: m.WorkflowState) -> Bundle:
        for name in ("baseline", "plan", "design", "approved_automation", "outcome"):
            if getattr(state, name) is None:
                raise ValueError(f"Cannot build the closure report: workflow has no '{name}' artifact.")
        outcome: m.ExecutionOutcome = self.store.load(state.outcome)
        final_pkg = self.store.get_artifact(outcome.automation_id, outcome.final_automation_version)
        return Bundle(self.store.load(state.baseline), self.store.load(state.plan), self.store.load(state.design),
                      final_pkg.model() if final_pkg else self.store.load(state.approved_automation), outcome)

    # ------------------------------------------------------------------ deterministic numbers
    def metrics(self, b: Bundle) -> tuple[list[m.MetricValue], list[m.MetricValue]]:
        cov = tr.coverage_metrics(b.baseline, b.design, approved=True) + [tr.automation_coverage(b.design, b.automation)]
        exe = tr.execution_metrics(b.outcome.final_results, b.outcome.selected_test_ids)
        return cov, exe

    def exit_criteria(self, b: Bundle) -> list[m.ExitCriterionAssessment]:
        cov, exe = self.metrics(b)
        mv = {x.name: x for x in cov + exe}
        t = b.outcome.totals

        def full(name: str) -> C:
            x = mv[name]
            return C.UNKNOWN if not x.denominator else (C.MET if x.numerator == x.denominator else C.NOT_MET)
        out = [
            m.ExitCriterionAssessment(criterion="All in-scope testable acceptance criteria are covered by approved test cases", status=full("Acceptance-criteria coverage"),
                                      evidence=f"{mv['Acceptance-criteria coverage'].numerator}/{mv['Acceptance-criteria coverage'].denominator}"),
            m.ExitCriterionAssessment(criterion="Every approved automation candidate has a generated script", status=full("Automation coverage"),
                                      evidence=f"{mv['Automation coverage'].numerator}/{mv['Automation coverage'].denominator}"),
            m.ExitCriterionAssessment(criterion="Every selected runnable test case has a recorded execution result", status=full("Execution coverage"),
                                      evidence=f"{mv['Execution coverage'].numerator}/{mv['Execution coverage'].denominator}"),
            m.ExitCriterionAssessment(criterion="No test case failed (no open potential application defects)",
                                      status=C.UNKNOWN if t.executed == 0 else (C.MET if t.failed == 0 else C.NOT_MET), evidence=f"failed={t.failed}, executed={t.executed}"),
            m.ExitCriterionAssessment(criterion="No blocked or unstable test cases remain (script, environment, data or flakiness issues resolved)",
                                      status=C.UNKNOWN if t.executed == 0 else (C.MET if t.blocked == 0 and t.unstable == 0 else C.NOT_MET),
                                      evidence=f"blocked={t.blocked}, unstable={t.unstable}"),
        ]
        return out

    def facts_for_llm(self, b: Bundle, crit: list[m.ExitCriterionAssessment]) -> str:
        """Compact, secret-free facts for the QA Lead narrative. Numbers are authoritative and must be quoted, not recomputed."""
        cov, exe = self.metrics(b)
        facts = {
            "objective": b.plan.objective, "plan_exit_criteria": b.plan.exit_criteria, "scope_out": b.plan.scope_out,
            "counts": {"scenarios": len(b.design.scenarios), "test_cases": len(b.design.test_cases)},
            "metrics": [x.model_dump(mode="json") for x in cov + exe], "totals": b.outcome.totals.model_dump(),
            "deterministic_exit_criteria": [c.model_dump(mode="json") for c in crit],
            "unresolved_issues": [i.model_dump(mode="json", exclude_none=True) | {"evidence_paths": len(i.evidence_paths)} for i in b.outcome.unresolved_issues],
            "repair_history": [h.model_dump(mode="json") for h in b.outcome.repair_history],
            "environment_issues": b.outcome.environment_issues, "known_limitations": b.plan.known_limitations,
        }
        return json.dumps(facts, ensure_ascii=False)

    # ------------------------------------------------------------------ assembly
    def build(self, b: Bundle, state: m.WorkflowState, narrative: m.QANarrative | None) -> m.TestClosureReport:
        cov, exe = self.metrics(b)
        flaky = sorted({r.test_case_id for r in b.outcome.final_results if r.execution_health == H.FLAKY_TEST})
        # Only repairs of THIS execution outcome count (the repairs table spans every cycle and baseline ever run).
        this_outcome = {h.repair_request_id for h in b.outcome.repair_history}
        for row in self.store.list_repairs():
            if row["display_id"] not in this_outcome:
                continue
            req = m.RepairRequest.model_validate_json(row["request_json"])
            if req.failure_category == H.FLAKY_TEST and req.test_case_id not in flaky:
                flaky.append(req.test_case_id)
        uncovered = []
        for e in tr.build_coverage_matrix(b.baseline, b.design):
            if not e.test_case_ids:
                uncovered.append(f"{e.requirement_id}/{e.ac_id}: {e.uncovered_reason or 'no approved test case'}")
        evidence = sorted({p for r in b.outcome.final_results for p in r.evidence_paths})
        return m.TestClosureReport(
            baseline_id=b.baseline.artifact_id, baseline_version=b.baseline.version, plan_id=b.plan.artifact_id, plan_version=b.plan.version,
            design_id=b.design.artifact_id, design_version=b.design.version, automation_id=b.automation.artifact_id,
            automation_version=b.automation.version, outcome_id=b.outcome.artifact_id, outcome_version=b.outcome.version, run_ids=b.outcome.run_ids,
            objective=b.plan.objective, scope_in=b.plan.scope_in, scope_out=b.plan.scope_out,
            test_plan_summary=(b.plan.test_approach[:1200]), scenario_count=len(b.design.scenarios), test_case_count=len(b.design.test_cases),
            coverage_metrics=cov, execution_metrics=exe, execution_totals=b.outcome.totals,
            findings=[i for i in b.outcome.unresolved_issues if i.category == "POTENTIAL_APPLICATION_DEFECT"], repair_history=b.outcome.repair_history,
            flaky_tests=sorted(flaky), environment_issues=b.outcome.environment_issues, requirements_not_covered=uncovered,
            exit_criteria_assessment=self.exit_criteria(b), narrative=narrative, evidence_paths=evidence, generated_at=now_iso())
