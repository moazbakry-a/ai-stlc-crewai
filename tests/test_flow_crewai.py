"""Needs the real `crewai` package (skipped automatically when it is not installed): proves the Flow path == the direct path."""
import pytest

pytest.importorskip("crewai")

from conftest import approve, start                                  # noqa: E402
from stlc.domain.enums import Gate, WorkflowStatus as S               # noqa: E402


def test_flow_routes_every_phase_like_the_direct_steps(make):
    ctx, orch, gw = make(mode="flow")
    assert start(ctx, orch).status == S.WAITING_FOR_PHASE_1_APPROVAL
    approve(orch, Gate.PHASE_1)
    assert orch.advance().status == S.WAITING_FOR_PHASE_2_APPROVAL
    approve(orch, Gate.PHASE_2)
    assert orch.advance().status == S.WAITING_FOR_AUTOMATION_EXECUTION_APPROVAL


def test_flow_does_nothing_at_a_human_gate(make):
    ctx, orch, gw = make(mode="flow")
    start(ctx, orch)
    before = len(gw.calls)
    orch._flow_step()
    assert len(gw.calls) == before and orch.state().status == S.WAITING_FOR_PHASE_1_APPROVAL


@pytest.mark.integration
def test_real_llm_smoke():
    pytest.skip("Run manually with a real LLM_API_KEY: stlc doctor --live")
