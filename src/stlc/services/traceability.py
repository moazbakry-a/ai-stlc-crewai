"""Traceability links, coverage formulas (numerator/denominator shown) and baseline impact analysis."""
from __future__ import annotations

from ..domain import models as m
from ..domain.enums import AutomationCandidate, LinkType, TestOutcome, TestType
from ..database.store import content_hash


def metric(name: str, num: int | None, den: int | None, formula: str) -> m.MetricValue:
    if den is None or den == 0 or num is None:
        return m.MetricValue(name=name, numerator=num, denominator=den, value="N/A", formula=formula)
    return m.MetricValue(name=name, numerator=num, denominator=den, value=f"{num / den * 100:.1f}%", formula=formula)


def is_executable_case(tc: m.TestCase) -> bool:
    return not tc.exploratory_recommendation and tc.test_type != TestType.EXPLORATORY_CHARTER


def is_automation_candidate(tc: m.TestCase) -> bool:
    return is_executable_case(tc) and tc.automation_candidate in (AutomationCandidate.YES, AutomationCandidate.PARTIAL)


# ---------------------------------------------------------------------------------------------- links
def baseline_links(b: m.RequirementsBaseline) -> list[m.TraceabilityLink]:
    return [m.TraceabilityLink(source_artifact_id=r.id, source_artifact_type="REQUIREMENT", target_artifact_id=ac.id,
                               target_artifact_type="ACCEPTANCE_CRITERION", link_type=LinkType.HAS_AC,
                               source_version=b.version, target_version=b.version)
            for r in b.requirements for ac in r.acceptance_criteria]


def design_links(d: m.TestDesignPackage) -> list[m.TraceabilityLink]:
    out: list[m.TraceabilityLink] = []
    for tc in d.test_cases:
        for ac in tc.ac_ids:
            out.append(m.TraceabilityLink(source_artifact_id=ac, source_artifact_type="ACCEPTANCE_CRITERION",
                                          target_artifact_id=tc.id, target_artifact_type="TEST_CASE",
                                          link_type=LinkType.COVERED_BY_CASE, source_version=d.baseline_version,
                                          target_version=d.version))
        if tc.scenario_id:
            out.append(m.TraceabilityLink(source_artifact_id=tc.scenario_id, source_artifact_type="TEST_SCENARIO",
                                          target_artifact_id=tc.id, target_artifact_type="TEST_CASE",
                                          link_type=LinkType.SCENARIO_HAS_CASE, source_version=d.version, target_version=d.version))
    for sc in d.scenarios:
        for rid in sc.requirement_ids:
            out.append(m.TraceabilityLink(source_artifact_id=rid, source_artifact_type="REQUIREMENT",
                                          target_artifact_id=sc.id, target_artifact_type="TEST_SCENARIO",
                                          link_type=LinkType.COVERED_BY_SCENARIO, source_version=d.baseline_version,
                                          target_version=d.version))
    return out


def automation_links(p: m.AutomationPackage) -> list[m.TraceabilityLink]:
    out = []
    for rec in p.records:
        for fn in rec.functions:
            for tc in fn.test_case_ids:
                out.append(m.TraceabilityLink(source_artifact_id=tc, source_artifact_type="TEST_CASE",
                                              target_artifact_id=f"{rec.script_id}::{fn.test_function}",
                                              target_artifact_type="AUTOMATION_FUNCTION", link_type=LinkType.AUTOMATED_BY,
                                              source_version=p.design_version, target_version=p.version))
    return out


def run_links(run: m.ExecutionRunReport) -> list[m.TraceabilityLink]:
    return [m.TraceabilityLink(source_artifact_id=r.test_case_id, source_artifact_type="TEST_CASE",
                               target_artifact_id=run.run_id, target_artifact_type="EXECUTION_RUN",
                               link_type=LinkType.EXECUTED_IN, source_version=None, target_version=1)
            for r in run.results]


# ---------------------------------------------------------------------------------------------- coverage
def testable_acs(b: m.RequirementsBaseline) -> list[tuple[m.Requirement, m.AcceptanceCriterion]]:
    return [(r, ac) for r in b.requirements if r.in_scope for ac in r.acceptance_criteria if ac.testable]


def build_coverage_matrix(b: m.RequirementsBaseline, d: m.TestDesignPackage) -> list[m.CoverageEntry]:
    existing = {e.ac_id: e for e in d.coverage_matrix}
    out = []
    for r, ac in testable_acs(b):
        ids = sorted(tc.id for tc in d.test_cases if is_executable_case(tc) and ac.id in tc.ac_ids)
        reason = existing[ac.id].uncovered_reason if ac.id in existing and not ids else ""
        out.append(m.CoverageEntry(ac_id=ac.id, requirement_id=r.id, test_case_ids=ids, uncovered_reason=reason))
    return out


