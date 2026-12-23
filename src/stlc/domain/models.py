"""Pydantic v2 contracts. Agents exchange these objects; the database stores their JSON; the UI renders them."""
from __future__ import annotations

from pydantic import BaseModel, Field

from .enums import (
    AutomationCandidate, CriterionStatus, Decision, ExecutionHealth,
    Framework, Gate, LinkType, Priority,
    ReadinessCategory, ReadinessStatus, Recommendation, RepairStatus,
    RegressionChange, RunPurpose, Severity, TestCategory, TestOutcome,
    TestType, ValidationLevel, WorkflowStatus,
)


# ----------------------------------------------------------------------------- common
class ArtifactRef(BaseModel):
    artifact_id: str
    version: int = Field(ge=1)
    content_hash: str = ""


class ValidationFinding(BaseModel):
    level: ValidationLevel
    code: str
    message: str
    ref: str = ""


class ValidationResult(BaseModel):
    findings: list[ValidationFinding] = Field(default_factory=list)

    @property
    def has_blocker(self) -> bool:
        return any(f.level == ValidationLevel.BLOCKER for f in self.findings)

    @property
    def warnings(self) -> list[ValidationFinding]:
        return [f for f in self.findings if f.level == ValidationLevel.WARNING]

    @property
    def blockers(self) -> list[ValidationFinding]:
        return [f for f in self.findings if f.level == ValidationLevel.BLOCKER]

    def add(self, level: ValidationLevel, code: str, message: str, ref: str = "") -> None:
        self.findings.append(ValidationFinding(level=level, code=code, message=message, ref=ref))

    def summary(self) -> str:
        return f"{len(self.blockers)} blocker(s), {len(self.warnings)} warning(s)"


class ApprovalRecord(BaseModel):
    approval_id: str
    gate: Gate
    artifact_id: str
    artifact_version: int
    artifact_hash: str
    decision: Decision
    reviewer: str
    comments: str = ""
    timestamp: str


class TraceabilityLink(BaseModel):
    source_artifact_id: str
    source_artifact_type: str
    target_artifact_id: str
    target_artifact_type: str
    link_type: LinkType
    source_version: int | None = None
    target_version: int | None = None


# ----------------------------------------------------------------------------- project configuration
class ProjectConfig(BaseModel):
    name: str = "STLC Project"
    web_base_url: str = ""
    api_base_url: str = ""
    env_label: str = "STAGING"
    environment_notes: str = ""
    test_data_notes: str = ""
    auth_description: str = ""                      # e.g. "form login, creds via env vars" (no secrets)
    auth_env_var_names: list[str] = Field(default_factory=list)
    authorized_to_test: bool = False                # user owns/is authorised to test the target
    non_production_confirmed: bool = False          # target is dev/test/staging
    api_context: str = ""                           # summary of an uploaded OpenAPI spec (methods, paths, body fields): grounding for API tests
    allow_ui_discovery: bool = False                # opt-in: read-only browser access to the target (initial snapshots + the agent's live browser tools)


# ----------------------------------------------------------------------------- requirements
class SourceRef(BaseModel):
    filename: str = ""
    file_hash: str = ""
    location: str = ""            # PDF page, DOCX heading/paragraph, sheet/row ...
    imported_at: str = ""


class AcceptanceCriterion(BaseModel):
    id: str
    text: str = Field(min_length=1)
    testable: bool = True


class Requirement(BaseModel):
    id: str
    title: str = Field(min_length=1)
    description: str = ""                           # the user story / requirement text
    priority: Priority = Priority.MEDIUM
    notes: str = ""
    acceptance_criteria: list[AcceptanceCriterion] = Field(default_factory=list)
    source: SourceRef | None = None
    in_scope: bool = True


class RequirementsBaseline(BaseModel):
    artifact_id: str = ""
    version: int = 0
    requirements: list[Requirement] = Field(default_factory=list)
    openapi_summary: str = ""
    stakeholder_review_confirmed: bool = False
    sources: list[SourceRef] = Field(default_factory=list)
    created_at: str = ""


class Finding(BaseModel):
    severity: Severity
    category: ReadinessCategory
    requirement_id: str
    ac_id: str = ""
    message: str
    why_blocks_testing: str = ""                    # required for blockers


