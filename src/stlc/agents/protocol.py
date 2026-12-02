"""The ONLY surface through which application code talks to AI agents. Real implementation: CrewAIGateway.
Tests inject a fake gateway, so Flow/state-machine tests need neither an API key nor the internet."""
from __future__ import annotations

from typing import Protocol

from ..domain import models as m


class AgentError(Exception):
    """An agent call failed (quota, malformed output after the bounded retry, missing configuration...)."""


class AgentGateway(Protocol):
    # QA Lead
    def assess_readiness(self, baseline: m.RequirementsBaseline, cfg: m.ProjectConfig, review_number: int,
                         clarification_response: str = "") -> m.RequirementsReadinessReport: ...
    def create_test_plan(self, baseline: m.RequirementsBaseline, readiness: m.RequirementsReadinessReport, cfg: m.ProjectConfig,
                         feedback: str = "", previous: m.TestPlan | None = None) -> m.TestPlan: ...
    def triage_feedback(self, gate: str, artifact_summary: str, comments: str) -> m.ChangeRequestAssessment: ...
    def review_phase_quality(self, phase: str, artifact_json: str, validation: m.ValidationResult) -> m.QAPhaseAssessment: ...
    def create_closure_narrative(self, facts_json: str, criteria: list[m.ExitCriterionAssessment], feedback: str = "") -> m.QANarrative: ...
    # Test Design
    def design_tests(self, baseline: m.RequirementsBaseline, plan: m.TestPlan, cfg: m.ProjectConfig, feedback: str = "",
                     previous: m.TestDesignPackage | None = None) -> m.TestDesignPackage: ...
    # Senior Automation Engineer
    def create_automation(self, design: m.TestDesignPackage, candidate_ids: list[str], cfg: m.ProjectConfig,
                          feedback: str = "", grounding: str = "", browser=None) -> m.AutomationDraft: ...
    # `browser`: an open services.automation.browser_session.BrowserSession (read-only, same-domain) or None
    def repair(self, request: m.RepairRequest) -> m.AutomationRepairDraft: ...
    # Execution Agent (only asked about results the deterministic classifier could not decide)
    def classify_unknowns(self, items: list[dict]) -> m.ClassificationProposals: ...
