"""Visual layer for the dashboard: one stylesheet + small HTML components (status pill, pipeline stepper, page header, stat cards).

Everything here is presentation only; no workflow logic. All text that reaches HTML is escaped.
"""
from __future__ import annotations

from html import escape

import streamlit as st

from ..domain import models as m
from ..domain.enums import Gate, WorkflowStatus as S
from ..flows import engine

# Colours of the custom pieces (cards, pills, stepper...). Streamlit's own widgets take theirs from .streamlit/config.toml;
# THEME_WATCH marks <html data-stlc-theme="dark|light"> from the background Streamlit actually shows, so both always agree.
LIGHT_VARS = """
  --stlc-primary: #4F46E5; --stlc-primary-soft: #EEF2FF; --stlc-primary-line: #C7D2FE;
  --stlc-ink: #0F172A; --stlc-muted: #64748B; --stlc-line: #E2E8F0; --stlc-surface: #FFFFFF; --stlc-surface-2: #F1F5F9;
  --stlc-ok: #059669; --stlc-ok-soft: #ECFDF5; --stlc-ok-line: #A7F3D0; --stlc-warn: #B45309; --stlc-warn-soft: #FFFBEB; --stlc-warn-line: #FDE68A;
  --stlc-bad: #DC2626; --stlc-bad-soft: #FEF2F2; --stlc-bad-line: #FECACA; --stlc-info: #2563EB; --stlc-info-soft: #EFF6FF; --stlc-info-line: #BFDBFE;
"""
DARK_VARS = """
  --stlc-primary: #A5B4FC; --stlc-primary-soft: rgba(99, 102, 241, .16); --stlc-primary-line: rgba(129, 140, 248, .45);
  --stlc-ink: #F1F5F9; --stlc-muted: #94A3B8; --stlc-line: #27324A; --stlc-surface: #151D31; --stlc-surface-2: #1C2640;
  --stlc-ok: #34D399; --stlc-ok-soft: rgba(16, 185, 129, .13); --stlc-ok-line: rgba(52, 211, 153, .38);
  --stlc-warn: #FBBF24; --stlc-warn-soft: rgba(245, 158, 11, .13); --stlc-warn-line: rgba(251, 191, 36, .38);
  --stlc-bad: #F87171; --stlc-bad-soft: rgba(239, 68, 68, .13); --stlc-bad-line: rgba(248, 113, 113, .40);
  --stlc-info: #60A5FA; --stlc-info-soft: rgba(59, 130, 246, .13); --stlc-info-line: rgba(96, 165, 250, .38);
"""

