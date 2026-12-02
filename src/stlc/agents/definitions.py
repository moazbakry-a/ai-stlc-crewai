"""Agent identities from agents.yaml + central LLM injection. CrewAI is imported lazily."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml

from ..config.settings import Settings
from ..domain.enums import AgentName

_KEY = {AgentName.QA_LEAD: "qa_lead", AgentName.TEST_DESIGN: "test_design", AgentName.AUTOMATION_ENGINEER: "automation_engineer",
        AgentName.EXECUTION: "execution"}


def configure_crewai_environment() -> None:
    """Keep the PoC fully local: no CrewAI telemetry/tracing upload (set before crewai is imported)."""
    for k, v in (("CREWAI_DISABLE_TELEMETRY", "true"), ("OTEL_SDK_DISABLED", "true"), ("CREWAI_TRACING_ENABLED", "false")):
        os.environ.setdefault(k, v)


@lru_cache(maxsize=1)
def load_agent_config() -> dict:
    return yaml.safe_load((Path(__file__).parent / "agents.yaml").read_text(encoding="utf-8"))


def agent_spec(name: AgentName) -> dict:
    cfg = load_agent_config()
    spec = dict(cfg[_KEY[name]])
    spec["instructions"] = list(spec.get("instructions", []))
    spec["allow_delegation"] = bool(cfg.get("defaults", {}).get("allow_delegation", False))
    return spec


def full_backstory(spec: dict) -> str:
    bullets = "\n".join(f"- {i}" for i in spec["instructions"])
    return f"{' '.join(spec['backstory'].split())}\n\nCore instructions:\n{bullets}"


def build_agent(name: AgentName, llm, settings: Settings, tools: list | None = None):
    configure_crewai_environment()
    from crewai import Agent
    spec = agent_spec(name)
    return Agent(role=" ".join(spec["role"].split()), goal=" ".join(spec["goal"].split()), backstory=full_backstory(spec), llm=llm,
                 tools=tools or [], allow_delegation=False, max_iter=int(spec["max_iter"]), max_rpm=settings.llm_max_rpm,
                 max_execution_time=settings.llm_timeout_seconds * 3, verbose=False)
