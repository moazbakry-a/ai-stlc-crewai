"""Wiring of services shared by the steps, orchestrator, CLI and UI."""
from __future__ import annotations

from dataclasses import dataclass

from ..config.logs import configure_logging
from ..config.settings import Settings
from ..database.store import Store
from ..services.approvals import ApprovalService
from ..services.automation.package import AutomationService
from ..services.execution.runner import RestrictedRunner
from ..services.project import ProjectService
from ..services.reporting.closure import ClosureService
from ..services.requirements import RequirementsService


@dataclass
class Context:
    settings: Settings
    store: Store
    gateway: object | None
    runner: RestrictedRunner
    project: ProjectService
    requirements: RequirementsService
    automation: AutomationService
    closure: ClosureService
    approvals: ApprovalService

    @classmethod
    def build(cls, settings: Settings, gateway=None, runner: RestrictedRunner | None = None, store: Store | None = None, lazy_gateway: bool = True) -> "Context":
        settings.ensure_dirs()
        configure_logging(settings)
        store = store or Store(settings.db_path)
        store.init()
        automation = AutomationService(store, settings)
        if gateway is None and lazy_gateway:
            from ..agents.gateway import CrewAIGateway      # no crewai import happens until the first AI call
            gateway = CrewAIGateway(settings, store)
        return cls(settings, store, gateway, runner or RestrictedRunner(settings), ProjectService(store, settings),
                   RequirementsService(store), automation, ClosureService(store), ApprovalService(store))