CSS = """
<style>
:root {""" + LIGHT_VARS + """}
:root[data-stlc-theme="dark"] {""" + DARK_VARS + """}
@media (prefers-color-scheme: dark) { :root:not([data-stlc-theme]) {""" + DARK_VARS + """} }
.block-container { padding-top: 2.2rem; padding-bottom: 3rem; max-width: 1320px; }
[data-testid="stSidebar"] { border-right: 1px solid var(--stlc-line); }
[data-testid="stSidebar"] [data-testid="stRadio"] label p { font-size: 0.95rem; }
h1, h2, h3, h4 { letter-spacing: -0.01em; color: var(--stlc-ink); }

.stlc-brand { display: flex; align-items: center; gap: .65rem; margin: .2rem 0 1rem 0; }
.stlc-brand .logo { width: 34px; height: 34px; border-radius: 9px; background: linear-gradient(135deg, #4F46E5, #7C3AED);
  color: #fff; display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: .9rem; }
.stlc-brand .name { font-weight: 700; color: var(--stlc-ink); line-height: 1.1; }
.stlc-brand .tag { font-size: .75rem; color: var(--stlc-muted); }

.stlc-header { margin-bottom: 1.1rem; }
.stlc-header .eyebrow { font-size: .72rem; font-weight: 600; letter-spacing: .08em; text-transform: uppercase; color: var(--stlc-primary); }
.stlc-header [data-testid="stHeaderActionElements"], .stlc-header h1 a { display: none !important; }
.stlc-header h1 { font-size: 1.75rem; font-weight: 700; margin: .1rem 0 .25rem 0; padding: 0; }
.stlc-header .sub { color: var(--stlc-muted); font-size: .95rem; }

.stlc-pill { display: inline-flex; align-items: center; gap: .4rem; padding: .18rem .65rem; border-radius: 999px; font-size: .78rem;
  font-weight: 600; border: 1px solid transparent; white-space: nowrap; }
.stlc-pill .dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
.stlc-pill.ok { color: var(--stlc-ok); background: var(--stlc-ok-soft); border-color: var(--stlc-ok-line); }
.stlc-pill.warn { color: var(--stlc-warn); background: var(--stlc-warn-soft); border-color: var(--stlc-warn-line); }
.stlc-pill.bad { color: var(--stlc-bad); background: var(--stlc-bad-soft); border-color: var(--stlc-bad-line); }
.stlc-pill.info { color: var(--stlc-info); background: var(--stlc-info-soft); border-color: var(--stlc-info-line); }
.stlc-pill.muted { color: var(--stlc-muted); background: var(--stlc-surface-2); border-color: var(--stlc-line); }

.stlc-stepper { display: grid; grid-template-columns: repeat(6, 1fr); gap: .5rem; margin: .4rem 0 1.2rem 0; }
.stlc-step { border: 1px solid var(--stlc-line); border-radius: 10px; padding: .65rem .75rem; background: var(--stlc-surface); position: relative; }
.stlc-step .num { font-size: .7rem; font-weight: 700; color: var(--stlc-muted); letter-spacing: .06em; }
.stlc-step .label { font-weight: 600; color: var(--stlc-ink); font-size: .9rem; margin-top: .1rem; }
.stlc-step .state { font-size: .75rem; color: var(--stlc-muted); margin-top: .15rem; }
.stlc-step.done { border-color: var(--stlc-ok-line); background: var(--stlc-ok-soft); }
.stlc-step.done .state { color: var(--stlc-ok); }
.stlc-step.current { border-color: var(--stlc-primary); box-shadow: 0 0 0 3px var(--stlc-primary-soft); }
.stlc-step.current .state { color: var(--stlc-primary); font-weight: 600; }
.stlc-step.blocked { border-color: var(--stlc-bad-line); background: var(--stlc-bad-soft); }
.stlc-step.blocked .state { color: var(--stlc-bad); font-weight: 600; }

.stlc-card { border: 1px solid var(--stlc-line); border-radius: 12px; padding: .9rem 1rem; background: var(--stlc-surface); height: 100%; }
.stlc-card .k { font-size: .72rem; font-weight: 600; letter-spacing: .06em; text-transform: uppercase; color: var(--stlc-muted); }
.stlc-card .v { font-size: 1.15rem; font-weight: 700; color: var(--stlc-ink); margin-top: .25rem; overflow-wrap: anywhere; }
.stlc-card .s { font-size: .8rem; color: var(--stlc-muted); margin-top: .15rem; overflow-wrap: anywhere; }

.stlc-next { border: 1px solid var(--stlc-primary-line); background: var(--stlc-primary-soft); border-radius: 12px; padding: .9rem 1.1rem; margin-bottom: .6rem; }
.stlc-next .k { font-size: .72rem; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; color: var(--stlc-primary); }
.stlc-next .v { color: var(--stlc-ink); margin-top: .2rem; font-size: .98rem; }

.stlc-session { border: 1px solid var(--stlc-line); border-radius: 10px; padding: .6rem .75rem; background: var(--stlc-surface); margin-bottom: .6rem; }
.stlc-session .k { font-size: .68rem; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; color: var(--stlc-muted); }
.stlc-session .v { font-weight: 600; color: var(--stlc-ink); margin: .1rem 0 .35rem 0; }
.stlc-session .s { font-size: .75rem; color: var(--stlc-muted); }

.stlc-totals { display: grid; grid-template-columns: repeat(6, 1fr); gap: .5rem; margin: .3rem 0 .9rem 0; }
.stlc-total { border-radius: 10px; padding: .55rem .7rem; border: 1px solid var(--stlc-line); background: var(--stlc-surface); }
.stlc-total .n { font-size: 1.35rem; font-weight: 700; }
.stlc-total .l { font-size: .75rem; color: var(--stlc-muted); }
.stlc-total.ok .n { color: var(--stlc-ok); } .stlc-total.bad .n { color: var(--stlc-bad); }
.stlc-total.warn .n { color: var(--stlc-warn); } .stlc-total.muted .n { color: var(--stlc-muted); }

@media (max-width: 900px) { .stlc-stepper, .stlc-totals { grid-template-columns: repeat(3, 1fr); } }
</style>
"""

