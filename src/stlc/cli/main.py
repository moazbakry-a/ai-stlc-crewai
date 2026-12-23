"""Command-line helpers (argparse: standard library, nothing extra to install). The Streamlit dashboard is the main UI."""
from __future__ import annotations

import argparse
import importlib
import os
import platform
import sys
from pathlib import Path

from ..config.llm import llm_config_problems, llm_status_message
from ..config.settings import Settings
from ..domain.enums import Decision, Gate


# Heavy imports are lazy on purpose: `stlc doctor` must still run (and explain what is missing) on a broken install.
def _ctx():
    from ..flows.context import Context
    return Context.build(Settings.load())


def _orch(ctx=None):
    from ..flows.orchestrator import Orchestrator
    return Orchestrator(ctx or _ctx())


def cmd_init(a) -> int:
    ctx = _ctx()
    print(f"Initialised local data in {ctx.settings.data_dir.resolve()} (database: {ctx.settings.db_path}).")
    print("Next: copy .env.example to .env, add your LLM key, then run:  streamlit run app.py")
    return 0


def browsers_dir() -> Path:
    """Where `playwright install` puts browsers on this system (the same rules as Playwright's own)."""
    custom = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")
    if custom and custom != "0":
        return Path(custom)
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "ms-playwright"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "ms-playwright"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ms-playwright"


def cmd_doctor(a) -> int:
    s = Settings.load()
    bad = 0
    print(f"Python {platform.python_version()} ({'OK' if (3, 11) <= sys.version_info[:2] < (3, 14) else 'WARNING: 3.11-3.13 recommended'})")
    for mod in ("crewai", "pydantic", "streamlit", "playwright", "pytest", "pytest_playwright", "httpx", "jinja2", "reportlab", "openpyxl", "docx", "pypdf", "yaml"):
        try:
            importlib.import_module(mod)
            print(f"  [ok]      {mod}")
        except ImportError:
            print(f"  [MISSING] {mod}   ->  pip install -e .")
            bad += 1
    browsers = browsers_dir()
    if any(browsers.glob("chromium-*")) or any(browsers.glob("chromium_headless_shell-*")):
        print("  [ok]      Playwright Chromium found")
    else:
        print(f"  [MISSING] Playwright Chromium (looked in {browsers})   ->  playwright install chromium")
        bad += 1
    print(llm_status_message(s))                  # missing LLM settings disable AI generation only: not counted as a failure
    try:
        from ..flows.context import Context
        ctx = Context.build(s)
        print(f"  [ok]      database writable ({s.db_path})")
        for p in ctx.project.problems(ctx.project.get()):
            print(f"  [todo]    {p}")
    except Exception as e:      # noqa: BLE001
        print(f"  [FAIL]    database: {e}")
        bad += 1
    if getattr(a, "live", False):
        bad += _live_llm_check(s)
    return 1 if bad else 0


def _live_llm_check(s: Settings) -> int:
    """ONE tiny real request to the configured model (uses a little of your quota). Never prints the key."""
    if llm_config_problems(s):
        print("  [FAIL]    live LLM check skipped: the LLM is not configured.")
        return 1
    try:
        from ..agents.definitions import configure_crewai_environment
        from ..config.llm import build_llm
        configure_crewai_environment()
        reply = str(build_llm(s).call([{"role": "user", "content": "Reply with the single word OK."}]) or "")
        print(f"  [ok]      live LLM call answered ({len(reply)} characters)")
        return 0
    except Exception as e:      # noqa: BLE001
        from ..agents.gateway import friendly_error
        print(f"  [FAIL]    live LLM call: {friendly_error(e, s.secret_values())}")
        return 1


def cmd_status(a) -> int:
    orch = _orch()
    st = orch.state()
    print(f"Session: {orch.ctx.store.current_session()['name']}\nStatus : {st.status.value}\nWaiting: {orch.wait_text(st)}")
    for name in ("baseline", "readiness", "plan", "design", "automation", "approved_automation", "outcome", "report"):
        ref = getattr(st, name)
        print(f"  {name:20s} {ref.artifact_id + ' v' + str(ref.version) if ref else '-'}")
    if st.last_error:
        print("Last error:", st.last_error)
    return 0


