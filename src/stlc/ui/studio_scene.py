"""What the dashboard's live studio shows, derived only from persisted facts: the workflow state, the running job and the
activity feed. No Streamlit here, so every rule is unit-testable; the animation layer (studio/index.html) only draws it.

Each AI agent gets a *mode* that says where it stands and what it does:
  work      at its desk, calling the model (only while a background job runs)
  coffee    waiting for the AI provider (overloaded / rate-limited) at the coffee machine
  validate  at the validation desk (deterministic checks, not AI)
  await     in your office, holding its draft, waiting for your decision at a gate
  lab       in the test lab while scripts run (Automation Engineer)
  ready     its step is next but nothing runs: someone must press "Run next steps"
  blocked   stopped by a blocker that needs a human
  failed    stopped by a technical error (quota, key, network...)
  done      its approved work is on the shelf
  idle      not its turn yet
"""
from __future__ import annotations

from datetime import datetime, timezone

from ..domain import models as m
from ..domain.enums import Gate, TestOutcome, ExecutionHealth, WorkflowStatus as S
from ..flows import engine

AGENTS = ("qa_lead", "test_design", "automation_engineer", "execution")
NAMES = {"qa_lead": "QA Lead", "test_design": "Test Designer", "automation_engineer": "Automation Engineer",
         "execution": "Execution Analyst", "reviewer": "You", "validation": "Validation desk", "lab": "Test lab", "system": "System"}
ROLES = {"qa_lead": "Checks requirements, writes the plan and the closure report",
         "test_design": "Turns the approved plan into test cases",
         "automation_engineer": "Inspects the live app, writes and repairs Playwright scripts",
         "execution": "Reads run results and classifies unclear failures"}
# created_by values in the artifacts table -> studio character
CREATOR = {"qa_lead": "qa_lead", "test_design": "test_design", "automation_engineer": "automation_engineer",
           "execution_agent": "execution", "execution": "execution"}
PHASES = ["Requirements", "Plan", "Design", "Automation", "Execution", "Report"]
PAGE_OF_GATE = {Gate.BASELINE: "Requirements", Gate.PHASE_1: "Test Plan", Gate.PHASE_2: "Test Design",
                Gate.PHASE_3_PRE_EXEC: "Automation & Execution", Gate.PHASE_3: "Automation & Execution",
                Gate.PHASE_4: "Reports & Traceability"}
GATE_OWNER = {Gate.PHASE_1: "qa_lead", Gate.PHASE_2: "test_design", Gate.PHASE_3_PRE_EXEC: "automation_engineer",
              Gate.PHASE_3: "execution", Gate.PHASE_4: "qa_lead"}

