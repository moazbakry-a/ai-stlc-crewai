"""The live agent studio on the dashboard: a bidirectional Streamlit component written in plain HTML/JS (no build step).

Python sends a *scene* (studio_scene.build_scene) every couple of seconds; the page keeps its animation state between updates
and plays every new activity event as a short story. Clicks come back as {"action": ..., "n": <nonce>}.
"""
from __future__ import annotations

from pathlib import Path

import streamlit.components.v1 as components

from .studio_scene import AGENTS, CREATOR, NAMES, ROLES, build_scene, collect_facts

_COMPONENT = components.declare_component("stlc_agent_studio", path=str(Path(__file__).parent / "studio"))


def scene_for(orch) -> dict:
    store, state = orch.ctx.store, orch.state()
    s = orch.ctx.settings
    model = f"{s.llm_provider} · {s.llm_model}" if s.llm_model else "AI model not configured"
    return build_scene(state, busy=bool(store.running_job()), events=store.activity_events(80), session=store.current_session(),
                       facts=collect_facts(store, state), model=model)


def studio(scene: dict, key: str = "agent_studio"):
    return _COMPONENT(scene=scene, key=key, default=None)


def agent_history(store, agent: str, limit: int = 40) -> list[dict]:
    """This agent's own recent activity in the open session, newest first."""
    return [e for e in reversed(store.activity_events(400)) if e["agent"] == agent][:limit]


def agent_outputs(store, agent: str) -> list:
    """Artifacts this agent produced (all versions), newest first."""
    return [a for a in reversed(store.list_artifacts()) if CREATOR.get(a.created_by) == agent]


__all__ = ["AGENTS", "NAMES", "ROLES", "scene_for", "studio", "agent_history", "agent_outputs"]
