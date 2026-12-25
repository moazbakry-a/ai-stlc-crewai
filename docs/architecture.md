# Architecture and safety

## Architecture

```mermaid
flowchart LR
  UI[Streamlit UI] --> ORCH[Orchestrator]
  CLI --> ORCH
  ORCH --> FLOW[CrewAI Flow<br/>read status → router → listener]
  FLOW --> STEPS[PhaseSteps]
  STEPS --> GW[AgentGateway]
  GW -->|CrewAIGateway| CREW[Agents + Tasks<br/>output_pydantic + guardrail]
  STEPS --> VAL[Deterministic validators]
  STEPS --> AUTO[Automation service<br/>static checks · diff guard]
  STEPS --> RUN[Restricted runner<br/>pytest subprocess]
  STEPS --> DB[(SQLite<br/>artifacts · approvals · links · audit)]
```

**One Flow kickoff = one deterministic transition.** `STLCFlow` reads the *persisted* status, `@router` returns the status name, and the matching `@listen`
method runs exactly one `PhaseSteps` step. `Orchestrator.advance()` repeats until a human gate, a blocked/terminal state or a technical failure (hard cap 60 steps).
Waiting states are durable DB statuses, so Streamlit never blocks and you can close the browser at any gate.
(`Orchestrator(mode="direct")` calls the same steps without CrewAI — used only so the state-machine tests run without the framework.)

### Workflow states
`REQUIREMENTS_INTAKE → REQUIREMENTS_READINESS → [WAITING_FOR_CLARIFICATION → REQUIREMENTS_REASSESSMENT | BLOCKED_REQUIREMENTS] → TEST_PLAN_GENERATION → TEST_PLAN_VALIDATION → WAITING_FOR_PHASE_1_APPROVAL → TEST_DESIGN → … → AUTOMATION_GENERATION → AUTOMATION_STATIC_VALIDATION → WAITING_FOR_AUTOMATION_EXECUTION_APPROVAL → EXECUTION_AND_BOUNDED_SELF_HEALING → EXECUTION_RESULT_VALIDATION → WAITING_FOR_PHASE_3_APPROVAL → CLOSURE_REPORT_GENERATION → CLOSURE_REPORT_VALIDATION → WAITING_FOR_PHASE_4_APPROVAL → COMPLETED`, plus `*_REFINEMENT`, `BLOCKED_*` and `FAILED` (recoverable). All rules live in `src/stlc/flows/engine.py` (pure functions, unit-tested).

### Hard limits (enforced in code, not prompts)
| Limit | Value |
|---|---|
| Readiness | 1 initial review + ≤ 1 clarification + exactly 1 reassessment |
| Human rejection | ≤ 1 AI refinement per gate, then `BLOCKED_*` (explicit *Retry this phase* by a human) |
| Validation blocker | 1 automatic correction, then blocked; a blocker never opens an approval gate |
| Self-healing | ≤ 2 repair cycles per issue (`STLC_MAX_REPAIR_CYCLES`, can only be lowered) |
| Flaky verification | ≤ 2 controlled reruns (`STLC_FLAKY_VERIFICATION_RERUNS`, can only be lowered) |
| Guardrail retry | 1 (`guardrail_max_retries=1`) |

### Agents (`src/stlc/agents/agents.yaml`; no delegation, no agent memory)
| Agent | Does | Tools |
|---|---|---|
| **QA Lead** | readiness review, test plan, reviewer-feedback triage, optional phase QA review, closure narrative | read-only artifact lookup |
| **Test Design** | scenarios, test cases, coverage matrix inputs, regression candidates | none |
| **Senior Automation Engineer** | Playwright/HTTPX pytest files, repairs | static-check tool; during generation (opt-in) six read-only browser tools — see below |
| **Execution** | proposes a class for results the deterministic classifier left UNKNOWN (evidence must literally occur in the logs) | read-only evidence reader |

Tasks (`src/stlc/agents/tasks.py`): `assess_requirements_readiness`, `create_test_plan`, `triage_human_feedback`, `review_phase_quality`,
`design_test_scenarios_and_cases`, `create_automation_package`, `diagnose_and_repair_automation_issue`, `inspect_and_classify_results`,
`create_test_closure_report` — each with a Pydantic `output_pydantic` model and a deterministic function guardrail built from the same validators the app uses.
`execute_approved_automation` is **tool-only (no LLM)**: see Design decisions below.

### Browser inspection during script generation (opt-in)

Enabled by the Settings checkbox *"Let the app inspect my target in a read-only browser"* (plus both authorisation confirmations and a web URL) and only when
the approved automation candidates include web-UI/integration test cases.

