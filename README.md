# AI-powered STLC with CrewAI

[![CI](../../actions/workflows/ci.yml/badge.svg)](../../actions/workflows/ci.yml)

A local app that runs a Software Testing Life Cycle with AI agents and keeps a person in charge. The agents draft the test plan, the test design and the Playwright scripts, rules written in code check them, and nothing moves on until you approve it.

![Dashboard of the app](docs/images/dashboard.png)

*A fresh run with the sample requirements, before an AI model is configured.*

## The flow

```mermaid
flowchart TD
    R[Requirements] --> Q["Readiness check<br/>(one round of questions at most)"]
    Q --> P[Test plan]
    P -- you approve --> D[Test design]
    D -- you approve --> A[Automation scripts]
    A -- you authorise the run --> E["Execution<br/>(limited self-healing)"]
    E -- you approve --> C[Closure report]
    C -- you approve --> F((Done))
```

## What it does

- **Reads requirements** from Markdown, Word, PDF, Excel, Gherkin, OpenAPI and other text formats.
- **Uses four agents:** QA Lead, Test Design, Automation Engineer and Execution. No model ever decides an approval, a limit or the next step.
- **Checks generated code** before you can approve it: allow-listed imports, no shell commands, no skipped tests, no hard-coded credentials.
- **Runs and classifies tests.** Script problems get at most two repair attempts. A real assertion failure is reported as a potential defect and is never "healed".
- **Keeps traceability** from requirement to test case to script to result, in SQLite.
- **Exports reports** as HTML, PDF, JSON, CSV, XLSX and JUnit, plus defect drafts.
- **Re-runs approved scripts** for regression without using AI.

**Built with:** Python, CrewAI, Streamlit, SQLite, Playwright and pytest.

## Quick start

You need Python 3.11 to 3.13.

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
playwright install chromium                            # browser used by the generated tests
cp .env.example .env                                   # add your LLM provider, model and key; never commit it
stlc doctor                                            # checks the setup, never prints secrets
streamlit run app.py
```

Only the AI steps need an LLM key (a free tier works). Without one you can still import and edit requirements and look around the app.

To try it, import `samples/vikunja/vikunja_stlc_requirements.md`: requirements for the open-source [Vikunja](https://vikunja.io) task manager.

![Requirements imported from the sample file](docs/images/requirements.png)

## Tests

```bash
ruff check .
pytest
```

The suite needs no API key: a scripted stand-in replaces the LLM. Result on Python 3.11, 3.12 and 3.13: **376 passed, 1 skipped** (the skipped test needs a real key). GitHub Actions runs it on pushes and pull requests to `main`.

## Limitations

- **Not covered by the tests:** calls to a real LLM, and test runs against a real target application. The quality of the generated tests depends on the model.
- **Not a sandbox.** Approved scripts run on your machine as your user. Read them before you approve, use disposable test accounts and only test systems you are allowed to test.
- No scanned PDFs (no OCR), no performance, security or mobile testing, and one local user at a time.

## More detail

- [User guide](docs/user-guide.md): LLM settings, requirement files, regression runs and sessions
- [Architecture and safety](docs/architecture.md): workflow states, limits, agents, data model and design decisions

## About

A portfolio project by Moaz Bakry, built with help from Claude Code.

## License

[MIT](LICENSE)