class RequirementsReadinessReport(BaseModel):
    baseline_id: str = ""
    baseline_version: int = 0
    status: ReadinessStatus
    summary: str
    blockers: list[Finding] = Field(default_factory=list)
    non_blocking_findings: list[Finding] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    source_requirement_ids: list[str] = Field(default_factory=list)
    clarification_request: str = ""
    review_number: int = 1


# ----------------------------------------------------------------------------- test plan
class Risk(BaseModel):
    description: str
    mitigation: str = ""


class TestPlan(BaseModel):
    __test__ = False
    artifact_id: str = ""
    version: int = 0
    baseline_id: str = ""
    baseline_version: int = 0
    objective: str
    scope_in: list[str] = Field(default_factory=list)
    scope_out: list[str] = Field(default_factory=list)
    test_types: list[TestType] = Field(default_factory=list)
    test_approach: str = ""
    coverage_approach: str = ""
    environment_summary: str = ""
    test_data_needs: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    risks: list[Risk] = Field(default_factory=list)
    entry_criteria: list[str] = Field(default_factory=list)
    exit_criteria: list[str] = Field(default_factory=list)
    deliverables: list[str] = Field(default_factory=list)
    regression_approach: str = ""
    known_limitations: list[str] = Field(default_factory=list)
    open_observations: list[str] = Field(default_factory=list)
    requirement_ids: list[str] = Field(default_factory=list)
    ac_ids: list[str] = Field(default_factory=list)
    revision_note: str = ""


class QAPhaseAssessment(BaseModel):
    phase: str
    reviewed: list[ArtifactRef] = Field(default_factory=list)
    overall_assessment: str
    material_risks: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    confidence_and_limitations: str = ""


class ChangeRequestAssessment(BaseModel):
    """QA Lead's reading of human reviewer feedback. The Flow (not the LLM) decides who receives it."""
    summary: str
    required_changes: list[str] = Field(default_factory=list)
    out_of_scope_requests: list[str] = Field(default_factory=list)


# ----------------------------------------------------------------------------- test design
class TestStep(BaseModel):
    __test__ = False
    number: int = Field(ge=1)
    action: str = Field(min_length=1)
    expected_result: str = ""


class TestScenario(BaseModel):
    __test__ = False
    id: str
    version: int = 1
    title: str = Field(min_length=1)
    objective: str = ""
    requirement_ids: list[str] = Field(default_factory=list)
    ac_ids: list[str] = Field(default_factory=list)
    test_type: TestType = TestType.WEB_UI
    categories: list[TestCategory] = Field(default_factory=list)
    priority: Priority = Priority.MEDIUM
    risk_rationale: str = ""
    preconditions: list[str] = Field(default_factory=list)
    related_case_ids: list[str] = Field(default_factory=list)
    regression_candidate: bool = False
    regression_rationale: str = ""


class TestCase(BaseModel):
    __test__ = False
    id: str
    version: int = 1
    title: str = Field(min_length=1)
    objective: str = ""
    requirement_ids: list[str] = Field(default_factory=list)
    ac_ids: list[str] = Field(default_factory=list)
    scenario_id: str = ""
    test_type: TestType = TestType.WEB_UI
    categories: list[TestCategory] = Field(default_factory=list)
    priority: Priority = Priority.MEDIUM
    severity_rationale: str = ""
    preconditions: list[str] = Field(default_factory=list)
    test_data: dict[str, str] = Field(default_factory=dict)       # secret placeholders only, e.g. {"password": "${STLC_TEST_PASSWORD}"}
    steps: list[TestStep] = Field(default_factory=list)
    expected_result: str = ""
    automation_candidate: AutomationCandidate = AutomationCandidate.YES
    automation_rationale: str = ""
    regression_candidate: bool = False
    regression_rationale: str = ""
    target_hints: list[str] = Field(default_factory=list)         # endpoint / locator hints from source material
    assumptions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    exploratory_recommendation: bool = False                      # charter / risk-based recommendation (not executed)
    exploratory_rationale: str = ""


class CoverageEntry(BaseModel):
    ac_id: str
    requirement_id: str = ""
    test_case_ids: list[str] = Field(default_factory=list)
    uncovered_reason: str = ""