* **What the agent gets.** First, one-shot ARIA snapshots of the landing page, the page after login and a few linked pages (in the prompt). Then, for the
  duration of `create_automation_package`, a live browser session with six tools:
  `browser_navigate` (path inside the app → URL, title, ARIA snapshot), `browser_snapshot` (whole page or one element), `browser_find_elements`
  (check a locator: count, uniqueness, role/name/accessible attributes of each match), `browser_navigation_elements` (nav regions, tab lists, menus, toggles,
  same-domain links), `browser_open` (activate ONE tab / menu item / menu toggle / same-domain link to reach another UI state) and `browser_screenshot`
  (saved for you; the model only gets the file path).
* **Inspect first.** The task tells the agent to visit every page its UI tests use and verify every locator, preferring `get_by_role` + name,
  `get_by_label`, `get_by_placeholder`. A deterministic guardrail rejects the first draft if no browser call was made; a second miss is accepted and flagged
  in the package's generation notes, so a weak model cannot stall the pipeline. The notes also carry a factual summary from the session's own log
  (calls, pages visited, log path) — visible on *Automation & Execution → Scripts → Generation notes & browser inspection*, with the screenshots.
* **One browser host.** `services/automation/discovery_worker.py` serves both the one-shot snapshots and the interactive session (`--serve`, a JSON-lines
  protocol), in a **subprocess**: Playwright's sync objects are bound to their thread while CrewAI runs flow methods and tools in worker threads, and the
  test-account credentials exist only in that process. `services/automation/browser_session.py` is the parent side (lifetime, 45 s per command, 40-call
  budget, domain check, redaction, `inspection_log.json` under `data/artifacts/automation/inspections/<time>/`).
* **Read-only and same-domain, enforced in code:** the worker logs in with the test account itself; *after* that every request that is not
  GET/HEAD/OPTIONS is aborted at the network level (so a click whose handler POSTs changes nothing), navigation to hosts other than the configured web/API
  hosts is aborted, dialogs are dismissed, pop-ups closed, downloads and service workers off. There is no typing/filling tool. `browser_open` refuses
  anything but tabs, menu items, links and menu/disclosure toggles, refuses names such as delete/save/submit/logout, form submit buttons and links that
  look like logout/delete/download.