STEPS = ["Requirements", "Test plan", "Test design", "Automation", "Execution", "Closure"]
_STEP_OF: dict[S, int] = {
    S.REQUIREMENTS_INTAKE: 0, S.REQUIREMENTS_READINESS: 0, S.WAITING_FOR_CLARIFICATION: 0, S.REQUIREMENTS_REASSESSMENT: 0,
    S.BLOCKED_REQUIREMENTS: 0,
    S.TEST_PLAN_GENERATION: 1, S.TEST_PLAN_VALIDATION: 1, S.TEST_PLAN_REFINEMENT: 1, S.WAITING_FOR_PHASE_1_APPROVAL: 1, S.BLOCKED_PHASE_1: 1,
    S.TEST_DESIGN: 2, S.TEST_DESIGN_VALIDATION: 2, S.TEST_DESIGN_REFINEMENT: 2, S.WAITING_FOR_PHASE_2_APPROVAL: 2, S.BLOCKED_PHASE_2: 2,
    S.AUTOMATION_GENERATION: 3, S.AUTOMATION_STATIC_VALIDATION: 3, S.WAITING_FOR_AUTOMATION_EXECUTION_APPROVAL: 3, S.BLOCKED_AUTOMATION: 3,
    S.EXECUTION_AND_BOUNDED_SELF_HEALING: 4, S.EXECUTION_RESULT_VALIDATION: 4, S.WAITING_FOR_PHASE_3_APPROVAL: 4, S.BLOCKED_PHASE_3: 4,
    S.CLOSURE_REPORT_GENERATION: 5, S.CLOSURE_REPORT_VALIDATION: 5, S.CLOSURE_REFINEMENT: 5, S.WAITING_FOR_PHASE_4_APPROVAL: 5,
    S.BLOCKED_PHASE_4: 5, S.COMPLETED: 6,
}


THEME_WATCH = """<script>
(() => {
  if (window.__stlcThemeWatch) return;
  window.__stlcThemeWatch = true;
  const root = document.documentElement;
  const check = () => {   // dark or light, read from the background Streamlit really paints (follows the theme menu instantly)
    const app = document.querySelector('[data-testid="stApp"]');
    const c = app && getComputedStyle(app).backgroundColor.match(/[\\d.]+/g);
    if (!c || (c.length > 3 && Number(c[3]) === 0)) return;
    const want = 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2] < 128 ? "dark" : "light";
    if (root.dataset.stlcTheme !== want) root.dataset.stlcTheme = want;
  };
  check();
  setInterval(check, 400);
})();
</script>"""


def inject_css() -> None:
    st.markdown(CSS, unsafe_allow_html=True)
    st.html(THEME_WATCH, unsafe_allow_javascript=True)


def humanize(status: S | str) -> str:
    value = status.value if isinstance(status, S) else str(status)
    return value.replace("_", " ").capitalize()


def status_kind(status: S) -> tuple[str, str]:
    """-> (css kind, short label) for a workflow status."""
    if status == S.COMPLETED:
        return "ok", "Completed"
    if status == S.FAILED:
        return "bad", "Needs attention"
    if status in engine.STOPPED_STATUSES:
        return "bad", "Blocked"
    if status == S.REQUIREMENTS_INTAKE:
        return "muted", "Not started"
    if engine.awaiting_human(status):
        return "warn", "Awaiting your review"
    return "info", "In progress"


