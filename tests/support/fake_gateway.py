"""Deterministic AgentGateway for tests: no LLM, no network. Behaviour is scripted through constructor arguments."""
from __future__ import annotations

from stlc.domain import models as m
from stlc.domain.enums import (
    AutomationCandidate, Framework, Priority, ReadinessCategory,
    ReadinessStatus, Recommendation, RepairStatus, Severity,
    TestCategory, TestType, CriterionStatus,
)


class FakeGateway:
    def __init__(self, readiness=("READY",), behaviors=None, automation_service=None, fail_on=None, unknowns=None, marker_style="id"):
        self.readiness = list(readiness)          # sequence of READY/BLOCKED answers, one per assess_readiness call
        self.partial_repairs = False              # True: answer repairs with ONLY the fixed function(s), like real models often do
        self.repair_requests = []
        self.behaviors = behaviors or {}          # candidate index -> pass|assert_fail|script_error|flaky|env_error|unfixable|weaken|skipped
        self.automation = automation_service
        self.fail_on = fail_on or {}              # method name -> exception to raise
        self.unknowns = unknowns or []
        self.marker_style = marker_style          # id | title | garbage  (how the 'LLM' fills @pytest.mark.testcase)
        self.calls: list[str] = []
        self.snapshots: list[str] = []
        self.grounding_seen = ""
        self.feedback_seen: dict[str, str] = {}
        self.browser_script: list[tuple[str, dict]] = []
        self.browser_seen: list[dict] = []
        self.browser_given = False
        self._ready = True
        self.extraction: m.RequirementsExtraction | None = None      # the answer to extract_requirements

    def ready(self) -> bool:
        return self._ready

    def _enter(self, name: str):
        self.calls.append(name)
        if name in self.fail_on:
            raise self.fail_on[name]

    # ---- QA Lead
    def extract_requirements(self, text):
        self._enter("extract_requirements")
        return self.extraction or m.RequirementsExtraction()

    def assess_readiness(self, baseline, cfg, review_number, clarification_response=""):
        self._enter("assess_readiness")
        verdict = self.readiness.pop(0) if self.readiness else "READY"
        if verdict == "BLOCKED":
            r = baseline.requirements[0]
            return m.RequirementsReadinessReport(status=ReadinessStatus.BLOCKED, summary="blocked", review_number=review_number,
                                                 blockers=[m.Finding(severity=Severity.BLOCKER, category=ReadinessCategory.CLARITY, requirement_id=r.id,
                                                                     message="Expected behaviour is unclear.", why_blocks_testing="No measurable expected result.")],
                                                 clarification_request="Please define the expected behaviour precisely.")
        return m.RequirementsReadinessReport(status=ReadinessStatus.READY, summary="ready", review_number=review_number,
                                             non_blocking_findings=[m.Finding(severity=Severity.NON_BLOCKING, category=ReadinessCategory.COMPLETENESS,
                                                                              requirement_id=baseline.requirements[0].id, message="Add an owner field.")])

    def create_test_plan(self, baseline, readiness, cfg, feedback="", previous=None):
        self._enter("create_test_plan")
        self.feedback_seen["plan"] = feedback
        return m.TestPlan(objective="Verify the confirmed requirements through web and API tests.", scope_in=["Functional web/API testing"], scope_out=["Performance testing"],
                          test_types=[TestType.WEB_UI, TestType.API], test_approach="Risk-based functional testing.", coverage_approach="Each AC gets >=1 case.",
                          environment_summary="Staging", assumptions=["Test data exists"], risks=[m.Risk(description="Env instability", mitigation="Rerun")],
                          entry_criteria=["Baseline confirmed"], exit_criteria=["All approved tests executed"], deliverables=["Closure report"],
                          regression_approach="Smoke subset", open_observations=["Add an owner field."], requirement_ids=[r.id for r in baseline.requirements],
                          revision_note="revised: " + feedback if feedback else "")

    def triage_feedback(self, gate, artifact_summary, comments):
        self._enter("triage_feedback")
        return m.ChangeRequestAssessment(summary="triaged", required_changes=[comments])

    def review_phase_quality(self, phase, artifact_json, validation):
        self._enter("review_phase_quality")
        return m.QAPhaseAssessment(phase=phase, overall_assessment="ok")

    def create_closure_narrative(self, facts_json, criteria, feedback=""):
        self._enter("create_closure_narrative")
        self.feedback_seen["closure"] = feedback
        rec = Recommendation.GO if all(c.status == CriterionStatus.MET for c in criteria) else Recommendation.NO_GO
        return m.QANarrative(executive_summary="Summary quoting the supplied numbers.", recommendation=rec, recommendation_rationale="Based on exit criteria.",
                             unresolved_risks=["Residual risk"], known_limitations=["PoC limits"])

    # ---- Test Design
    def design_tests(self, baseline, plan, cfg, feedback="", previous=None):
        self._enter("design_tests")
        self.feedback_seen["design"] = feedback
        cases, scenarios, n = [], [], 0
        for r in baseline.requirements:
            sid = f"TS-{len(scenarios) + 1}"
            ids = []
            for ac in r.acceptance_criteria:
                n += 1
                api = "api" in ac.text.lower()
                cases.append(m.TestCase(id=f"TC-{n}", title=f"Verify: {ac.text[:60]}", objective=ac.text, requirement_ids=[r.id], ac_ids=[ac.id], scenario_id=sid,
                                        test_type=TestType.API if api else TestType.WEB_UI, categories=[TestCategory.POSITIVE if n % 2 else TestCategory.NEGATIVE],
                                        priority=Priority.HIGH, steps=[m.TestStep(number=1, action="Perform the action", expected_result="Observe result")],
                                        expected_result=f"Outcome matches: {ac.text}", automation_candidate=AutomationCandidate.YES, automation_rationale="stable UI",
                                        regression_candidate=(n == 1), regression_rationale="core flow" if n == 1 else ""))
                ids.append(f"TC-{n}")
            scenarios.append(m.TestScenario(id=sid, title=f"Scenario for {r.title}", requirement_ids=[r.id], related_case_ids=ids))
        if feedback and previous:
            cases[0] = cases[0].model_copy(update={"id": previous.test_cases[0].id, "title": cases[0].title + " (revised)"})
        return m.TestDesignPackage(scenarios=scenarios, test_cases=cases, generation_notes=feedback)

    # ---- Automation
    def create_automation(self, design, candidate_ids, cfg, feedback="", grounding="", browser=None):
        self._enter("create_automation")
        self.grounding_seen = grounding
        self.browser_given = browser is not None
        for cmd, args in (self.browser_script if browser is not None else []):      # scripted "agent" inspection through the real session
            self.browser_seen.append(browser.call(cmd, **args))
        self.feedback_seen["automation"] = feedback
        funcs, lines = [], ["import pytest", "from playwright.sync_api import Page, expect", ""]
        for i, tc in enumerate([t for t in design.test_cases if t.id in candidate_ids]):
            kind = self.behaviors.get(i, "pass")
            marker = {"script_error": "BROKEN", "weaken": "BROKEN", "flaky": "FLAKY_TIMING", "assert_after_repair": "BROKEN"}.get(kind, "")
            fn = f"test_{tc.id.lower().replace('-', '_')}"
            mk = {"id": tc.id, "title": tc.title, "garbage": "some unrelated text"}[self.marker_style]
            lines += [f'@pytest.mark.testcase("{mk}")', f"def {fn}(page: Page):", f"    # FAKE: {kind} {marker}".rstrip(),
                      '    expect(page.get_by_text("ok")).to_be_visible()', ""]
            funcs.append(m.FunctionMap(test_function=fn, test_case_ids=[tc.id]))
        return m.AutomationDraft(files=[m.DraftFile(path="tests/test_web.py", content="\n".join(lines), framework=Framework.PLAYWRIGHT, functions=funcs)],
                                 env_var_names=["STLC_TEST_USERNAME"], generation_notes=["generated by fake"])

    def repair(self, request):
        self._enter("repair")
        self.repair_requests.append(request)
        self.snapshots.append(request.page_snapshot)
        code = (self.automation.package_dir(request.automation_id, request.automation_version) / request.script_path).read_text()
        func_chunk = request.code_excerpt
        if "UNFIXABLE" in func_chunk or "unfixable" in func_chunk:
            return m.AutomationRepairDraft(status=RepairStatus.UNRESOLVED, root_cause="cannot determine locator", evidence=["NameError"])
        if "assert 200 == 201" in request.stack_trace:
            return m.AutomationRepairDraft(status=RepairStatus.NOT_ELIGIBLE, root_cause="application assertion failure")
        if "weaken" in func_chunk:
            weak = func_chunk.replace('    expect(page.get_by_text("ok")).to_be_visible()', "    pass")
            new = code.replace(func_chunk, weak)
            return m.AutomationRepairDraft(status=RepairStatus.REPAIRED, root_cause="removed the check", changed_files=[m.DraftFile(path=request.script_path, content=new)], change_summary="weakened")
        for token, repl in (("BROKEN", "fixed"), ("FLAKY_TIMING", "stable")):
            if token in func_chunk:
                new = code.replace(func_chunk, func_chunk.replace(token, repl))     # only the failing function
                if self.partial_repairs:
                    new = func_chunk.replace(token, repl)
                return m.AutomationRepairDraft(status=RepairStatus.REPAIRED, root_cause=f"{token} replaced", evidence=[request.summary],
                                               changed_files=[m.DraftFile(path=request.script_path, content=new)], change_summary=f"{token} -> {repl}")
        return m.AutomationRepairDraft(status=RepairStatus.NOT_ELIGIBLE, root_cause="nothing to repair")

    def classify_unknowns(self, items):
        self._enter("classify_unknowns")
        return m.ClassificationProposals(proposals=self.unknowns)