def coverage_metrics(b: m.RequirementsBaseline, d: m.TestDesignPackage, *, approved: bool = True) -> list[m.MetricValue]:
    """Only approved designs count as coverage (callers pass approved=False for unapproved drafts => N/A)."""
    reqs = [r for r in b.requirements if r.in_scope and any(a.testable for a in r.acceptance_criteria)]
    exe = [tc for tc in d.test_cases if is_executable_case(tc)]
    covered_acs = {a for tc in exe for a in tc.ac_ids}
    covered_reqs = {r for tc in exe for r in tc.requirement_ids} | {r.id for r in reqs if any(a.id in covered_acs for a in r.acceptance_criteria)}
    t_acs = testable_acs(b)
    if not approved:
        return [metric("Requirement coverage", None, len(reqs), "approved design required"),
                metric("Acceptance-criteria coverage", None, len(t_acs), "approved design required")]
    return [
        metric("Requirement coverage", len([r for r in reqs if r.id in covered_reqs]), len(reqs),
               "in-scope testable requirements with >=1 linked approved test case / total in-scope testable requirements"),
        metric("Acceptance-criteria coverage", len([1 for _, a in t_acs if a.id in covered_acs]), len(t_acs),
               "testable ACs with >=1 linked approved test case / total testable ACs"),
    ]


def automation_coverage(d: m.TestDesignPackage, p: m.AutomationPackage | None) -> m.MetricValue:
    cands = {tc.id for tc in d.test_cases if is_automation_candidate(tc)}
    linked = {tc for rec in (p.records if p else []) for fn in rec.functions for tc in fn.test_case_ids} & cands
    return metric("Automation coverage", len(linked), len(cands),
                  "approved automation-candidate test cases with a linked script / total approved automation candidates")


def execution_metrics(results: list[m.TestExecutionResult], runnable_ids: list[str]) -> list[m.MetricValue]:
    by_tc = {r.test_case_id: r for r in results}
    recorded = [t for t in runnable_ids if t in by_tc and by_tc[t].status != TestOutcome.NOT_RUN]
    passed = sum(1 for r in results if r.status == TestOutcome.PASSED)
    failed = sum(1 for r in results if r.status == TestOutcome.FAILED)
    return [
        metric("Execution coverage", len(recorded), len(runnable_ids),
               "approved runnable test cases with a recorded execution result / total approved runnable test cases in the run"),
        metric("Pass rate", passed, passed + failed,
               "passed / (passed + failed); blocked, skipped, unstable and not-run are reported separately"),
    ]


def totals_from(results: list[m.TestExecutionResult], selected: list[str]) -> m.RunTotals:
    t = m.RunTotals()
    seen = {r.test_case_id: r for r in results}
    for tc in selected:
        r = seen.get(tc)
        s = r.status if r else TestOutcome.NOT_RUN
        key = {TestOutcome.PASSED: "passed", TestOutcome.FAILED: "failed", TestOutcome.BLOCKED: "blocked",
               TestOutcome.SKIPPED: "skipped", TestOutcome.UNSTABLE: "unstable", TestOutcome.NOT_RUN: "not_run"}[s]
        setattr(t, key, getattr(t, key) + 1)
    return t


# ---------------------------------------------------------------------------------------------- impact view
def baseline_impact(old: m.RequirementsBaseline, new: m.RequirementsBaseline, links: list[dict]) -> dict:
    def sig(r: m.Requirement) -> str:
        return content_hash(r.model_dump(mode="json"))
    o, n = {r.id: sig(r) for r in old.requirements}, {r.id: sig(r) for r in new.requirements}
    added, removed = sorted(set(n) - set(o)), sorted(set(o) - set(n))
    changed = sorted(i for i in set(o) & set(n) if o[i] != n[i])
    touched = set(added) | set(removed) | set(changed)
    acs = {ac.id for r in old.requirements if r.id in touched for ac in r.acceptance_criteria}
    cases = sorted({l["tgt_id"] for l in links if l["link_type"] == LinkType.COVERED_BY_CASE.value and l["src_id"] in acs})
    scripts = sorted({l["tgt_id"] for l in links if l["link_type"] == LinkType.AUTOMATED_BY.value and l["src_id"] in cases})
    return {"added_requirements": added, "removed_requirements": removed, "changed_requirements": changed,
            "affected_test_cases": cases, "affected_automation": scripts}
