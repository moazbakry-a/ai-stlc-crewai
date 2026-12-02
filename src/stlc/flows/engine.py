"""Pure, deterministic state-machine rules. No I/O, no LLM. The Flow and the approval service both call these."""
from __future__ import annotations

from ..domain.enums import Decision, Gate, ReadinessStatus, WorkflowStatus as S

GATE_WAIT = {
    Gate.PHASE_1: S.WAITING_FOR_PHASE_1_APPROVAL,
    Gate.PHASE_2: S.WAITING_FOR_PHASE_2_APPROVAL,
    Gate.PHASE_3_PRE_EXEC: S.WAITING_FOR_AUTOMATION_EXECUTION_APPROVAL,
    Gate.PHASE_3: S.WAITING_FOR_PHASE_3_APPROVAL,
    Gate.PHASE_4: S.WAITING_FOR_PHASE_4_APPROVAL,
}
WAIT_GATE = {v: k for k, v in GATE_WAIT.items()}
ON_APPROVE = {
    Gate.PHASE_1: S.TEST_DESIGN, Gate.PHASE_2: S.AUTOMATION_GENERATION,
    Gate.PHASE_3_PRE_EXEC: S.EXECUTION_AND_BOUNDED_SELF_HEALING, Gate.PHASE_3: S.CLOSURE_REPORT_GENERATION,
    Gate.PHASE_4: S.COMPLETED,
}
REFINE = {Gate.PHASE_1: S.TEST_PLAN_REFINEMENT, Gate.PHASE_2: S.TEST_DESIGN_REFINEMENT, Gate.PHASE_4: S.CLOSURE_REFINEMENT}
BLOCKED = {Gate.PHASE_1: S.BLOCKED_PHASE_1, Gate.PHASE_2: S.BLOCKED_PHASE_2, Gate.PHASE_3_PRE_EXEC: S.BLOCKED_AUTOMATION,
           Gate.PHASE_3: S.BLOCKED_PHASE_3, Gate.PHASE_4: S.BLOCKED_PHASE_4}
# which gate a validation step belongs to, and where a blocker-driven retry goes
VALIDATION_RETRY = {Gate.PHASE_1: S.TEST_PLAN_REFINEMENT, Gate.PHASE_2: S.TEST_DESIGN_REFINEMENT,
                    Gate.PHASE_3_PRE_EXEC: S.AUTOMATION_GENERATION, Gate.PHASE_4: S.CLOSURE_REFINEMENT}
VALIDATION_OK = {Gate.PHASE_1: S.WAITING_FOR_PHASE_1_APPROVAL, Gate.PHASE_2: S.WAITING_FOR_PHASE_2_APPROVAL,
                 Gate.PHASE_3_PRE_EXEC: S.WAITING_FOR_AUTOMATION_EXECUTION_APPROVAL,
                 Gate.PHASE_3: S.WAITING_FOR_PHASE_3_APPROVAL, Gate.PHASE_4: S.WAITING_FOR_PHASE_4_APPROVAL}

AUTO_STATUSES = frozenset({
    S.REQUIREMENTS_READINESS, S.REQUIREMENTS_REASSESSMENT, S.TEST_PLAN_GENERATION, S.TEST_PLAN_VALIDATION,
    S.TEST_PLAN_REFINEMENT, S.TEST_DESIGN, S.TEST_DESIGN_VALIDATION, S.TEST_DESIGN_REFINEMENT,
    S.AUTOMATION_GENERATION, S.AUTOMATION_STATIC_VALIDATION, S.EXECUTION_AND_BOUNDED_SELF_HEALING,
    S.EXECUTION_RESULT_VALIDATION, S.CLOSURE_REPORT_GENERATION, S.CLOSURE_REPORT_VALIDATION, S.CLOSURE_REFINEMENT})
WAITING_STATUSES = frozenset(GATE_WAIT.values()) | {S.WAITING_FOR_CLARIFICATION, S.REQUIREMENTS_INTAKE}
STOPPED_STATUSES = frozenset({S.BLOCKED_REQUIREMENTS, S.BLOCKED_PHASE_1, S.BLOCKED_PHASE_2, S.BLOCKED_AUTOMATION,
                              S.BLOCKED_PHASE_3, S.BLOCKED_PHASE_4, S.COMPLETED, S.FAILED})
# Statuses from which a human may explicitly start over with a NEW requirements baseline
NEW_BASELINE_ALLOWED = frozenset({S.REQUIREMENTS_INTAKE, S.BLOCKED_REQUIREMENTS, S.COMPLETED, S.FAILED} | set(BLOCKED.values()))


def is_auto(status: S) -> bool:
    return status in AUTO_STATUSES


def awaiting_human(status: S) -> bool:
    return status in WAITING_STATUSES


def after_readiness(review_number: int, status: ReadinessStatus, clarification_cycles_used: int,
                    max_cycles: int = 1) -> S:
    """One initial review; at most one clarification cycle; exactly one reassessment; then stop (never loop)."""
    if status == ReadinessStatus.READY:
        return S.TEST_PLAN_GENERATION
    if review_number <= 1 and clarification_cycles_used < max_cycles:
        return S.WAITING_FOR_CLARIFICATION
    return S.BLOCKED_REQUIREMENTS


def after_validation(gate: Gate, has_blocker: bool, retries_used: int, max_retries: int = 1) -> tuple[S, bool]:
    """-> (next status, whether a validation retry was consumed). A blocker never opens the approval gate."""
    if not has_blocker:
        return VALIDATION_OK[gate], False
    if gate in VALIDATION_RETRY and retries_used < max_retries:
        return VALIDATION_RETRY[gate], True
    return BLOCKED[gate], False


def after_decision(gate: Gate, decision: Decision, refinements_used: int, max_refinements: int = 1) -> tuple[S, bool]:
    """-> (next status, whether an AI refinement is consumed). Rejection => one refinement, then manual correction."""
    if decision == Decision.APPROVED:
        return ON_APPROVE[gate], False
    if gate in REFINE and refinements_used < max_refinements:
        return REFINE[gate], True
    return BLOCKED[gate], False
