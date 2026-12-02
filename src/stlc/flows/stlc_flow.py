"""CrewAI Flow orchestrator.

The Flow owns phase sequencing and conditional routing: on every kickoff it reads the PERSISTED status from SQLite, routes with
@router, and executes exactly ONE deterministic transition in the matching @listen method. Human approval gates are durable
statuses (the Flow simply finds nothing to run), so Streamlit never blocks and no LLM ever decides an approval.
The application database - not CrewAI's @persist store - is the source of truth.
"""
from __future__ import annotations

from pydantic import BaseModel

from crewai.flow.flow import Flow, listen, router, start     # verified against CrewAI 1.15 docs (Flow, listen, router, start)

from ..domain.enums import WorkflowStatus as S
from . import engine


class STLCFlowState(BaseModel):
    status: str = ""
    handled: str = ""


class STLCFlow(Flow[STLCFlowState]):
    phase_steps = None    # PhaseSteps instance, injected by the orchestrator: flow = STLCFlow(); flow.phase_steps = PhaseSteps(ctx)

    @start()
    def read_persisted_status(self):
        self.state.status = self.phase_steps.ctx.store.get_workflow().status.value
        return self.state.status

    @router(read_persisted_status)
    def route_by_status(self):
        status = S(self.state.status)
        return status.value if engine.is_auto(status) else "IDLE"        # waiting/blocked/completed: nothing to do

    def _run(self, status: S) -> str:
        self.state.handled = self.phase_steps.step(status).status.value
        return self.state.handled

    @listen("REQUIREMENTS_READINESS")
    def requirements_readiness(self): return self._run(S.REQUIREMENTS_READINESS)

    @listen("REQUIREMENTS_REASSESSMENT")
    def requirements_reassessment(self): return self._run(S.REQUIREMENTS_REASSESSMENT)

    @listen("TEST_PLAN_GENERATION")
    def test_plan_generation(self): return self._run(S.TEST_PLAN_GENERATION)

    @listen("TEST_PLAN_REFINEMENT")
    def test_plan_refinement(self): return self._run(S.TEST_PLAN_REFINEMENT)

    @listen("TEST_PLAN_VALIDATION")
    def test_plan_validation(self): return self._run(S.TEST_PLAN_VALIDATION)

    @listen("TEST_DESIGN")
    def test_design(self): return self._run(S.TEST_DESIGN)

    @listen("TEST_DESIGN_REFINEMENT")
    def test_design_refinement(self): return self._run(S.TEST_DESIGN_REFINEMENT)

    @listen("TEST_DESIGN_VALIDATION")
    def test_design_validation(self): return self._run(S.TEST_DESIGN_VALIDATION)

    @listen("AUTOMATION_GENERATION")
    def automation_generation(self): return self._run(S.AUTOMATION_GENERATION)

    @listen("AUTOMATION_STATIC_VALIDATION")
    def automation_static_validation(self): return self._run(S.AUTOMATION_STATIC_VALIDATION)

    @listen("EXECUTION_AND_BOUNDED_SELF_HEALING")
    def execution_and_self_healing(self): return self._run(S.EXECUTION_AND_BOUNDED_SELF_HEALING)

    @listen("EXECUTION_RESULT_VALIDATION")
    def execution_result_validation(self): return self._run(S.EXECUTION_RESULT_VALIDATION)

    @listen("CLOSURE_REPORT_GENERATION")
    def closure_report_generation(self): return self._run(S.CLOSURE_REPORT_GENERATION)

    @listen("CLOSURE_REFINEMENT")
    def closure_refinement(self): return self._run(S.CLOSURE_REFINEMENT)

    @listen("CLOSURE_REPORT_VALIDATION")
    def closure_report_validation(self): return self._run(S.CLOSURE_REPORT_VALIDATION)