# status -> (phase index, owner, mode, what the owner says)
_SCENE: dict[S, tuple[int, str | None, str, str]] = {
    S.REQUIREMENTS_INTAKE: (0, None, "idle", ""),
    S.REQUIREMENTS_READINESS: (0, "qa_lead", "work", "Checking requirements readiness"),
    S.WAITING_FOR_CLARIFICATION: (0, "qa_lead", "await", "I have questions about the requirements"),
    S.REQUIREMENTS_REASSESSMENT: (0, "qa_lead", "work", "Re-checking with your answers"),
    S.BLOCKED_REQUIREMENTS: (0, "qa_lead", "blocked", "Requirements are blocked"),
    S.TEST_PLAN_GENERATION: (1, "qa_lead", "work", "Writing the test plan"),
    S.TEST_PLAN_VALIDATION: (1, "qa_lead", "validate", "Plan at the validation desk"),
    S.TEST_PLAN_REFINEMENT: (1, "qa_lead", "work", "Revising the test plan"),
    S.WAITING_FOR_PHASE_1_APPROVAL: (1, "qa_lead", "await", "Waiting for your review"),
    S.BLOCKED_PHASE_1: (1, "qa_lead", "blocked", "Plan blocked: needs your retry"),
    S.TEST_DESIGN: (2, "test_design", "work", "Designing test cases"),
    S.TEST_DESIGN_VALIDATION: (2, "test_design", "validate", "Cases at the validation desk"),
    S.TEST_DESIGN_REFINEMENT: (2, "test_design", "work", "Revising test cases"),
    S.WAITING_FOR_PHASE_2_APPROVAL: (2, "test_design", "await", "Waiting for your review"),
    S.BLOCKED_PHASE_2: (2, "test_design", "blocked", "Design blocked: needs your retry"),
    S.AUTOMATION_GENERATION: (3, "automation_engineer", "work", "Writing automation scripts"),
    S.AUTOMATION_STATIC_VALIDATION: (3, "automation_engineer", "validate", "Scripts at the validation desk"),
    S.WAITING_FOR_AUTOMATION_EXECUTION_APPROVAL: (3, "automation_engineer", "await", "May I run the scripts?"),
    S.BLOCKED_AUTOMATION: (3, "automation_engineer", "blocked", "Scripts blocked: needs your fix"),
    S.EXECUTION_AND_BOUNDED_SELF_HEALING: (4, "automation_engineer", "lab", "Running the tests"),
    S.EXECUTION_RESULT_VALIDATION: (4, "execution", "validate", "Results at the validation desk"),
    S.WAITING_FOR_PHASE_3_APPROVAL: (4, "execution", "await", "Waiting for your review"),
    S.BLOCKED_PHASE_3: (4, "execution", "blocked", "Results blocked: needs your retry"),
    S.CLOSURE_REPORT_GENERATION: (5, "qa_lead", "work", "Writing the closure report"),
    S.CLOSURE_REPORT_VALIDATION: (5, "qa_lead", "validate", "Report at the validation desk"),
    S.CLOSURE_REFINEMENT: (5, "qa_lead", "work", "Revising the closure report"),
    S.WAITING_FOR_PHASE_4_APPROVAL: (5, "qa_lead", "await", "Waiting for your final approval"),
    S.BLOCKED_PHASE_4: (5, "qa_lead", "blocked", "Report blocked: needs your retry"),
    S.COMPLETED: (6, None, "done", ""),
}
_AGENT_KINDS = {"AGENT_START", "AGENT_DONE", "AGENT_FAILED", "AGENT_RETRY_WAIT", "AGENT_SENT_BACK"}
RETRY_WAIT_FRESH = 180          # a provider wait is at most ~75 s; an older one means the job moved on without a newer event


def phase_of(state: m.WorkflowState) -> int:
    status = state.failed_from if state.status == S.FAILED and state.failed_from else state.status
    return _SCENE.get(status, (0,))[0]


def doc_label(state: m.WorkflowState, status: S) -> str:
    """The document an agent carries in a given status, e.g. 'PLAN v2'."""
    def v(prefix: str, ref: m.ArtifactRef | None) -> str:
        return f"{prefix} v{ref.version}" if ref else prefix
    p = phase_of(state.model_copy(update={"status": status, "failed_from": None}))
    if status == S.WAITING_FOR_CLARIFICATION:
        return "QUESTIONS"
    return [v("REQ", state.baseline), v("PLAN", state.plan), v("CASES", state.design), v("SCRIPTS", state.automation),
            v("RESULTS", state.outcome), v("REPORT", state.report), ""][p]


def _latest(events: list[dict], agent: str, kinds: set[str]) -> dict | None:
    for e in reversed(events):
        if e["agent"] == agent and e["kind"] in kinds:
            return e
    return None


