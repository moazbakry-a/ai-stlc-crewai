"""Human approval service. Approvals are explicit UI actions persisted against the exact artifact version + hash."""
from __future__ import annotations

from ..database.store import StaleApprovalError, Store
from ..domain import models as m
from ..domain.enums import Decision, Gate
from ..flows import engine


class NotPendingError(Exception):
    pass


class ApprovalService:
    def __init__(self, store: Store):
        self.store = store

    @staticmethod
    def pending_ref(state: m.WorkflowState, gate: Gate) -> m.ArtifactRef | None:
        return {Gate.PHASE_1: state.plan, Gate.PHASE_2: state.design, Gate.PHASE_3_PRE_EXEC: state.automation,
                Gate.PHASE_3: state.outcome, Gate.PHASE_4: state.report}.get(gate)

    def pending_gate(self, state: m.WorkflowState) -> Gate | None:
        return engine.WAIT_GATE.get(state.status)

    def decide(self, gate: Gate, ref: m.ArtifactRef, decision: Decision, reviewer: str, comments: str = "") -> tuple[m.ApprovalRecord, bool]:
        state = self.store.get_workflow()
        if engine.WAIT_GATE.get(state.status) != gate:
            existing = self.store.get_approval(gate, ref.artifact_id, ref.version)
            if existing:                                              # idempotent replay of a stale rerun/double click
                return existing, False
            raise NotPendingError(f"Gate {gate.value} is not waiting for a decision (workflow is {state.status.value}).")
        expected = self.pending_ref(state, gate)
        if expected is None or (ref.artifact_id, ref.version, ref.content_hash) != (expected.artifact_id, expected.version, expected.content_hash):
            raise StaleApprovalError("The artifact on screen is not the version currently awaiting approval. Reload and review the current version.")
        if decision == Decision.REJECTED and not comments.strip():
            raise ValueError("Please add comments explaining what must change when rejecting.")
        rec, created = self.store.record_approval(gate, ref, decision, reviewer.strip() or "reviewer", comments.strip())
        if created:
            self.store.audit("APPROVAL_RECORDED", actor=rec.reviewer, gate=gate.value,
                             details={"approval": rec.approval_id, "decision": decision.value, "artifact": ref.artifact_id, "version": ref.version})
            verb = "approved" if decision == Decision.APPROVED else "sent back"
            self.store.activity("DECISION", "reviewer", f"{rec.reviewer} {verb} {ref.artifact_id} v{ref.version}"
                                + (f": {rec.comments[:120]}" if decision == Decision.REJECTED else ""),
                                gate=gate.value, decision=decision.value, artifact=ref.artifact_id, version=ref.version, reviewer=rec.reviewer)
        return rec, created