def cmd_import(a) -> int:
    from ..flows.orchestrator import WorkflowError
    from ..services.ingestion.parsers import UnsupportedInput, parse_file
    ctx = _ctx()
    try:
        parsed = parse_file(Path(a.file).name, Path(a.file).read_bytes())
    except (UnsupportedInput, OSError) as e:
        print("Cannot import:", e)
        return 1
    if a.ai:
        try:
            parsed = _orch(ctx).read_with_ai(parsed)
        except WorkflowError as e:
            print("Cannot read it with AI:", e)
            return 1
    for w in parsed.warnings:
        print("warning:", w)
    if a.preview:
        for it in parsed.items:
            print(f"\n{it.title}  [{it.priority.value}]" + ("" if it.acceptance_criteria else "  (no acceptance criteria)"))
            for c in it.acceptance_criteria:
                print("  -", c)
        for t in parsed.skipped:
            print("\nnot taken as a requirement:" if t is parsed.skipped[0] else "", t[:160], sep="\n  " if t is parsed.skipped[0] else "  ")
        print(f"\n{len(parsed.items)} requirement(s), {sum(len(i.acceptance_criteria) for i in parsed.items)} acceptance criteria. Nothing was stored.")
        return 0
    ids = ctx.requirements.add_parsed(parsed)
    print(f"Added {len(ids)} requirement(s) to the draft: {', '.join(ids)}")
    if a.confirm:
        if not a.stakeholder_reviewed:
            print("To confirm the baseline you must pass --stakeholder-reviewed (the requirements were reviewed/approved by a stakeholder).")
            return 1
        try:
            st = _orch(ctx).confirm_baseline(a.reviewer, True)
        except (ValueError, WorkflowError) as e:
            print("Cannot confirm:", e)
            return 1
        print(f"Baseline {st.baseline.artifact_id} v{st.baseline.version} confirmed.")
    return 0


def cmd_advance(a) -> int:
    orch = _orch()
    st = orch.state()
    if st.status.value == "FAILED" and st.failed_from is not None:     # same as the dashboard's Resume button
        print(f"Resuming the failed step {st.failed_from.value} (last error: {st.last_error[:160]})")
        orch.resume_after_failure()
    if orch.run_foreground("cli-advance") is None:
        print("Another job is running (for example in the dashboard). Wait until it finishes, then try again.")
        return 2
    st = orch.state()
    print(f"Stopped at {st.status.value}: {orch.wait_text(st)}")
    return 0 if st.status.value != "FAILED" else 1


def cmd_approve(a) -> int:
    ctx = _ctx()
    orch = _orch(ctx)
    gate = Gate(a.gate)
    ref = ctx.approvals.pending_ref(orch.state(), gate)
    if ref is None:
        print("Nothing is waiting at that gate.")
        return 1
    try:
        st = orch.decide(gate, ref, Decision.REJECTED if a.reject else Decision.APPROVED, a.reviewer, a.comments or "")
    except Exception as e:      # noqa: BLE001
        print("Not recorded:", e)
        return 1
    print(f"Recorded {'REJECTED' if a.reject else 'APPROVED'} for {ref.artifact_id} v{ref.version}; workflow is now {st.status.value}.")
    return 0


def cmd_validate(a) -> int:
    from ..services.validation.consistency import check_integrity
    problems = check_integrity(_ctx().store)
    print("\n".join(problems) if problems else "Integrity check passed: hashes, approvals, references and coverage are consistent.")
    return 1 if problems else 0


def cmd_new_session(a) -> int:
    from ..flows.orchestrator import WorkflowError
    orch = _orch()
    try:
        if a.clear_data:
            if not a.yes and input("This permanently deletes the database, scripts, evidence, uploads and reports. Type CLEAR to continue: ").strip() != "CLEAR":
                print("Cancelled.")
                return 1
            info = orch.start_new_session_and_clear_data(a.reviewer, keep_settings=not a.reset_settings, backup=not a.no_backup)
            print("All data cleared; a new empty session started." + (f" Backup: {info['backup']}" if info["backup"] else ""))
        else:
            orch.start_new_session(a.reviewer, a.name or "")
            print(f"Started {orch.ctx.store.current_session()['name']}. Earlier artifacts stay stored and auditable.")
    except WorkflowError as e:
        print(e)
        return 2
    return 0


def cmd_backup(a) -> int:
    ctx = _ctx()
    dest = Path(a.dest) if a.dest else ctx.settings.data_dir / "backups" / "stlc-backup.sqlite3"
    print("Backup written to", ctx.store.backup(dest))
    return 0


def cmd_export(a) -> int:
    from ..flows.orchestrator import WorkflowError
    try:
        files = _orch().export_reports()
    except WorkflowError as e:
        print(e)
        return 1
    for k, v in files.items():
        print(f"{k:18s} {v}")
    return 0