* **No secrets to the model:** tools never return input values, cookies or storage; every reply is redacted (known secret values incl. the test
  account's username/password, and token/password patterns); screenshots mask password fields and are not sent to the model.
* **Untrusted content:** page text could try to instruct the model. Tool output is labelled as application data, and nothing the agent writes runs
  before the deterministic static checks and your explicit approval. Self-healing is unchanged: a repair may change a locator only with evidence from
  the snapshot captured at the moment of failure.
* **Login is verified.** If the login form is still shown after the worker submits it, there is no live session (inspecting only the
  login page would mislead the agent): generation continues without browser tools, and the package's generation notes and the audit log say
  why ("the test account could not log in ... check STLC_TEST_USERNAME / STLC_TEST_PASSWORD").
* **Limits.** GET requests with side effects (e.g. a `GET /logout` link) are refused by name, not by the network guard. Set `STLC_DISABLE_BROWSER_TOOLS=1`
  to keep the one-shot snapshots but give the agent no live session.

### Data model (SQLite, `src/stlc/database/store.py`)
Immutable `artifacts` (display ID + version + canonical-JSON SHA-256; UPDATE/DELETE blocked by triggers), `approvals` (bound to artifact version **and** hash; unique per gate+version ⇒ double-clicks are idempotent),
`links` (REQ→AC→TC→script→run, repairs), append-only `audit`, `clarifications`, `test_results`, `repairs`, `jobs`, `sessions`, `counters` (collision-safe IDs: `REQ-001`, `AC-001`, `TC-001`, `AUT-001`, `RUN-001`, `REP-001`…).

## Safety model and known limitations

* **AI-generated code is untrusted.** Before you can approve it: AST static checks (allow-listed imports, no `subprocess`/`os.system`/`eval`/`open`, no skips/xfails, no hard-coded credentials, URL hosts must be the configured targets, every test mapped by `@pytest.mark.testcase`).
  Names are resolved first, so an alias (`import os as x`) or `getattr` does not get around a rule.
* **A test must be able to fail.** A test with no real check is a blocker; one whose check can be skipped (`if`, `try/except`) or is always true is flagged for you. A repair may not turn a check off this way either.
* **Run-time guard.** The app-owned `conftest.py` stops a test that starts a program, connects to a host that is not configured, or writes outside pytest's temporary folder. The test is reported as
  `BLOCKED` with the reason, also when the script swallowed the error. Packages created before this guard existed keep their old `conftest.py`.
* The runner uses a **fixed argv list (no shell)**, only node IDs from the approved manifest, a private copy of the package, a minimal environment (only the credential variable *names* you configured), a timeout with process-group kill, and redacts known secrets from logs/JUnit.
* **It is not a sandbox.** Approved code runs as your OS user, and the guard above is a safety net against mistakes, not against determined malicious code. JavaScript inside the browser can reach any host unless you export `STLC_BLOCK_EXTERNAL=1` (aborts browser requests outside the configured hosts; may break apps that load third-party CDNs). Use disposable test accounts and non-production data. Do not point this at systems you do not own.
* A repair is accepted only if it keeps (or adds to) the assertions, keeps matcher/expected values, keeps the Test Case ID mapping, adds no skip/xfail, adds no file or test. This is an AST heuristic, not a proof.
* **A reliable assertion failure is reported as FAILED (potential defect), never self-healed.** Ambiguous symptoms (e.g. an `expect` that waits for a missing locator) are reported, not guessed; only action-timeouts, strict-mode violations, NameError/Import/Syntax-type errors etc. are repair-eligible.
* No OCR (scanned PDFs are refused with guidance). No performance/security/mobile testing. Single local user, one background job at a time. Spreadsheet exports neutralise formula-injection.
* Free-tier LLMs can produce weaker structured output; guardrails give one retry, then the step fails with a readable, resumable message.

## Design decisions

- **No delegation and no agent memory.** The Flow routes change requests, so agents cannot hand work to each other in uncontrolled ways.
- **Code runs the tests, not an agent.** The Flow calls the restricted runner directly. The Execution agent only proposes a class for results the rules could not classify, and its claims are checked against the logs. Runs stay deterministic and use less LLM quota.
- **The app writes `conftest.py` and `pytest.ini`.** The model only writes `tests/test_*.py`, which removes a large untrusted surface and keeps fixtures consistent.
- **The app assigns all IDs and versions**, so they never collide and stay stable across revisions.
- **SQLite is the only source of truth.** There is no second flow state (`@persist`) to disagree with it.
- **Repairs stay inside the approved self-healing scope.** Each one is a new immutable version with a diff, and the approved version is kept.
- **Standard-library `sqlite3` and `argparse`** instead of an ORM or a CLI framework: fewer dependencies and easier to audit.
- **Text-based requirement formats only.** OCR is out of scope.

Not included: user accounts and roles, parallel jobs, opening defects in a tracker automatically (defect drafts are text to paste), and a demo mode with canned AI output.

## What the tests cover

The suite runs offline against the real packages (CrewAI 1.15, Pydantic 2.12, pytest 9, Streamlit 1.67). A scripted stand-in replaces the LLM, and most workflow tests use a fake pytest process.

- The whole workflow through the CrewAI Flow and through the direct path: baseline, readiness limits, approvals (stale hash, double click, rejection limits, retry), execution, flaky detection, bounded self-healing, rejection of weakened repairs, timeouts, redaction, withdrawn authorisation, the closure report and every export format.
- Parsers, static checks, the diff guard, the classifier, integrity checks, the CLI, testing sessions and every Streamlit page.
- 72 layouts of requirement files, the import preview and the check of AI-read text.
- The run-time guard and the read-only browser inspection, with real pytest and real Chromium against a local fake web app (the browser tests are skipped when Chromium is not installed).

Not covered: calls to a real LLM (`stlc doctor --live` with a real key is the first check) and test runs against a real target application. If something fails on a first real run, look first at CrewAI version differences in `agents/gateway.py` and `flows/stlc_flow.py`, and at provider-specific structured-output quirks.

## Project layout

```
app.py                       Streamlit entry point
src/stlc/config/             .env settings, LLM factory, file logging (data/logs/stlc.log)
src/stlc/domain/             enums + all Pydantic contracts
src/stlc/database/store.py   SQLite store
src/stlc/agents/             agents.yaml, tasks (+guardrails), tools, CrewAI gateway, gateway protocol
src/stlc/flows/              engine.py (pure rules), steps.py, stlc_flow.py (CrewAI Flow), orchestrator.py
src/stlc/services/           ingestion, validators, traceability, automation (static checks/workspace/package),
                             execution (runner/classifier/loop/regression), reporting (closure/exporters/defects/matrix), compare.py (version differences)
src/stlc/ui/                 app.py (Streamlit pages), theme.py (styles + components), studio*.py + studio/ (live studio on the dashboard)
src/stlc/cli/main.py         CLI
.streamlit/config.toml       dashboard theme
tests/                       offline suite (fake gateway + fake pytest process); test_regressions.py, test_sessions.py
templates/ samples/          requirements template, small sample, samples/vikunja (full example + OpenAPI spec)
```