def pill(kind: str, text: str) -> str:
    return f'<span class="stlc-pill {kind}"><span class="dot"></span>{escape(text)}</span>'


def status_pill(status: S) -> str:
    return pill(*status_kind(status))


def page_header(title: str, subtitle: str = "", eyebrow: str = "", right_html: str = "") -> None:
    right = f'<div style="float:right;margin-top:.35rem">{right_html}</div>' if right_html else ""
    st.markdown(f'<div class="stlc-header">{right}<div class="eyebrow">{escape(eyebrow)}</div><h1>{escape(title)}</h1>'
                f'<div class="sub">{escape(subtitle)}</div></div>', unsafe_allow_html=True)


def brand() -> None:
    st.markdown('<div class="stlc-brand"><div class="logo">QA</div><div><div class="name">AI-powered STLC</div>'
                '<div class="tag">CrewAI Flow · human-approved gates</div></div></div>', unsafe_allow_html=True)


def stepper(state: m.WorkflowState, approved: dict[int, bool]) -> None:
    status = state.failed_from if state.status == S.FAILED and state.failed_from else state.status
    cur = _STEP_OF.get(status, 0)
    blocked = state.status in engine.STOPPED_STATUSES and state.status != S.COMPLETED
    cells = []
    for i, label in enumerate(STEPS):
        if cur > i or approved.get(i):
            cls, txt = "done", "Approved" if i else "Baseline confirmed"
        elif cur == i:
            cls, txt = ("blocked", "Blocked" if state.status != S.FAILED else "Failed - resume") if blocked else ("current", status_kind(status)[1])
        else:
            cls, txt = "", "Pending"
        cells.append(f'<div class="stlc-step {cls}"><div class="num">STEP {i + 1}</div><div class="label">{escape(label)}</div>'
                     f'<div class="state">{escape(txt)}</div></div>')
    st.markdown('<div class="stlc-stepper">' + "".join(cells) + "</div>", unsafe_allow_html=True)


def card(key: str, value: str, sub: str = "", value_html: str = "") -> str:
    return (f'<div class="stlc-card"><div class="k">{escape(key)}</div><div class="v">{value_html or escape(value)}</div>'
            f'<div class="s">{escape(sub)}</div></div>')


def cards(items: list[str]) -> None:
    cols = st.columns(len(items))
    for col, html in zip(cols, items, strict=True):
        col.markdown(html, unsafe_allow_html=True)


def next_action(text: str) -> None:
    st.markdown(f'<div class="stlc-next"><div class="k">Next step</div><div class="v">{escape(text)}</div></div>', unsafe_allow_html=True)


def session_box(session: dict, status: S) -> None:
    started = (session.get("started_at") or "")[:16].replace("T", " ")
    st.markdown(f'<div class="stlc-session"><div class="k">Testing session</div><div class="v">{escape(session.get("name", ""))}</div>'
                f'{status_pill(status)}<div class="s" style="margin-top:.35rem">Started {escape(started)} UTC</div></div>', unsafe_allow_html=True)


def totals(t: m.RunTotals) -> None:
    items = [("Passed", t.passed, "ok"), ("Failed", t.failed, "bad"), ("Blocked", t.blocked, "warn"), ("Unstable", t.unstable, "warn"),
             ("Skipped", t.skipped, "muted"), ("Not run", t.not_run, "muted")]
    html = "".join(f'<div class="stlc-total {k if n else "muted"}"><div class="n">{n}</div><div class="l">{escape(lbl)}</div></div>'
                   for lbl, n, k in items)
    st.markdown('<div class="stlc-totals">' + html + "</div>", unsafe_allow_html=True)


GATE_OF_STEP = {0: Gate.BASELINE, 1: Gate.PHASE_1, 2: Gate.PHASE_2, 3: Gate.PHASE_3_PRE_EXEC, 4: Gate.PHASE_3, 5: Gate.PHASE_4}