def _gate_card(state: m.WorkflowState, busy: bool, owner: str | None) -> dict | None:
    status = state.status
    gate = engine.WAIT_GATE.get(status)
    if gate is not None:
        return {"agent": owner, "doc": doc_label(state, status), "page": PAGE_OF_GATE[gate], "action": "review",
                "text": f"{NAMES[owner or 'system']} is waiting for your decision on {doc_label(state, status)}"}
    if status == S.WAITING_FOR_CLARIFICATION:
        return {"agent": "qa_lead", "doc": "QUESTIONS", "page": "Requirements", "action": "review",
                "text": "The QA Lead has questions about the requirements"}
    if status == S.REQUIREMENTS_INTAKE:
        return {"agent": None, "doc": "", "page": "Requirements", "action": "review",
                "text": "Add requirements and confirm a baseline to start the cycle"}
    if status == S.FAILED:
        return {"agent": owner, "doc": "", "page": "Dashboard", "action": "resume" if not busy else "",
                "text": "A technical problem stopped the work: " + (state.last_error or "see the dashboard")[:140]}
    if status in engine.STOPPED_STATUSES and status != S.COMPLETED:
        gate = next((g for g, b in engine.BLOCKED.items() if b == status), Gate.BASELINE)
        return {"agent": owner, "doc": "", "page": PAGE_OF_GATE[gate], "action": "review",
                "text": (state.message or "Blocked: needs a human decision")[:160]}
    if engine.is_auto(status) and not busy:
        return {"agent": owner, "doc": "", "page": "Dashboard", "action": "run", "text": "The next step is ready: press Run next steps"}
    return None


def _age_seconds(ts: str, now: datetime) -> float:
    try:
        t = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return (now - (t if t.tzinfo else t.replace(tzinfo=timezone.utc))).total_seconds()
    except ValueError:
        return 0.0


def build_scene(state: m.WorkflowState, *, busy: bool, events: list[dict], session: dict, facts: dict | None = None,
                model: str = "", now: datetime | None = None) -> dict:
    """-> a JSON-able description of the studio. `facts` (optional) holds numbers read from artifacts: see collect_facts()."""
    facts = facts or {}
    now = now or datetime.now(timezone.utc)
    status = state.status
    eff = state.failed_from if status == S.FAILED and state.failed_from else status
    phase, owner, mode, say = _SCENE.get(eff, (0, None, "idle", ""))
    if status == S.FAILED:
        mode, say = "failed", "Technical problem: " + (state.last_error or "unknown error")[:70]
    elif mode in ("work", "validate", "lab") and not busy:
        mode, say = "ready", "Ready: press Run next steps"
    approved = set(facts.get("approved_by", []))
    agents: dict[str, dict] = {}
    for a in AGENTS:
        if status == S.COMPLETED:
            agents[a] = {"mode": "done", "say": "", "doc": ""}
        elif a == owner:
            agents[a] = {"mode": mode, "say": say, "doc": doc_label(state, eff) if mode in ("await", "validate") else ""}
        else:
            agents[a] = {"mode": "done" if a in approved else "idle", "say": "", "doc": ""}
    if busy:
        # finer detail from the live feed: who is calling the model right now, who waits for the provider, what the browser does
        for a in AGENTS:
            last = _latest(events, a, _AGENT_KINDS)
            if last is None:
                continue
            if last["kind"] == "AGENT_RETRY_WAIT" and _age_seconds(last["ts"], now) < RETRY_WAIT_FRESH:
                agents[a].update(mode="coffee", say="AI model busy: short coffee break")
            elif last["kind"] in ("AGENT_START", "AGENT_SENT_BACK"):
                agents[a].update(mode="work", say=last["text"] if last["kind"] == "AGENT_START" else "Fixing my draft")
                if a == "automation_engineer":
                    seen = _latest(events, a, {"BROWSER", "DISCOVERY"})
                    if seen is not None and seen["id"] > last["id"]:
                        agents[a]["say"] = seen["text"]
    lab_running = False
    lab_tiles: dict[str, str] = dict(facts.get("final_results", {}))
    lab_last = next((e for e in reversed(events) if e["kind"] in ("LAB_RUN", "LAB_RESULT")), None)
    if lab_last is not None and status == S.EXECUTION_AND_BOUNDED_SELF_HEALING:
        if lab_last["kind"] == "LAB_RUN" and busy:
            lab_running = True
            lab_tiles.update({t: "RUNNING" for t in lab_last["details"].get("tests", [])})
        elif lab_last["kind"] == "LAB_RESULT":
            lab_tiles.update(lab_last["details"].get("results", {}))
    gate = _gate_card(state, busy, owner)
    phases = []
    for i, _ in enumerate(PHASES):
        if status == S.COMPLETED or i < phase:
            phases.append("done")
        elif i == phase:
            phases.append("blocked" if status in engine.STOPPED_STATUSES else ("await" if engine.awaiting_human(status) else "current"))
        else:
            phases.append("todo")
    if gate and gate.get("action") == "review" and gate.get("agent"):
        headline = gate["text"]
    elif owner and agents[owner]["say"] and status != S.COMPLETED:
        headline = f"{NAMES[owner]}: {agents[owner]['say']}"
    elif status == S.COMPLETED:
        headline = "Cycle complete: the closure report is approved"
    else:
        headline = gate["text"] if gate else status.value.replace("_", " ").capitalize()
    return {
        "session": {"id": session.get("id", 0), "name": session.get("name", "")},
        "status": status.value, "busy": busy, "phase": phase, "phases": phases, "phase_names": PHASES,
        "agents": agents, "names": {a: NAMES[a] for a in AGENTS}, "roles": ROLES,
        "gate": gate, "headline": headline,
        "shelf": facts.get("shelf", []),
        "lab": {"running": lab_running, "tiles": [{"id": k, "s": v} for k, v in sorted(lab_tiles.items())]},
        "kpis": facts.get("kpis", {}),
        "model": model,
        "events": [{"id": e["id"], "t": e["ts"][11:19], "kind": e["kind"], "agent": e["agent"], "text": e["text"],
                    "d": e["details"]} for e in events],
    }


