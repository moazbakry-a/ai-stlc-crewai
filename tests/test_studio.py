"""The dashboard's live studio: the activity feed the workflow records, the scene built from it, and the page that draws it."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import execute_all, start
from stlc.agents import gateway as G
from stlc.agents.protocol import AgentError
from stlc.database.store import Store
from stlc.domain import models as m
from stlc.domain.enums import WorkflowStatus as S
from stlc.flows import engine
from stlc.flows.steps import browser_activity_text
from stlc.ui.studio_scene import AGENTS, build_scene, collect_facts, doc_label
from support.fake_gateway import FakeGateway

STUDIO_HTML = Path(__file__).parents[1] / "src" / "stlc" / "ui" / "studio" / "index.html"
MODES = {"work", "coffee", "validate", "await", "lab", "ready", "blocked", "failed", "done", "idle"}


def ref(i, v=1):
    return m.ArtifactRef(artifact_id=i, version=v, content_hash="0" * 64)


def ev(i, kind, agent, text="", ts=None, **d):
    return {"id": i, "ts": ts or datetime.now(timezone.utc).isoformat(timespec="seconds"), "agent": agent, "kind": kind, "text": text, "details": d}


# ------------------------------------------------------------------------------------------------ activity recorded by the real flow
def test_the_workflow_records_who_did_what(make):
    gw = FakeGateway(behaviors={0: "pass", 1: "assert_fail", 2: "script_error", 3: "flaky"})
    ctx, orch, gw = make(gateway=gw)
    st = execute_all(ctx, orch)
    assert st.status == S.WAITING_FOR_PHASE_3_APPROVAL
    events = ctx.store.activity_events(500)
    kinds = [e["kind"] for e in events]
    for k in ("DECISION", "ARTIFACT", "VALIDATION", "LAB_RUN", "LAB_RESULT", "REPAIR"):
        assert k in kinds, k
    decisions = [(e["details"]["gate"], e["details"]["decision"]) for e in events if e["kind"] == "DECISION"]
    assert decisions[:4] == [("BASELINE", "APPROVED"), ("PHASE_1", "APPROVED"), ("PHASE_2", "APPROVED"), ("PHASE_3_PRE_EXEC", "APPROVED")]
    passed = [e["details"]["gate"] for e in events if e["kind"] == "VALIDATION" and e["details"]["result"] == "passed"]
    assert passed[:3] == ["PHASE_1", "PHASE_2", "PHASE_3_PRE_EXEC"] and "PHASE_3" in passed
    runs = [e for e in events if e["kind"] == "LAB_RUN"]
    assert runs[0]["details"]["purpose"] == "INITIAL" and sorted(runs[0]["details"]["tests"]) == ["TC-001", "TC-002", "TC-003", "TC-004"]
    assert any(e["details"]["purpose"] == "POST_REPAIR" for e in runs)
    first_result = next(e for e in events if e["kind"] == "LAB_RESULT")
    assert first_result["details"]["results"]["TC-001"] == "PASSED"
    repairs = [e for e in events if e["kind"] == "REPAIR"]
    assert {t for e in repairs for t in e["details"]["tests"]} == {"TC-003", "TC-004"}
    creators = {e["details"]["type"]: e["agent"] for e in events if e["kind"] == "ARTIFACT"}
    assert creators["TEST_PLAN"] == "qa_lead" and creators["TEST_DESIGN"] == "test_design"
    # and the scene built from it shows the execution analyst waiting in your office with the results
    scene = build_scene(st, busy=False, events=events[-80:], session=ctx.store.current_session(), facts=collect_facts(ctx.store, st))
    assert scene["agents"]["execution"] == {"mode": "await", "say": "Waiting for your review", "doc": f"RESULTS v{st.outcome.version}"}
    assert scene["gate"]["page"] == "Automation & Execution" and scene["gate"]["action"] == "review"
    assert scene["kpis"]["cases"] == "4" and scene["kpis"]["passed"] == "3/4" and scene["kpis"]["defects"] == "1"
    assert [s["label"].split()[0] for s in scene["shelf"]] == ["REQ", "PLAN", "CASES", "SCRIPTS"]
    assert {t["id"]: t["s"] for t in scene["lab"]["tiles"]}["TC-002"] == "FAILED"
    json.dumps(scene)


def test_activity_belongs_to_the_open_session(make):
    ctx, orch, _ = make()
    start(ctx, orch)
    assert ctx.store.activity_events()
    orch.start_new_session("rev", "Next sprint")
    assert ctx.store.activity_events() == []
    ctx.store.activity("BROWSER", "automation_engineer", "Opening /projects", path="/projects")
    assert [e["text"] for e in ctx.store.activity_events()] == ["Opening /projects"]


def test_activity_never_breaks_the_workflow(tmp_path):
    store = Store(tmp_path / "x.sqlite3")                    # not initialised: no tables at all
    store.activity("AGENT_START", "qa_lead", "Writing the test plan")       # swallowed, no exception


def test_browser_activity_lines_are_short_and_path_only():
    assert browser_activity_text({"cmd": "find", "url": "http://localhost:3456/projects?x=1", "error": ""}) == "Checking locators on /projects"
    assert browser_activity_text({"cmd": "navigate", "url": "", "args": {"path": "/tasks/1"}, "error": ""}) == "Opening /tasks/1"
    assert browser_activity_text({"cmd": "find", "url": "", "error": "the browser did not answer in time"}).startswith("Browser: ")


# ------------------------------------------------------------------------------------------------ the gateway's own events
class _Out:
    def __init__(self, model):
        self.pydantic = model


class _FakeTask:
    def __init__(self, **kw):
        self.kw = kw


def _fake_crew(drafts, fail_first=None):
    """A stand-in for crewai.Crew: runs the real guardrail over scripted drafts, like CrewAI's bounded retry."""
    class Crew:
        calls = 0

        def __init__(self, agents, tasks, **_):
            self.task = tasks[0]

        def kickoff(self, inputs):
            Crew.calls += 1
            if fail_first and Crew.calls == 1:
                raise RuntimeError(fail_first)
            guard = self.task.kw["guardrail"]
            for d in drafts:
                ok, out = guard(_Out(d))
                if ok:
                    return out
            raise RuntimeError("Task failed guardrail validation after 1 retries")
    return Crew