class TestDesignPackage(BaseModel):
    __test__ = False
    artifact_id: str = ""
    version: int = 0
    plan_id: str = ""
    plan_version: int = 0
    baseline_id: str = ""
    baseline_version: int = 0
    scenarios: list[TestScenario] = Field(default_factory=list)
    test_cases: list[TestCase] = Field(default_factory=list)
    regression_candidates: list[str] = Field(default_factory=list)      # test case IDs
    coverage_matrix: list[CoverageEntry] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    generation_notes: str = ""


# ----------------------------------------------------------------------------- automation
class FunctionMap(BaseModel):
    test_function: str
    test_case_ids: list[str] = Field(min_length=1)


class DraftFile(BaseModel):
    path: str                                       # relative to the automation workspace, e.g. tests/test_api_login.py
    content: str
    framework: Framework = Framework.PLAYWRIGHT
    functions: list[FunctionMap] = Field(default_factory=list)


class AutomationDraft(BaseModel):
    """What the Senior Automation Engineer returns. The app writes the files; it never trusts paths blindly."""
    files: list[DraftFile] = Field(default_factory=list)
    env_var_names: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    generation_notes: list[str] = Field(default_factory=list)
    known_limitations: list[str] = Field(default_factory=list)


class AutomationScriptRecord(BaseModel):
    script_id: str
    version: int = 1
    file_path: str
    framework: Framework
    functions: list[FunctionMap] = Field(default_factory=list)
    file_hash: str = ""


class AutomationPackage(BaseModel):
    artifact_id: str = ""
    version: int = 0
    parent_version: int | None = None               # set for repaired versions
    design_id: str = ""
    design_version: int = 0
    records: list[AutomationScriptRecord] = Field(default_factory=list)
    support_files: dict[str, str] = Field(default_factory=dict)   # app-generated scaffold: path -> sha256
    env_var_names: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    generation_notes: list[str] = Field(default_factory=list)
    known_limitations: list[str] = Field(default_factory=list)
    static_validation: ValidationResult = Field(default_factory=ValidationResult)
    workspace_dir: str = ""
    change_note: str = ""


class RepairRequest(BaseModel):
    repair_request_id: str
    failure_category: ExecutionHealth
    summary: str
    test_case_id: str
    automation_id: str
    automation_version: int
    run_id: str
    script_path: str
    code_excerpt: str = ""
    stack_trace: str = ""
    log_excerpt: str = ""
    evidence_paths: list[str] = Field(default_factory=list)
    page_snapshot: str = ""                          # URL + ARIA snapshot of the page when the test failed (the only evidence for locator changes)
    api_context: str = ""                           # API spec excerpt (exact methods/paths/body fields) for repairing wrong-URL/ID failures
    http_log: str = ""                              # the failing test's REAL API requests + responses (status, body): the evidence for API repairs
    retry_history: list[str] = Field(default_factory=list)
    prior_repairs: list[str] = Field(default_factory=list)
    suspected_root_cause: str = ""
    root_cause_confidence: str = "LOW"
    attempt_number: int = 1
    allowed_scope: list[str] = Field(default_factory=list)
    forbidden_changes: list[str] = Field(default_factory=list)
    approved_steps: list[str] = Field(default_factory=list)          # so the agent can see intent it must preserve
    approved_expected_result: str = ""
    test_function: str = ""                                          # the failing function inside script_path
    file_content: str = ""                                           # the COMPLETE current script_path (so a whole-file answer is possible)
    related_test_case_ids: list[str] = Field(default_factory=list)  # other tests in the same file failing with the SAME error: fixed in one go
    related_failures: list[str] = Field(default_factory=list)       # "TC-002 test_x: <error line>" for each related test


class AutomationRepairDraft(BaseModel):
    status: RepairStatus
    root_cause: str = ""
    evidence: list[str] = Field(default_factory=list)
    changed_files: list[DraftFile] = Field(default_factory=list)
    change_summary: str = ""
    remaining_risk: str = ""


class AutomationRepairResult(BaseModel):
    repair_request_id: str
    status: RepairStatus
    root_cause: str = ""
    evidence: list[str] = Field(default_factory=list)
    files_changed: list[str] = Field(default_factory=list)
    change_summary: str = ""
    diff_reference: str = ""
    validation_results: ValidationResult = Field(default_factory=ValidationResult)
    repair_attempt_number: int = 1
    remaining_risk: str = ""
    new_package_version: int | None = None