def collect_facts(store, state: m.WorkflowState) -> dict:
    """Numbers and approved items read from stored artifacts (cheap: a handful of loads, cached by version)."""
    shelf, approved_by = [], []
    if state.baseline:
        shelf.append({"label": f"REQ v{state.baseline.version}", "kind": "req"})
    for kind, prefix, ref, gate, who in (("plan", "PLAN", state.plan, Gate.PHASE_1, "qa_lead"),
                                         ("design", "CASES", state.design, Gate.PHASE_2, "test_design"),
                                         ("scripts", "SCRIPTS", state.approved_automation, Gate.PHASE_3_PRE_EXEC, "automation_engineer"),
                                         ("outcome", "RESULTS", state.outcome, Gate.PHASE_3, "execution"),
                                         ("report", "REPORT", state.report, Gate.PHASE_4, "qa_lead")):
        if ref is not None and store.is_approved(gate, ref):
            shelf.append({"label": f"{prefix} v{ref.version}", "kind": kind})
            if who != "qa_lead" or kind == "plan":
                approved_by.append(who)
    kpis: dict[str, str] = {}
    final: dict[str, str] = {}
    design = _load(store, state.design)
    if design is not None:
        kpis["cases"] = str(len(design.test_cases))
    pkg = _load(store, state.automation)
    if pkg is not None:
        kpis["scripts"] = str(sum(len(r.functions) for r in pkg.records))
    outcome = _load(store, state.outcome)
    if outcome is not None:
        t = outcome.totals
        kpis["passed"] = f"{t.passed}/{t.executed}" if t.executed else "0"
        kpis["repairs"] = str(len({h.repair_request_id for h in outcome.repair_history}))
        kpis["defects"] = str(sum(1 for r in outcome.final_results
                                  if r.status == TestOutcome.FAILED and r.execution_health == ExecutionHealth.OK))
        final = {r.test_case_id: r.status.value for r in outcome.final_results}
    return {"shelf": shelf, "approved_by": approved_by, "kpis": kpis, "final_results": final}


_CACHE: dict[tuple[str, int, str], object] = {}


def _load(store, ref: m.ArtifactRef | None):
    if ref is None:
        return None
    key = (ref.artifact_id, ref.version, str(store.path))
    if key not in _CACHE:
        if len(_CACHE) > 64:
            _CACHE.clear()
        try:
            _CACHE[key] = store.load(ref)
        except Exception:       # noqa: BLE001 - a missing artifact must never break the dashboard
            return None
    return _CACHE[key]