@pytest.fixture
def gateway(settings, monkeypatch):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    store = Store(settings.db_path)
    store.init()
    gw = G.CrewAIGateway(settings, store)
    monkeypatch.setattr(gw, "_agent", lambda name, extra=None: object())
    monkeypatch.setattr(G, "TRANSIENT_WAITS", (0, 0))
    import crewai
    monkeypatch.setattr(crewai, "Task", _FakeTask)
    return gw, store, crewai, monkeypatch


def test_gateway_reports_start_sent_back_and_done(gateway):
    gw, store, crewai, mp = gateway
    bad, good = m.ClassificationProposals(proposals=[]), m.ClassificationProposals(proposals=[])
    seen = []
    mp.setattr(crewai, "Crew", _fake_crew([bad, good]))
    out = gw._run("inspect_and_classify_results", {"results": []}, lambda d: [] if seen else seen.append(1) or ["quote verbatim evidence"])
    assert out is good
    kinds = [(e["kind"], e["agent"]) for e in store.activity_events()]
    assert kinds == [("AGENT_START", "execution"), ("AGENT_SENT_BACK", "execution"), ("AGENT_DONE", "execution")]
    start_ev = store.activity_events()[0]
    assert start_ev["text"] == "Classifying unclear results" and start_ev["details"] == {"task": "inspect_and_classify_results", "item": "RESULTS", "source": "lab"}
    assert "quote verbatim evidence" in store.activity_events()[1]["text"]


