"""Enumerations shared by agents, database, services and UI (single vocabulary)."""
from __future__ import annotations

from enum import Enum


class WorkflowStatus(str, Enum):
    REQUIREMENTS_INTAKE = "REQUIREMENTS_INTAKE"                 # human: confirm a baseline
    REQUIREMENTS_READINESS = "REQUIREMENTS_READINESS"           # auto
    WAITING_FOR_CLARIFICATION = "WAITING_FOR_CLARIFICATION"     # human
    REQUIREMENTS_REASSESSMENT = "REQUIREMENTS_REASSESSMENT"     # auto (the single reassessment)
    BLOCKED_REQUIREMENTS = "BLOCKED_REQUIREMENTS"               # terminal until a NEW baseline
    TEST_PLAN_GENERATION = "TEST_PLAN_GENERATION"               # auto
    TEST_PLAN_VALIDATION = "TEST_PLAN_VALIDATION"               # auto
    TEST_PLAN_REFINEMENT = "TEST_PLAN_REFINEMENT"               # auto
    WAITING_FOR_PHASE_1_APPROVAL = "WAITING_FOR_PHASE_1_APPROVAL"
    BLOCKED_PHASE_1 = "BLOCKED_PHASE_1"
    TEST_DESIGN = "TEST_DESIGN"
    TEST_DESIGN_VALIDATION = "TEST_DESIGN_VALIDATION"
    TEST_DESIGN_REFINEMENT = "TEST_DESIGN_REFINEMENT"
    WAITING_FOR_PHASE_2_APPROVAL = "WAITING_FOR_PHASE_2_APPROVAL"
    BLOCKED_PHASE_2 = "BLOCKED_PHASE_2"
    AUTOMATION_GENERATION = "AUTOMATION_GENERATION"
    AUTOMATION_STATIC_VALIDATION = "AUTOMATION_STATIC_VALIDATION"
    WAITING_FOR_AUTOMATION_EXECUTION_APPROVAL = "WAITING_FOR_AUTOMATION_EXECUTION_APPROVAL"
    BLOCKED_AUTOMATION = "BLOCKED_AUTOMATION"                   # rejected: manual correction
    EXECUTION_AND_BOUNDED_SELF_HEALING = "EXECUTION_AND_BOUNDED_SELF_HEALING"
    EXECUTION_RESULT_VALIDATION = "EXECUTION_RESULT_VALIDATION"
    WAITING_FOR_PHASE_3_APPROVAL = "WAITING_FOR_PHASE_3_APPROVAL"
    BLOCKED_PHASE_3 = "BLOCKED_PHASE_3"
    CLOSURE_REPORT_GENERATION = "CLOSURE_REPORT_GENERATION"
    CLOSURE_REPORT_VALIDATION = "CLOSURE_REPORT_VALIDATION"
    CLOSURE_REFINEMENT = "CLOSURE_REFINEMENT"
    WAITING_FOR_PHASE_4_APPROVAL = "WAITING_FOR_PHASE_4_APPROVAL"
    BLOCKED_PHASE_4 = "BLOCKED_PHASE_4"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"                                           # recoverable technical error (LLM/quota/etc.)


class Gate(str, Enum):
    BASELINE = "BASELINE"
    PHASE_1 = "PHASE_1"                    # test plan
    PHASE_2 = "PHASE_2"                    # test design
    PHASE_3_PRE_EXEC = "PHASE_3_PRE_EXEC"  # authorisation to run AI-generated code
    PHASE_3 = "PHASE_3"                    # execution outcome
    PHASE_4 = "PHASE_4"                    # closure report


class ArtifactType(str, Enum):
    REQUIREMENTS_BASELINE = "REQUIREMENTS_BASELINE"
    READINESS_REPORT = "READINESS_REPORT"
    TEST_PLAN = "TEST_PLAN"
    TEST_DESIGN = "TEST_DESIGN"
    AUTOMATION_PACKAGE = "AUTOMATION_PACKAGE"
    EXECUTION_RUN = "EXECUTION_RUN"
    EXECUTION_OUTCOME = "EXECUTION_OUTCOME"
    CLOSURE_REPORT = "CLOSURE_REPORT"
    QA_ASSESSMENT = "QA_ASSESSMENT"
    REGRESSION_REPORT = "REGRESSION_REPORT"