# ----------------------------------------------------------------------------- execution
class TestExecutionResult(BaseModel):
    __test__ = False
    test_case_id: str
    automation_script_id: str = ""
    test_function: str = ""
    status: TestOutcome
    execution_health: ExecutionHealth = ExecutionHealth.OK
    duration: float = 0.0
    attempt: int = 1
    error_summary: str = ""
    stack_trace: str = ""
    evidence_paths: list[str] = Field(default_factory=list)
    started_at: str = ""
    finished_at: str = ""
    run_id: str = ""
    note: str = ""


class RunTotals(BaseModel):
    passed: int = 0
    failed: int = 0
    blocked: int = 0
    skipped: int = 0
    unstable: int = 0
    not_run: int = 0

    @property
    def executed(self) -> int:
        return self.passed + self.failed + self.blocked + self.skipped + self.unstable


class ExecutionRunReport(BaseModel):
    run_id: str = ""
    purpose: RunPurpose = RunPurpose.INITIAL
    automation_id: str = ""
    automation_version: int = 0
    target_environment_label: str = ""
    selected_test_ids: list[str] = Field(default_factory=list)
    started_at: str = ""
    finished_at: str = ""
    exit_code: int | None = None
    timed_out: bool = False
    results: list[TestExecutionResult] = Field(default_factory=list)
    totals: RunTotals = Field(default_factory=RunTotals)
    environment_notes: list[str] = Field(default_factory=list)
    artifact_paths: list[str] = Field(default_factory=list)          # junit.xml, stdout.log ... (redacted)
    command_summary: str = ""


class ClassificationProposal(BaseModel):
    """Execution Agent's proposal for results the deterministic classifier could not decide (UNKNOWN)."""
    test_case_id: str
    proposed_health: ExecutionHealth
    reason: str
    evidence: list[str] = Field(default_factory=list)


class ClassificationProposals(BaseModel):
    proposals: list[ClassificationProposal] = Field(default_factory=list)


class RepairHistoryEntry(BaseModel):
    repair_request_id: str
    test_case_id: str
    attempt_number: int
    status: RepairStatus
    summary: str
    diff_reference: str = ""
    package_version_before: int = 0
    package_version_after: int | None = None
    outcome_after: str = ""


class UnresolvedIssue(BaseModel):
    test_case_id: str
    category: str                      # ExecutionHealth or "POTENTIAL_APPLICATION_DEFECT"
    summary: str
    evidence_paths: list[str] = Field(default_factory=list)


class ExecutionOutcome(BaseModel):
    """Aggregated Phase 3 outcome that the human approves (artifact EXECUTION_OUTCOME)."""
    artifact_id: str = ""
    version: int = 0
    automation_id: str = ""
    approved_automation_version: int = 0
    final_automation_version: int = 0
    run_ids: list[str] = Field(default_factory=list)
    final_results: list[TestExecutionResult] = Field(default_factory=list)
    totals: RunTotals = Field(default_factory=RunTotals)
    repair_history: list[RepairHistoryEntry] = Field(default_factory=list)
    unresolved_issues: list[UnresolvedIssue] = Field(default_factory=list)
    environment_issues: list[str] = Field(default_factory=list)
    selected_test_ids: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ExtractedRequirement(BaseModel):
    title: str
    description: str = ""
    priority: Priority = Priority.MEDIUM
    notes: str = ""
    acceptance_criteria: list[str] = Field(default_factory=list)


class RequirementsExtraction(BaseModel):
    """A free-form document sorted into requirements by the QA Lead. Checked against the document before anyone sees it."""
    requirements: list[ExtractedRequirement] = Field(default_factory=list)


class RegressionDelta(BaseModel):
    test_case_id: str
    before: str = ""                   # last known result, "" when there was none
    before_source: str = ""            # the outcome or regression run it comes from
    after: str
    change: RegressionChange