def test_gateway_reports_waiting_for_the_model_and_failures(gateway):
    gw, store, crewai, mp = gateway
    mp.setattr(crewai, "Crew", _fake_crew([m.ClassificationProposals(proposals=[])], fail_first="503 UNAVAILABLE: high demand"))
    gw._run("inspect_and_classify_results", {"results": []}, lambda d: [])
    assert [e["kind"] for e in store.activity_events()] == ["AGENT_START", "AGENT_RETRY_WAIT", "AGENT_DONE"]
    mp.setattr(crewai, "Crew", _fake_crew([m.ClassificationProposals(proposals=[])], fail_first="401 API key not valid"))
    with pytest.raises(AgentError):
        gw._run("inspect_and_classify_results", {"results": []}, lambda d: [])
    assert store.activity_events()[-1]["kind"] == "AGENT_FAILED"


# ------------------------------------------------------------------------------------------------ scene rules
@pytest.mark.parametrize("status", list(S))
def test_every_status_has_a_scene(status):
    st = m.WorkflowState(status=status, baseline=ref("BL-001"), plan=ref("TP-001"), design=ref("TD-001"), automation=ref("AUT-001"),
                         outcome=ref("EXO-001"), report=ref("RPT-001"), failed_from=S.TEST_DESIGN if status == S.FAILED else None,
                         last_error="quota exceeded")
    for busy in (False, True):
        scene = build_scene(st, busy=busy, events=[], session={"id": 1, "name": "s"})
        assert set(scene["agents"]) == set(AGENTS) and all(a["mode"] in MODES for a in scene["agents"].values())
        assert len(scene["phases"]) == 6
        json.dumps(scene)
    if status in engine.WAIT_GATE:
        owner = [a for a, v in scene["agents"].items() if v["mode"] == "await"]
        assert len(owner) == 1 and scene["gate"]["action"] == "review" and scene["gate"]["agent"] == owner[0]
        assert scene["agents"][owner[0]]["doc"] == doc_label(st, status)


def test_scene_paused_failed_and_completed():
    paused = build_scene(m.WorkflowState(status=S.TEST_DESIGN), busy=False, events=[], session={})
    assert paused["agents"]["test_design"]["mode"] == "ready" and paused["gate"]["action"] == "run"
    running = build_scene(m.WorkflowState(status=S.TEST_DESIGN), busy=True, events=[], session={})
    assert running["agents"]["test_design"]["mode"] == "work" and running["gate"] is None
    failed = build_scene(m.WorkflowState(status=S.FAILED, failed_from=S.AUTOMATION_GENERATION, last_error="429 quota"), busy=False, events=[], session={})
    assert failed["agents"]["automation_engineer"]["mode"] == "failed" and failed["gate"]["action"] == "resume"
    done = build_scene(m.WorkflowState(status=S.COMPLETED), busy=False, events=[], session={})
    assert {a["mode"] for a in done["agents"].values()} == {"done"} and set(done["phases"]) == {"done"}
    intake = build_scene(m.WorkflowState(), busy=False, events=[], session={})
    assert intake["gate"]["page"] == "Requirements" and {a["mode"] for a in intake["agents"].values()} == {"idle"}


def test_scene_uses_the_live_feed_while_a_job_runs():
    st = m.WorkflowState(status=S.AUTOMATION_GENERATION)
    events = [ev(1, "AGENT_START", "automation_engineer", "Writing automation scripts"),
              ev(2, "BROWSER", "automation_engineer", "Checking locators on /projects")]
    assert build_scene(st, busy=True, events=events, session={})["agents"]["automation_engineer"]["say"] == "Checking locators on /projects"
    events.append(ev(3, "AGENT_RETRY_WAIT", "automation_engineer", "Waiting for the AI model"))
    assert build_scene(st, busy=True, events=events, session={})["agents"]["automation_engineer"]["mode"] == "coffee"
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(timespec="seconds")
    events[-1] = ev(3, "AGENT_RETRY_WAIT", "automation_engineer", "Waiting for the AI model", ts=old)
    assert build_scene(st, busy=True, events=events, session={})["agents"]["automation_engineer"]["mode"] == "work"
    lab = m.WorkflowState(status=S.EXECUTION_AND_BOUNDED_SELF_HEALING)
    run = [ev(4, "LAB_RUN", "lab", "RUN-001: running 2 test(s)", tests=["TC-001", "TC-002"])]
    scene = build_scene(lab, busy=True, events=run, session={})
    assert scene["lab"]["running"] and {t["s"] for t in scene["lab"]["tiles"]} == {"RUNNING"}
    run.append(ev(5, "LAB_RESULT", "lab", "done", results={"TC-001": "PASSED", "TC-002": "BLOCKED"}))
    assert {t["id"]: t["s"] for t in build_scene(lab, busy=True, events=run, session={})["lab"]["tiles"]} == {"TC-001": "PASSED", "TC-002": "BLOCKED"}


