# User guide

Setup steps are in the [README](../README.md#quick-start).

## LLM configuration (`.env`)

All agents share one LLM, created in `src/stlc/config/llm.py` as `crewai.LLM(model="<provider>/<model>", api_key=..., temperature=...)`.

| Setting | Meaning |
|---|---|
| `LLM_PROVIDER`, `LLM_MODEL` | e.g. `gemini` + a current Flash model name from Google AI Studio. Google's own CrewAI example uses `LLM(model="gemini/<model>", api_key=…)`. Other providers (Groq, OpenRouter, Mistral …) work through CrewAI's LiteLLM fallback. |
| `LLM_API_KEY` | A free-tier key from your provider. Free tiers have rate/quotas — check your provider's current terms. |
| `LLM_MAX_RPM` | Requests/minute cap applied to every agent and crew (default 10). Lower it if you hit quota errors. |

With no key configured the dashboard, settings, requirement editing and stored artifacts still work; AI steps show a clear message and the workflow stays **recoverable** (`FAILED` → *Resume*).

If CrewAI reports a missing provider SDK on the first model call, install the extra named in the
[CrewAI LLM docs](https://docs.crewai.com/en/concepts/llms).

## Using the app (about 10 minutes with a small requirement set)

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
