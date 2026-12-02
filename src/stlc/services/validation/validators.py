"""Deterministic phase validators (PASS / WARNING / BLOCKER). LLM judgement never replaces these machine checks."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from ...domain import models as m
from ...domain.enums import (AutomationCandidate, CriterionStatus, ReadinessStatus, Recommendation, Severity, TestOutcome, TestType,
                             ValidationLevel as L)
from .. import traceability as tr
from ..redaction import contains_secret, find_hardcoded_credentials

_OVERCLAIM = re.compile(r"(?i)\b(100\s?%\s*(test\s*)?coverage|all (requirements|acceptance criteria) (are |is |will be )?(fully )?covered|fully covered)\b")
_OUT_OF_SCOPE = re.compile(r"(?i)\b(performance|load|stress|penetration|pen[- ]?test|vulnerability|security)\s*(test|testing|scan|scanning)\b")
_PLACEHOLDER = re.compile(r"^\$\{[A-Z0-9_]+\}$")


def _dups(ids: list[str]) -> list[str]:
    return sorted({i for i in ids if ids.count(i) > 1})


def _all_text(obj) -> str:
    return obj.model_dump_json() if hasattr(obj, "model_dump_json") else str(obj)


def ids_in(b: m.RequirementsBaseline) -> tuple[set[str], set[str]]:
    return {r.id for r in b.requirements}, {a.id for r in b.requirements for a in r.acceptance_criteria}


# ------------------------------------------------------------------------------------------ requirements
def validate_baseline(b: m.RequirementsBaseline) -> m.ValidationResult:
    v = m.ValidationResult()
    if not b.requirements:
        v.add(L.BLOCKER, "REQ_EMPTY", "The baseline contains no requirements.")
    rids = [r.id for r in b.requirements]
    aids = [a.id for r in b.requirements for a in r.acceptance_criteria]
    for d in _dups(rids):
        v.add(L.BLOCKER, "REQ_DUP_ID", f"Duplicate requirement ID {d}.", d)
    for d in _dups(aids):
        v.add(L.BLOCKER, "AC_DUP_ID", f"Duplicate acceptance-criterion ID {d}.", d)
    for r in b.requirements:
        if not (r.description.strip() or r.title.strip()):
            v.add(L.BLOCKER, "REQ_TEXT", f"{r.id} has no text.", r.id)
        if r.in_scope and not r.acceptance_criteria:
            v.add(L.WARNING, "REQ_NO_AC", f"{r.id} has no acceptance criteria (the readiness gate will judge completeness).", r.id)
    if not b.stakeholder_review_confirmed:
        v.add(L.BLOCKER, "REQ_NOT_CONFIRMED", "The user has not confirmed that the requirements were reviewed/approved by a stakeholder.")
    return v


def validate_readiness(r: m.RequirementsReadinessReport, b: m.RequirementsBaseline) -> m.ValidationResult:
    v = m.ValidationResult()
    rids, aids = ids_in(b)
    for f in r.blockers + r.non_blocking_findings:
        if f.requirement_id not in rids:
            v.add(L.BLOCKER, "RDY_BAD_REQ_REF", f"Finding cites unknown requirement '{f.requirement_id}'.", f.requirement_id)
        if f.ac_id and f.ac_id not in aids:
            v.add(L.BLOCKER, "RDY_BAD_AC_REF", f"Finding cites unknown acceptance criterion '{f.ac_id}'.", f.ac_id)
    if any(f.severity != Severity.BLOCKER for f in r.blockers):
        v.add(L.BLOCKER, "RDY_SEVERITY", "A finding in 'blockers' is not marked BLOCKER.")
    if any(f.severity == Severity.BLOCKER for f in r.non_blocking_findings):
        v.add(L.BLOCKER, "RDY_SEVERITY", "A BLOCKER finding was listed as non-blocking.")
    if r.status == ReadinessStatus.READY and r.blockers:
        v.add(L.BLOCKER, "RDY_STATUS", "Status READY but blockers are listed.")
    if r.status == ReadinessStatus.BLOCKED and not r.blockers:
        v.add(L.BLOCKER, "RDY_STATUS", "Status BLOCKED but no blocker is listed.")
    if r.status == ReadinessStatus.BLOCKED and not r.clarification_request.strip():
        v.add(L.BLOCKER, "RDY_NO_CLARIFICATION", "BLOCKED without one consolidated clarification request.")
    for f in r.blockers:
        if not f.why_blocks_testing.strip():
            v.add(L.WARNING, "RDY_WHY", f"Blocker on {f.requirement_id} does not say why it blocks testing.", f.requirement_id)
    return v


# ------------------------------------------------------------------------------------------ test plan
def validate_plan(p: m.TestPlan, b: m.RequirementsBaseline, readiness: m.RequirementsReadinessReport | None = None) -> m.ValidationResult:
    v = m.ValidationResult()
    rids, aids = ids_in(b)
    required = {"objective": p.objective, "scope_in": p.scope_in, "scope_out": p.scope_out, "test_types": p.test_types,
                "test_approach": p.test_approach, "coverage_approach": p.coverage_approach, "entry_criteria": p.entry_criteria,
                "exit_criteria": p.exit_criteria, "risks": p.risks, "deliverables": p.deliverables,
                "regression_approach": p.regression_approach}
    for name, val in required.items():
        if not val or (isinstance(val, str) and not val.strip()):
            v.add(L.BLOCKER, "PLAN_MISSING", f"Test plan section '{name}' is missing or empty.", name)
    for rid in p.requirement_ids:
        if rid not in rids:
            v.add(L.BLOCKER, "PLAN_BAD_REQ", f"Plan references unknown requirement {rid}.", rid)
    for aid in p.ac_ids:
        if aid not in aids:
            v.add(L.BLOCKER, "PLAN_BAD_AC", f"Plan references unknown acceptance criterion {aid}.", aid)
    if not p.requirement_ids:
        v.add(L.WARNING, "PLAN_NO_REFS", "Plan does not reference any requirement IDs.")
    if (p.baseline_id, p.baseline_version) != (b.artifact_id, b.version):
        v.add(L.BLOCKER, "PLAN_BASELINE", "Plan is not linked to the confirmed baseline version.")
    if _OVERCLAIM.search(_all_text(p)):
        v.add(L.BLOCKER, "PLAN_OVERCLAIM", "Plan claims complete coverage before any test case exists.")
    if any(_OUT_OF_SCOPE.search(s) for s in p.scope_in):
        v.add(L.BLOCKER, "PLAN_OUT_OF_SCOPE_TYPE", "Plan puts performance/security testing in scope (not supported in this version).")
    for r in p.risks:
        if not r.mitigation.strip():
            v.add(L.WARNING, "PLAN_RISK_NO_MITIGATION", f"Risk without mitigation: {r.description[:60]}")
    if readiness and readiness.non_blocking_findings and not p.open_observations:
        v.add(L.WARNING, "PLAN_DROPPED_OBS", "Non-blocking readiness findings are not carried into the plan's observations.")
    return v


# ------------------------------------------------------------------------------------------ test design
def validate_design(d: m.TestDesignPackage, b: m.RequirementsBaseline, secrets: list[str] | None = None) -> m.ValidationResult:
    v = m.ValidationResult()
    rids, aids = ids_in(b)
    scen_ids = {s.id for s in d.scenarios}
    for dup in _dups([t.id for t in d.test_cases]):
        v.add(L.BLOCKER, "TC_DUP_ID", f"Duplicate test case ID {dup}.", dup)
    for dup in _dups([s.id for s in d.scenarios]):
        v.add(L.BLOCKER, "TS_DUP_ID", f"Duplicate scenario ID {dup}.", dup)
    if not d.test_cases:
        v.add(L.BLOCKER, "TD_EMPTY", "The design contains no test cases.")
    for s in d.scenarios:
        for x in s.requirement_ids:
            if x not in rids:
                v.add(L.BLOCKER, "TS_BAD_REQ", f"{s.id} references unknown requirement {x}.", s.id)
        for x in s.ac_ids:
            if x not in aids:
                v.add(L.BLOCKER, "TS_BAD_AC", f"{s.id} references unknown acceptance criterion {x}.", s.id)
    tc_ids = {t.id for t in d.test_cases}
    for t in d.test_cases:
        exploratory = tr.is_executable_case(t) is False
        if not t.objective.strip():
            v.add(L.BLOCKER, "TC_NO_OBJECTIVE", f"{t.id} has no objective.", t.id)
        if not exploratory:
            if not t.steps:
                v.add(L.BLOCKER, "TC_NO_STEPS", f"{t.id} has no steps.", t.id)
            if not t.expected_result.strip():
                v.add(L.BLOCKER, "TC_NO_EXPECTED", f"{t.id} has no measurable overall expected result.", t.id)
            if t.steps and not any(s.expected_result.strip() for s in t.steps):
                v.add(L.WARNING, "TC_STEP_EXPECTED", f"{t.id}: no step has an expected result.", t.id)
            nums = [s.number for s in t.steps]
            if nums != list(range(1, len(nums) + 1)):
                v.add(L.WARNING, "TC_STEP_NUMBERS", f"{t.id}: steps are not numbered 1..n.", t.id)
        if not t.requirement_ids and not t.ac_ids and not (t.exploratory_recommendation and t.exploratory_rationale.strip()):
            v.add(L.BLOCKER, "TC_NO_TRACE", f"{t.id} has no requirement/AC reference and is not a justified exploratory recommendation.", t.id)
        for x in t.requirement_ids:
            if x not in rids:
                v.add(L.BLOCKER, "TC_BAD_REQ", f"{t.id} references unknown requirement {x}.", t.id)
        for x in t.ac_ids:
            if x not in aids:
                v.add(L.BLOCKER, "TC_BAD_AC", f"{t.id} references unknown acceptance criterion {x}.", t.id)
        if t.scenario_id and t.scenario_id not in scen_ids:
            v.add(L.BLOCKER, "TC_BAD_SCENARIO", f"{t.id} references unknown scenario {t.scenario_id}.", t.id)
        if t.regression_candidate and not t.regression_rationale.strip():
            v.add(L.WARNING, "TC_REGRESSION_REASON", f"{t.id} is a regression candidate without a rationale.", t.id)
        for k, val in t.test_data.items():
            if re.search(r"(?i)pass|secret|token|key", k) and val and not _PLACEHOLDER.match(val.strip()):
                v.add(L.BLOCKER, "TC_SECRET_IN_DATA", f"{t.id}: test data '{k}' must be a ${{ENV_VAR}} placeholder, not a value.", t.id)
        if exploratory and t.automation_candidate != AutomationCandidate.NO:
            v.add(L.WARNING, "TC_EXPLORATORY_AUTOMATION", f"{t.id}: exploratory charters are planning artifacts and are never automated.", t.id)
    for s in d.scenarios:
        for c in s.related_case_ids:
            if c not in tc_ids:
                v.add(L.BLOCKER, "TS_BAD_CASE", f"{s.id} lists unknown test case {c}.", s.id)
    for c in d.regression_candidates:
        if c not in tc_ids:
            v.add(L.BLOCKER, "TD_BAD_REGRESSION", f"Regression candidate {c} does not exist.", c)
    # coverage: every testable AC mapped or explicitly uncovered with a reason
    declared = {e.ac_id: e for e in d.coverage_matrix}
    for r, ac in tr.testable_acs(b):
        mapped = [t.id for t in d.test_cases if tr.is_executable_case(t) and ac.id in t.ac_ids]
        if not mapped and not (ac.id in declared and declared[ac.id].uncovered_reason.strip()):
            v.add(L.BLOCKER, "AC_UNCOVERED", f"{ac.id} ({r.id}) has no test case and no recorded reason.", ac.id)
        elif not mapped:
            v.add(L.WARNING, "AC_UNCOVERED_DECLARED", f"{ac.id} is explicitly uncovered: {declared[ac.id].uncovered_reason}", ac.id)
    for e in d.coverage_matrix:
        for c in e.test_case_ids:
            if c not in tc_ids:
                v.add(L.BLOCKER, "COV_BAD_CASE", f"Coverage matrix lists unknown test case {c}.", c)
    # variety (consider, do not force)
    cats = {c for t in d.test_cases for c in t.categories}
    if d.test_cases and not any(c.value == "NEGATIVE" for c in cats):
        v.add(L.WARNING, "NO_NEGATIVE", "No negative test cases were designed; confirm none apply.")
    # duplicates
    cases = [t for t in d.test_cases if tr.is_executable_case(t)]
    for i, a in enumerate(cases):
        for bb in cases[i + 1:]:
            sa = a.title.lower() + " " + " ".join(s.action.lower() for s in a.steps)
            sb = bb.title.lower() + " " + " ".join(s.action.lower() for s in bb.steps)
            if SequenceMatcher(None, sa, sb).ratio() > 0.92 and set(a.ac_ids) == set(bb.ac_ids):
                v.add(L.WARNING, "TC_DUPLICATE", f"{a.id} and {bb.id} look like duplicates.", a.id)
    for hit in contains_secret(_all_text(d), secrets or []):
        v.add(L.BLOCKER, "SECRET_LEAK", f"A known secret value ({hit}) appears in the test design.")
    return v


# ------------------------------------------------------------------------------------------ automation (mapping part)
def validate_automation_mapping(p: m.AutomationPackage, d: m.TestDesignPackage, cfg: m.ProjectConfig) -> m.ValidationResult:
    v = m.ValidationResult()
    cands = {t.id: t for t in d.test_cases if tr.is_automation_candidate(t)}
    mapped: set[str] = set()
    for rec in p.records:
        for fn in rec.functions:
            for tc in fn.test_case_ids:
                if tc not in cands:
                    v.add(L.BLOCKER, "AUT_NOT_APPROVED_CANDIDATE", f"{rec.file_path}::{fn.test_function} maps to {tc}, which is not an approved automation candidate.", tc)
                mapped.add(tc)
    for tc in cands:
        if tc not in mapped:
            v.add(L.WARNING, "AUT_UNMAPPED_CANDIDATE", f"Approved automation candidate {tc} has no generated test function.", tc)
    needs_web = any(t.test_type in (TestType.WEB_UI, TestType.INTEGRATION) for t in cands.values())
    needs_api = any(t.test_type in (TestType.API, TestType.INTEGRATION) for t in cands.values())
    if needs_web and not cfg.web_base_url:
        v.add(L.BLOCKER, "CFG_NO_WEB_URL", "Web UI test cases exist but no web base URL is configured.")
    if needs_api and not cfg.api_base_url:
        v.add(L.BLOCKER, "CFG_NO_API_URL", "API test cases exist but no API base URL is configured.")
    if not (cfg.authorized_to_test and cfg.non_production_confirmed):
        v.add(L.BLOCKER, "CFG_NOT_AUTHORISED", "Authorisation / non-production confirmation is missing in Settings.")
    return v


# ------------------------------------------------------------------------------------------ execution outcome
def validate_outcome(o: m.ExecutionOutcome, d: m.TestDesignPackage, known_run_ids: set[str]) -> m.ValidationResult:
    v = m.ValidationResult()
    selected = set(o.selected_test_ids)
    tc_ids = {t.id for t in d.test_cases}
    for tc in selected - tc_ids:
        v.add(L.BLOCKER, "OUT_BAD_TC", f"Selected test {tc} is not in the approved design.", tc)
    results = {r.test_case_id: r for r in o.final_results}
    for tc in selected:
        if tc not in results:
            v.add(L.BLOCKER, "OUT_NO_RESULT", f"No final result recorded for {tc}.", tc)
    expected = tr.totals_from(o.final_results, o.selected_test_ids)
    if expected.model_dump() != o.totals.model_dump():
        v.add(L.BLOCKER, "OUT_TOTALS", f"Totals do not reconcile with per-test results (expected {expected.model_dump()}).")
    if sum(o.totals.model_dump().values()) != len(selected):
        v.add(L.BLOCKER, "OUT_TOTAL_COUNT", "passed+failed+blocked+skipped+unstable+not_run != selected test population.")
    for rid in o.run_ids:
        if rid not in known_run_ids:
            v.add(L.BLOCKER, "OUT_BAD_RUN", f"Run {rid} is not recorded.", rid)
    for r in o.final_results:
        if r.status == TestOutcome.SKIPPED and not r.note.strip():
            v.add(L.WARNING, "OUT_SKIP_NO_REASON", f"{r.test_case_id} was skipped without a justification.", r.test_case_id)
        if r.status in (TestOutcome.FAILED, TestOutcome.UNSTABLE) and not r.evidence_paths:
            v.add(L.WARNING, "OUT_NO_EVIDENCE", f"{r.test_case_id} failed without attached evidence paths.", r.test_case_id)
        if r.execution_health.value == "UNKNOWN_EXECUTION_ERROR":
            v.add(L.WARNING, "OUT_UNKNOWN", f"{r.test_case_id}: execution error could not be classified.", r.test_case_id)
    for i in o.unresolved_issues:
        v.add(L.WARNING, "OUT_UNRESOLVED", f"Unresolved: {i.test_case_id} [{i.category}] {i.summary[:80]}", i.test_case_id)
    return v


# ------------------------------------------------------------------------------------------ closure report
def validate_closure(rep: m.TestClosureReport, expected_metrics: list[m.MetricValue], det_criteria: list[m.ExitCriterionAssessment],
                     secrets: list[str] | None = None) -> m.ValidationResult:
    v = m.ValidationResult()
    got = {x.name: x for x in rep.coverage_metrics + rep.execution_metrics}
    for e in expected_metrics:
        g = got.get(e.name)
        if g is None:
            v.add(L.BLOCKER, "RPT_METRIC_MISSING", f"Metric '{e.name}' missing.", e.name)
        elif (g.numerator, g.denominator, g.value) != (e.numerator, e.denominator, e.value):
            v.add(L.BLOCKER, "RPT_METRIC_MISMATCH", f"Metric '{e.name}' differs from the persisted records.", e.name)
    if rep.narrative is None:
        v.add(L.BLOCKER, "RPT_NO_NARRATIVE", "The QA narrative/recommendation is missing.")
    else:
        failing = [c for c in det_criteria if c.status == CriterionStatus.NOT_MET]
        if failing and rep.narrative.recommendation == Recommendation.GO:
            v.add(L.BLOCKER, "RPT_RECOMMENDATION", "Recommendation GO contradicts exit criteria that are NOT_MET.")
        unknown = [c for c in det_criteria if c.status == CriterionStatus.UNKNOWN]
        if unknown and rep.narrative.recommendation == Recommendation.GO:
            v.add(L.WARNING, "RPT_RECOMMENDATION_UNKNOWN", "Recommendation GO while some exit criteria are UNKNOWN.")
    if {c.criterion for c in rep.exit_criteria_assessment} != {c.criterion for c in det_criteria}:
        v.add(L.BLOCKER, "RPT_CRITERIA", "Deterministic exit-criteria assessment was altered or is missing.")
    for hit in contains_secret(_all_text(rep), secrets or []):
        v.add(L.BLOCKER, "SECRET_LEAK", f"A known secret value ({hit}) appears in the report.")
    return v


def validate_no_credentials_in_code(files: dict[str, str]) -> m.ValidationResult:
    v = m.ValidationResult()
    for path, code in files.items():
        for line_no, line in find_hardcoded_credentials(code):
            v.add(L.BLOCKER, "CODE_HARDCODED_CREDENTIAL", f"{path}:{line_no} looks like a hard-coded credential: {line}", path)
    return v