def test_studio_page_is_packaged():
    text = (Path(__file__).parents[1] / "pyproject.toml").read_text()
    assert "ui/studio/*.html" in text and STUDIO_HTML.is_file()


# ------------------------------------------------------------------------------------------------ the page itself, in real Chromium
def _chromium_ok() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.skipif(not _chromium_ok(), reason="Playwright Chromium is not installed (playwright install chromium)")
def test_studio_page_draws_plays_events_and_reports_clicks():
    from playwright.sync_api import sync_playwright
    st = m.WorkflowState(status=S.WAITING_FOR_PHASE_1_APPROVAL, baseline=ref("BL-001"), plan=ref("TP-001", 2))
    raw = [ev(1, "DECISION", "reviewer", "rev confirmed requirements BL-001 v1", gate="BASELINE", decision="APPROVED")]
    scene = build_scene(st, busy=False, events=raw, session={"id": 1, "name": "Sprint"})
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1240, "height": 800})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.add_init_script("window.__msgs = []; window.addEventListener('message', e => window.__msgs.push(e.data));")
        page.goto(STUDIO_HTML.as_uri())
        send = "s => window.postMessage({type: 'streamlit:render', args: {scene: s}, theme: {base: 'light'}}, '*')"
        page.evaluate(send, scene)
        page.wait_for_timeout(600)
        types = page.evaluate("window.__msgs.filter(m => m.isStreamlitMessage).map(m => m.type)")
        assert "streamlit:componentReady" in types and "streamlit:setFrameHeight" in types
        assert page.evaluate("bots.qa_lead.at") == "visit" and page.evaluate("bots.qa_lead.doc") == "PLAN v2"
        assert "waiting for your decision" in page.inner_text("#bl")
        # the reviewer approves: the QA Lead gets the stamp and walks back to its desk
        raw.append(ev(2, "DECISION", "reviewer", "rev approved TP-001 v2", gate="PHASE_1", decision="APPROVED", artifact="TP-001", version=2))
        scene2 = build_scene(st.model_copy(update={"status": S.TEST_DESIGN}), busy=True, events=raw, session={"id": 1, "name": "Sprint"},
                             facts={"shelf": [{"label": "REQ v1", "kind": "req"}, {"label": "PLAN v2", "kind": "plan"}], "approved_by": ["qa_lead"]})
        page.evaluate(send, scene2)
        page.wait_for_function("bots.qa_lead.at === 'seat' && !bots.qa_lead.walking && !playing", timeout=15000)
        assert "PLAN v2" in page.evaluate("world.shelf.map(s => s.label)") and page.evaluate("world.phases[1]") == "done"
        assert page.evaluate("bots.qa_lead.mode") == "done"
        assert page.evaluate("bots.test_design.mode") == "work"
        # clicking a crew member reports it back to Python
        x, y = page.evaluate("(() => { const [bx, by] = bots.execution.base(); const r = cv.getBoundingClientRect();"
                             " return [r.left + bx * r.width / W, r.top + (by - 30) * r.height / H]; })()")
        page.mouse.click(x, y)
        page.wait_for_timeout(200)
        values = page.evaluate("window.__msgs.filter(m => m.type === 'streamlit:setComponentValue').map(m => m.value)")
        assert values and values[-1]["action"] == "agent" and values[-1]["agent"] == "execution"
        assert not errors, errors
        b.close()