def cmd_regression(a) -> int:
    """Exit code: 0 every selected test passed, 1 at least one failed, 2 it could not run or some results are inconclusive."""
    from ..flows.orchestrator import WorkflowError
    from ..services.execution.regression import RegressionError
    from ..services.execution.runner import RunnerError
    orch = _orch()
    suites = orch.ctx.regression.approved_suites()
    if not suites:
        print("There is no approved suite yet: approve an execution outcome first.")
        return 2
    try:
        orch.start_regression(suites[0], a.select, a.reviewer, background=False)
    except (RegressionError, RunnerError, WorkflowError) as e:
        print("Not run:", e)
        return 2
    job = orch.ctx.store.last_job() or {}
    if job.get("status") != "DONE":
        print("The run stopped:", job.get("error"))
        return 2
    rep = orch.ctx.regression.history(suites[0])[-1]
    print(f"{rep.regression_id}: {rep.automation_id} v{rep.automation_version} against {rep.target}")
    for c in rep.changes:
        print(f"  {c.test_case_id:10s} {c.before or '-':9s} -> {c.after:9s} {c.change.value.replace('_', ' ').lower()}")
    t = rep.totals
    print(f"{t.passed} passed, {t.failed} failed, {t.blocked} blocked, {t.unstable} unstable, {t.skipped} skipped, {t.not_run} not run")
    return 1 if t.failed else 0 if t.passed == len(rep.selected_test_ids) else 2


def cmd_export_suite(a) -> int:
    from ..flows.orchestrator import WorkflowError
    from ..services.automation.export import ExportError
    try:
        name, data = _orch().suite_zip()
    except (WorkflowError, ExportError) as e:
        print(e)
        return 1
    dest = Path(a.dest or name)
    dest = dest / name if dest.is_dir() else dest
    if dest.exists() and not a.force:
        print(f"{dest} already exists; pass --force to replace it.")
        return 1
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    print(f"Wrote {dest} ({len(data):,} bytes). Unpack it and follow its README.md.")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="stlc", description="AI-powered STLC (CrewAI) - helper commands. UI: streamlit run app.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create the local data folder and database").set_defaults(fn=cmd_init)
    dr = sub.add_parser("doctor", help="check dependencies, LLM configuration and settings (never prints secrets)")
    dr.add_argument("--live", action="store_true", help="also make ONE tiny real call to the configured LLM to prove the key works")
    dr.set_defaults(fn=cmd_doctor)
    sub.add_parser("status", help="show the current workflow state").set_defaults(fn=cmd_status)
    i = sub.add_parser("import-requirements", help="parse a requirements file into the draft")
    i.add_argument("file")
    i.add_argument("--preview", action="store_true", help="only show what is recognised; store nothing")
    i.add_argument("--ai", action="store_true", help="let the configured AI model read free text; every criterion is checked against the file")
    i.add_argument("--confirm", action="store_true", help="also confirm the draft as a baseline")
    i.add_argument("--stakeholder-reviewed", action="store_true", help="declare that a stakeholder reviewed/approved these requirements")
    i.add_argument("--reviewer", default="cli-user")
    i.set_defaults(fn=cmd_import)
    sub.add_parser("advance", help="run automatic workflow steps until a human gate").set_defaults(fn=cmd_advance)
    ap = sub.add_parser("approve", help="record a human approval/rejection for the artifact currently waiting at a gate")
    ap.add_argument("gate", choices=[g.value for g in Gate if g != Gate.BASELINE])
    ap.add_argument("--reject", action="store_true")
    ap.add_argument("--comments", default="")
    ap.add_argument("--reviewer", default="cli-user")
    ap.set_defaults(fn=cmd_approve)
    ns = sub.add_parser("new-session", help="end the current testing session and start a new one (optionally clearing all data)")
    ns.add_argument("--name", help="name of the new session")
    ns.add_argument("--reviewer", default="cli")
    ns.add_argument("--clear-data", action="store_true", help="permanently delete the database, scripts, evidence, uploads and reports")
    ns.add_argument("--no-backup", action="store_true", help="with --clear-data: do not write a database backup first")
    ns.add_argument("--reset-settings", action="store_true", help="with --clear-data: also forget the target/authorisation settings")
    ns.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    ns.set_defaults(fn=cmd_new_session)
    sub.add_parser("validate", help="check database integrity and traceability consistency").set_defaults(fn=cmd_validate)
    b = sub.add_parser("backup", help="write a consistent copy of the SQLite database")
    b.add_argument("dest", nargs="?")
    b.set_defaults(fn=cmd_backup)
    sub.add_parser("export-report", help="(re)export the closure report files").set_defaults(fn=cmd_export)
    rg = sub.add_parser("regression", help="run the latest approved suite again and compare (no AI); exit code 1 when a test fails")
    rg.add_argument("--select", choices=["all", "not_passed", "candidates"], default="all")
    rg.add_argument("--reviewer", default="cli-user")
    rg.set_defaults(fn=cmd_regression)
    ex = sub.add_parser("export-suite", help="write the approved scripts as a standalone pytest project (zip)")
    ex.add_argument("dest", nargs="?", help="file or folder; default: <package>.zip here")
    ex.add_argument("--force", action="store_true", help="replace an existing file")
    ex.set_defaults(fn=cmd_export_suite)
    args = p.parse_args(argv)
    return int(args.fn(args))


if __name__ == "__main__":
    raise SystemExit(main())