class Priority(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class Severity(str, Enum):
    BLOCKER = "BLOCKER"
    NON_BLOCKING = "NON_BLOCKING"


class ReadinessCategory(str, Enum):
    COMPLETENESS = "COMPLETENESS"
    CLARITY = "CLARITY"
    TESTABILITY = "TESTABILITY"
    CONSISTENCY = "CONSISTENCY"
    DEPENDENCIES = "DEPENDENCIES"


class ReadinessStatus(str, Enum):
    READY = "READY"
    BLOCKED = "BLOCKED"


class TestType(str, Enum):
    __test__ = False  # not a pytest class
    WEB_UI = "WEB_UI"
    API = "API"
    INTEGRATION = "INTEGRATION"
    EXPLORATORY_CHARTER = "EXPLORATORY_CHARTER"


class TestCategory(str, Enum):
    __test__ = False
    FUNCTIONAL = "FUNCTIONAL"
    POSITIVE = "POSITIVE"
    NEGATIVE = "NEGATIVE"
    BOUNDARY = "BOUNDARY"
    SMOKE = "SMOKE"
    REGRESSION = "REGRESSION"


class AutomationCandidate(str, Enum):
    YES = "YES"
    NO = "NO"
    PARTIAL = "PARTIAL"


class Framework(str, Enum):
    PLAYWRIGHT = "PLAYWRIGHT"
    HTTPX = "HTTPX"


class ValidationLevel(str, Enum):
    PASS = "PASS"
    WARNING = "WARNING"
    BLOCKER = "BLOCKER"


class Decision(str, Enum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class ExecutionHealth(str, Enum):
    OK = "OK"
    AUTOMATION_SCRIPT_ERROR = "AUTOMATION_SCRIPT_ERROR"
    FLAKY_TEST = "FLAKY_TEST"
    ENVIRONMENT_ERROR = "ENVIRONMENT_ERROR"
    TEST_DATA_ERROR = "TEST_DATA_ERROR"
    UNKNOWN_EXECUTION_ERROR = "UNKNOWN_EXECUTION_ERROR"


class TestOutcome(str, Enum):
    __test__ = False
    PASSED = "PASSED"
    FAILED = "FAILED"        # reliable assertion failure = potential application defect
    BLOCKED = "BLOCKED"
    SKIPPED = "SKIPPED"
    UNSTABLE = "UNSTABLE"
    NOT_RUN = "NOT_RUN"


class RepairStatus(str, Enum):
    REPAIRED = "REPAIRED"
    UNRESOLVED = "UNRESOLVED"
    NOT_ELIGIBLE = "NOT_ELIGIBLE"


class RunPurpose(str, Enum):
    INITIAL = "INITIAL"
    VERIFICATION = "VERIFICATION"
    POST_REPAIR = "POST_REPAIR"
    REGRESSION = "REGRESSION"


class RegressionChange(str, Enum):
    NEWLY_FAILING = "NEWLY_FAILING"
    STILL_FAILING = "STILL_FAILING"
    FIXED = "FIXED"                      # failed before, passes now
    NOW_PASSING = "NOW_PASSING"          # had no usable result before, passes now
    STILL_PASSING = "STILL_PASSING"
    INCONCLUSIVE = "INCONCLUSIVE"        # blocked, skipped or unstable: says nothing about the application


class LinkType(str, Enum):
    HAS_AC = "HAS_AC"
    COVERED_BY_SCENARIO = "COVERED_BY_SCENARIO"
    SCENARIO_HAS_CASE = "SCENARIO_HAS_CASE"
    COVERED_BY_CASE = "COVERED_BY_CASE"
    AUTOMATED_BY = "AUTOMATED_BY"
    EXECUTED_IN = "EXECUTED_IN"
    DERIVED_FROM = "DERIVED_FROM"
    REPAIRS = "REPAIRS"


class Recommendation(str, Enum):
    GO = "GO"
    CONDITIONAL_GO = "CONDITIONAL_GO"
    NO_GO = "NO_GO"
    INCONCLUSIVE = "INCONCLUSIVE"


class CriterionStatus(str, Enum):
    MET = "MET"
    NOT_MET = "NOT_MET"
    UNKNOWN = "UNKNOWN"


class AgentName(str, Enum):
    QA_LEAD = "QA_LEAD"
    TEST_DESIGN = "TEST_DESIGN"
    AUTOMATION_ENGINEER = "AUTOMATION_ENGINEER"
    EXECUTION = "EXECUTION"


# Display-ID prefixes (collision-safe counters live in the database)
PREFIX = {
    ArtifactType.REQUIREMENTS_BASELINE: "BL", ArtifactType.READINESS_REPORT: "RDY", ArtifactType.TEST_PLAN: "TP",
    ArtifactType.TEST_DESIGN: "TD", ArtifactType.AUTOMATION_PACKAGE: "AUT", ArtifactType.EXECUTION_RUN: "RUN",
    ArtifactType.EXECUTION_OUTCOME: "EXO", ArtifactType.CLOSURE_REPORT: "RPT", ArtifactType.QA_ASSESSMENT: "QAA",
    ArtifactType.REGRESSION_REPORT: "REG",
}
GATE_ARTIFACT = {
    Gate.BASELINE: ArtifactType.REQUIREMENTS_BASELINE, Gate.PHASE_1: ArtifactType.TEST_PLAN,
    Gate.PHASE_2: ArtifactType.TEST_DESIGN, Gate.PHASE_3_PRE_EXEC: ArtifactType.AUTOMATION_PACKAGE,
    Gate.PHASE_3: ArtifactType.EXECUTION_OUTCOME, Gate.PHASE_4: ArtifactType.CLOSURE_REPORT,
}
