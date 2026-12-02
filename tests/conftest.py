import sys
from pathlib import Path

import pytest

from stlc.config.settings import Settings
from stlc.domain.enums import Decision, Gate
from stlc.flows.context import Context
from stlc.flows.orchestrator import Orchestrator
from stlc.services.execution.runner import RestrictedRunner
from support.fake_gateway import FakeGateway

FAKE_PYTEST = str(Path(__file__).parent / "support" / "fake_pytest.py")


@pytest.fixture
def settings(tmp_path):
    data = tmp_path / "data"
    return Settings(data_dir=data, db_path=data / "t.sqlite3", web_base_url="http://localhost:3456", api_base_url="http://localhost:3456/api/v1",
                    env_label="LOCAL", runner_timeout_seconds=60, max_repair_cycles=2, flaky_verification_reruns=2, auth_env_vars=["STLC_TEST_PASSWORD"])


def build(settings, gateway=None, authorised=True, mode="direct"):
    gateway = gateway or FakeGateway()
    ctx = Context.build(settings, gateway=gateway, runner=RestrictedRunner(settings, command_prefix=[sys.executable, FAKE_PYTEST]), lazy_gateway=False)
    gateway.automation = ctx.automation
    cfg = ctx.project.get().model_copy(update={"authorized_to_test": authorised, "non_production_confirmed": authorised})
    ctx.project.save(cfg)
    return ctx, Orchestrator(ctx, mode=mode), gateway


@pytest.fixture
def make(settings):
    def _make(**kw):
        return build(settings, **kw)
    return _make


def add_requirements(ctx, n_reqs=2, acs=2):
    for i in range(n_reqs):
        ctx.requirements.add_manual(f"Requirement {i + 1}", "As a user I want something", "HIGH", "", [f"Given X{i}{j}, then Y{i}{j}" for j in range(acs)])


def start(ctx, orch, readiness_ok=True):
    add_requirements(ctx)
    orch.confirm_baseline("tester", True)
    return orch.advance()


def approve(orch, gate, reviewer="rev"):
    st = orch.state()
    ref = orch.ctx.approvals.pending_ref(st, gate)
    return orch.decide(gate, ref, Decision.APPROVED, reviewer, "ok")


def reject(orch, gate, comments="please change X"):
    st = orch.state()
    return orch.decide(gate, orch.ctx.approvals.pending_ref(st, gate), Decision.REJECTED, "rev", comments)


def run_to_execution_gate(ctx, orch):
    start(ctx, orch)
    approve(orch, Gate.PHASE_1)
    orch.advance()
    approve(orch, Gate.PHASE_2)
    return orch.advance()          # AUTOMATION approval gate


def execute_all(ctx, orch):
    run_to_execution_gate(ctx, orch)
    approve(orch, Gate.PHASE_3_PRE_EXEC)
    return orch.advance()
