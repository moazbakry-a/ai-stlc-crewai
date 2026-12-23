# AI-powered STLC with CrewAI (portfolio PoC)

A local, human-in-the-loop **Software Testing Life Cycle** pipeline:

```
requirements ─► readiness gate ─► TEST PLAN ─► TEST DESIGN ─► AUTOMATION ─► EXECUTION (+bounded self-healing) ─► CLOSURE REPORT
                    │ (1 clarification)  │ human ✔     │ human ✔     │ human ✔ (authorise run)     │ human ✔            │ human ✔
```

* **CrewAI Flow** sequences the phases and routes by persisted state. **No LLM ever decides an approval, a limit, or a transition.**
* **Four specialist agents** (QA Lead, Test Design, Senior Automation Engineer, Execution) do the AI work; deterministic code validates everything they produce.
* **Streamlit** dashboard for the humans; **SQLite** is the source of truth (immutable, versioned, hash-bound artifacts).
* Runs on your machine with a **free-tier cloud LLM** (no paid services, no local model; CrewAI telemetry/tracing is switched off through environment defaults).

> **Status.** The offline test-suite runs against the real packages (CrewAI 1.15, Pydantic 2.12, pytest 9, Streamlit 1.67): **376 passed, 1 skipped** (the skipped test needs a real LLM key). See [What was and was not verified](#what-was-and-was-not-verified).

---

## 1. Setup (Python 3.11–3.13)

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
playwright install chromium                            # browser used by generated Playwright tests
cp .env.example .env                                   # then edit .env (never commit it)
stlc doctor                                            # checks dependencies, LLM config, settings (never prints secrets)
pytest                                                 # offline test-suite; needs no API key and no internet
streamlit run app.py
```

If CrewAI reports a missing provider SDK when you first call the model, install the extra named in the CrewAI LLM docs
(CrewAI uses native SDK integrations for some providers and LiteLLM for the rest — see <https://docs.crewai.com/en/concepts/llms>).
I could not verify the exact extra names for your chosen provider from the sandbox.

### LLM configuration (`.env`)

All agents share one LLM, created in `src/stlc/config/llm.py` as `crewai.LLM(model="<provider>/<model>", api_key=..., temperature=...)`.

| Setting | Meaning |
|---|---|
| `LLM_PROVIDER`, `LLM_MODEL` | e.g. `gemini` + a current Flash model name from Google AI Studio. Google's own CrewAI example uses `LLM(model="gemini/<model>", api_key=…)`. Other providers (Groq, OpenRouter, Mistral …) work through CrewAI's LiteLLM fallback. |
| `LLM_API_KEY` | A free-tier key from your provider. Free tiers have rate/quotas — check your provider's current terms. |
| `LLM_MAX_RPM` | Requests/minute cap applied to every agent and crew (default 10). Lower it if you hit quota errors. |

With no key configured the dashboard, settings, requirement editing and stored artifacts still work; AI steps show a clear message and the workflow stays **recoverable** (`FAILED` → *Resume*).

---

## 2. Using it (≈ 10 minutes with a small requirement set)

1. **Settings** → enter the web and/or API base URL of an app *you own and are authorised to test*, an environment label (DEV/TEST/STAGING/QA/LOCAL — production is refused), and tick both confirmations.
   Credentials: list only the **names** of environment variables (e.g. `STLC_TEST_USERNAME`); put their values in your shell/`.env`.
2. **Requirements** → upload a file or paste text (see [Requirement files](#requirement-files)), check what was recognised, add it to the draft, edit, then tick *"reviewed and approved by a stakeholder"* and **Confirm baseline** (immutable; edits later create a new version).
3. The QA Lead assesses readiness (five categories only). At most **one** consolidated clarification round and **one** reassessment, then it stops.
4. **Test Plan → Test Design → Automation**: review each artifact, read the validation findings, **Approve** or **Reject** (rejection needs comments; one AI refinement, then manual correction).
5. **Automation & Execution**: read the generated scripts. Approving *authorises that exact code (by hash) to run on your machine against your target*. Nothing runs before this click.
6. Execution runs, failures are classified, eligible script problems get ≤ 2 bounded repair cycles; you approve the outcome.
   Each test that did not pass shows its error, API traffic, page snapshot and screenshots; a reliable failure also has a **defect draft** (steps, expected, actual, evidence) to paste into your tracker.
7. **Reports & Traceability**: approve the closure report → HTML, PDF, JSON, CSV, XLSX, JUnit and defect (Markdown) files are written to `data/artifacts/reports/…`.
8. **Regression** (after the outcome is approved): run exactly the approved scripts again, for example on a new build, and see what is newly failing, fixed or unchanged. See below.

From version 2 of a plan, design or script package, the page starts with *Changes since version N*, so you review the differences instead of the whole document.

CLI helpers: `stlc init | doctor | status | import-requirements FILE [--preview] [--ai] [--confirm --stakeholder-reviewed] | advance | approve GATE | new-session [--name N] [--clear-data] | validate | backup | export-report | regression [--select all|not_passed|candidates] | export-suite [DEST]`.

### Requirement files

No fixed layout is needed. Supported: Markdown, text, Word, text PDF, HTML, CSV/TSV, Excel, JSON, YAML, Gherkin `.feature`, OpenAPI, or pasted text (up to 2 MB).

* **Requirements** are recognised by headings, bold lines, numbers, IDs (`REQ-1`, `FR-2.1`), labels (`Title:`), user stories, table rows, or "The system shall …" sentences.
* **Acceptance criteria** may be bullets, numbers, letters, check boxes, plain lines, table cells or Given/When/Then, under any usual label (*Acceptance Criteria*, *AC*, *Conditions of satisfaction*, *Expected result* …) or without one.
* **You see the result before it is stored:** every requirement with its criteria, what the reader had to assume, requirements without criteria, and the text that was not used. `--preview` does the same on the command line.
* **Free text** (an e-mail, meeting notes) has no layout to follow. **Read it with AI** sends the text to your configured model, only when you click it. Each criterion is then compared with your file: if the words, a number or a "not" differ, it is left out and listed. Titles are the model's own wording, so check them.

Not supported: scanned PDFs and pictures (no OCR), and old `.doc`/`.xls` files.

A ready-made example input lives in `samples/vikunja/` (requirements for the open-source Vikunja task manager plus its OpenAPI spec — upload the spec under *Settings → API specification*).

### Regression runs and the suite on its own

* **Regression runs use no AI.** They run the script version whose results you approved, after checking its file hashes and your authorisation again. Failures get the same bounded reruns as
  the first run, nothing is repaired, and the approved outcome and report never change. Each run is stored as `REG-001`, `REG-002`, … with a comparison per test.
  A blocked, skipped or unstable result is reported as *inconclusive*, never as fixed or broken.
* **In a pipeline:** `stlc regression` exits with `0` when every selected test passed, `1` when a test failed, `2` when it could not run or some results are inconclusive.
* **Without this application:** *Download the approved scripts* (or `stlc export-suite`) gives a zip with a plain pytest project: tests, fixtures, README, `.env.example` (names only) and a traceability table.

### Testing sessions

A *session* is one testing cycle. Both options are in the sidebar (**Session**) and under *Settings & Audit → Sessions & data*; they are disabled while a background job runs.

| Option | What happens | What is kept |
|---|---|---|
| **Start new session** | The current session is closed (its final status and artifact IDs are recorded in the session history) and the workflow returns to requirements intake with an empty draft. | Everything: artifacts, approvals, runs, evidence, reports and the audit log stay stored and auditable. IDs keep counting, so nothing clashes. |
| **New session & clear data** | Permanently deletes the database (including the immutable tables), generated scripts, run evidence, uploads, logs and exported reports, then starts empty. Requires typing `CLEAR`. | Optional database backup in `data/backups/` (on by default) and, optionally, the target/authorisation settings. |

CLI: `stlc new-session --name "Sprint 14"` and `stlc new-session --clear-data [--no-backup] [--reset-settings] [--yes]`.

---

## 3. Architecture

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
`execute_approved_automation` is **tool-only (no LLM)**: see deviations.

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

---

## 4. Safety model and known limitations (read this)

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

---

## 5. Deliberate deviations from the specification

| Spec said | I did | Why |
|---|---|---|
| QA Lead table: "Delegation yes, Memory yes" vs. principles: no uncontrolled delegation/memory | **No delegation, no agent memory** for all agents | Direct conflict; the safer reading wins. Routing change-requests is done by the Flow. |
| Execution Agent "executes via restricted runner tool" | The Flow calls the runner **directly**; the agent is used only for UNKNOWN classifications, and its claims are evidence-checked | An LLM must not decide when/what to execute; keeps runs deterministic and quota-cheap. |
| SQLAlchemy | stdlib `sqlite3` + explicit schema | Spec allowed a justified lightweight equivalent; fewer dependencies, easier to audit. |
| Typer *or* argparse | `argparse` | Simplest reliable option. |
| LLM writes `conftest.py` | App generates `conftest.py`/`pytest.ini`; LLM writes only `tests/test_*.py` | Removes a large untrusted surface and makes fixtures consistent. |
| LLM returns IDs/versions | App assigns all IDs, versions and baseline links | Collision-safe, stable across revisions. |
| `@persist` flow state | Application DB is the only source of truth | Avoids two competing state stores. |
| Repaired scripts need their own approval? (spec silent) | Repairs are allowed inside the approved self-healing scope, each as a **new immutable version** with a diff; the approved version is preserved and shown | Matches "bounded self-healing"; you approve the resulting outcome. |
| 8-format ingestion incl. images/OCR | Text-based formats only | Ambitious; OCR explicitly out of scope. |

Not implemented (out of PoC scope): user accounts/RBAC, parallel jobs, opening PRs/defects in a tracker automatically (defect drafts are text for you to paste), a "demo mode" with canned AI output (I did not want fake agent activity in the product).

---

## 6. What was and was not verified

**Verified with the real packages** (CrewAI 1.15.45, Pydantic 2.12, pytest 9.2, Streamlit 1.67, Python 3.12) using a scripted fake gateway and a fake pytest process:
the whole workflow end to end through the real CrewAI Flow and the direct path — baseline → readiness (clarification/reassessment bounds) → plan/design/automation approvals (stale hash, double click,
rejection limits, retry) → execution with classification, flaky detection, bounded self-healing, weakened-repair rejection, environment/data errors, timeout kill, redaction, authorisation revocation →
closure report with deterministic metrics → HTML/PDF/JSON/CSV/XLSX/JUnit exports; parsers, static checks, diff guard, classifier, integrity check, CLI, testing sessions, and every Streamlit page rendered
with Streamlit's `AppTest` (empty and with a full cycle of data), and the read-only browser inspection with real Chromium against a local fake web app
(`tests/test_browser_inspection.py`; skipped when Chromium is not installed). `tests/test_regressions.py` and `tests/test_robustness.py` cover the bugs found in reviews, `tests/test_code_safety.py` the rules for generated code, and
`tests/test_runtime_guard.py` the run-time guard with real pytest and real Chromium, `tests/test_import_formats.py` 72 layouts of requirement files, `tests/test_import_preview.py` the import preview and the check of AI-read text. Result: **376 passed, 1 skipped.** `.github/workflows/ci.yml` runs lint and this suite on Python 3.11, 3.12 and 3.13.

**Not verified — you must run these:**
1. Real LLM calls (`tests/test_flow_crewai.py` live test; run `stlc doctor --live` with a real key). Prompt quality and provider-specific structured-output quirks can only be judged with a real model.
2. Real Playwright runs against a real target application.

If something fails on first run, the most likely places are: CrewAI version differences in `agents/gateway.py` / `flows/stlc_flow.py`, and provider-specific structured-output quirks.

## 7. Project layout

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