class RegressionReport(BaseModel):
    """One re-run of an approved suite (artifact REGRESSION_REPORT). Never changes the approved outcome it refers to."""
    regression_id: str = ""
    version: int = 0
    outcome_id: str = ""
    outcome_version: int = 0
    automation_id: str = ""
    automation_version: int = 0
    design_id: str = ""
    design_version: int = 0
    selection: str = "all"
    requested_by: str = ""
    environment_label: str = ""
    target: str = ""
    started_at: str = ""
    finished_at: str = ""
    selected_test_ids: list[str] = Field(default_factory=list)
    run_ids: list[str] = Field(default_factory=list)
    results: list[TestExecutionResult] = Field(default_factory=list)
    totals: RunTotals = Field(default_factory=RunTotals)
    changes: list[RegressionDelta] = Field(default_factory=list)


# ----------------------------------------------------------------------------- closure report
class MetricValue(BaseModel):
    name: str
    numerator: int | None = None
    denominator: int | None = None
    value: str = "N/A"                  # "N/A" when denominator is zero
    formula: str = ""


class ExitCriterionAssessment(BaseModel):
    criterion: str
    status: CriterionStatus
    evidence: str = ""
    deterministic: bool = True


class QANarrative(BaseModel):
    """The only part of the closure report written by the QA Lead LLM; numbers come from the database."""
    executive_summary: str
    plan_exit_criteria_judgement: list[ExitCriterionAssessment] = Field(default_factory=list)
    unresolved_risks: list[str] = Field(default_factory=list)
    known_limitations: list[str] = Field(default_factory=list)
    recommendation: Recommendation
    recommendation_rationale: str


class TestClosureReport(BaseModel):
    __test__ = False
    report_id: str = ""
    version: int = 0
    baseline_id: str = ""
    baseline_version: int = 0
    plan_id: str = ""
    plan_version: int = 0
    design_id: str = ""
    design_version: int = 0
    automation_id: str = ""
    automation_version: int = 0
    outcome_id: str = ""
    outcome_version: int = 0
    run_ids: list[str] = Field(default_factory=list)
    objective: str = ""
    scope_in: list[str] = Field(default_factory=list)
    scope_out: list[str] = Field(default_factory=list)
    test_plan_summary: str = ""
    scenario_count: int = 0
    test_case_count: int = 0
    coverage_metrics: list[MetricValue] = Field(default_factory=list)
    execution_metrics: list[MetricValue] = Field(default_factory=list)
    execution_totals: RunTotals = Field(default_factory=RunTotals)
    findings: list[UnresolvedIssue] = Field(default_factory=list)          # potential app defects
    repair_history: list[RepairHistoryEntry] = Field(default_factory=list)
    flaky_tests: list[str] = Field(default_factory=list)
    environment_issues: list[str] = Field(default_factory=list)
    requirements_not_covered: list[str] = Field(default_factory=list)
    exit_criteria_assessment: list[ExitCriterionAssessment] = Field(default_factory=list)
    narrative: QANarrative | None = None
    evidence_paths: list[str] = Field(default_factory=list)
    final_approval_status: str = "PENDING"
    generated_at: str = ""


# ----------------------------------------------------------------------------- workflow state (persisted in SQLite)
class WorkflowState(BaseModel):
    status: WorkflowStatus = WorkflowStatus.REQUIREMENTS_INTAKE
    baseline: ArtifactRef | None = None
    readiness: ArtifactRef | None = None
    plan: ArtifactRef | None = None
    design: ArtifactRef | None = None
    automation: ArtifactRef | None = None            # latest (possibly repaired) package
    approved_automation: ArtifactRef | None = None   # the version the human authorised
    outcome: ArtifactRef | None = None
    report: ArtifactRef | None = None
    readiness_reviews: int = 0
    clarification_cycles: int = 0
    refinements: dict[str, int] = Field(default_factory=dict)       # gate -> AI refinements used for the current artifact lineage
    validation_retries: dict[str, int] = Field(default_factory=dict)
    last_validation: ValidationResult = Field(default_factory=ValidationResult)
    pending_feedback: dict[str, str] = Field(default_factory=dict)  # gate -> reviewer comments for the single refinement
    message: str = ""                                   # what is waiting / why blocked (human readable)
    failed_from: WorkflowStatus | None = None           # status to resume after a technical FAILED (LLM quota, missing config...)
    last_error: str = ""
    updated_at: str = ""
