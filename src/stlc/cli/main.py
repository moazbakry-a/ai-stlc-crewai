"""Command-line helpers (argparse: standard library, nothing extra to install). The Streamlit dashboard is the main UI."""
from __future__ import annotations

import argparse
import importlib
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
    browsers = Path.home() / ".cache" / "ms-playwright"
    print("  [ok]      Playwright browsers found" if browsers.exists() else "  [MISSING] Playwright browsers   ->  playwright install chromium")
    print(llm_status_message(s))
    bad += bool(llm_config_problems(s)) and 0     # missing LLM config disables AI generation only; not a hard failure
    try:
        from ..flows.context import Context
        ctx = Context.build(s)
        print(f"  [ok]      database writable ({s.db_path})")
        for p in ctx.project.problems(ctx.project.get()):
            print(f"  [todo]    {p}")
    except Exception as e:      # noqa: BLE001
        print(f"  [FAIL]    database: {e}")
        bad += 1
    return 1 if bad else 0


def cmd_status(a) -> int:
    orch = _orch()
    st = orch.state()
    print(f"Status : {st.status.value}\nWaiting: {orch.wait_text(st)}")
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
    for w in parsed.warnings:
        print("warning:", w)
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


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="stlc", description="AI-powered STLC (CrewAI) - helper commands. UI: streamlit run app.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create the local data folder and database").set_defaults(fn=cmd_init)
    sub.add_parser("doctor", help="check dependencies, LLM configuration and settings (never prints secrets)").set_defaults(fn=cmd_doctor)
    sub.add_parser("status", help="show the current workflow state").set_defaults(fn=cmd_status)
    i = sub.add_parser("import-requirements", help="parse a requirements file into the draft")
    i.add_argument("file")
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
    sub.add_parser("validate", help="check database integrity and traceability consistency").set_defaults(fn=cmd_validate)
    b = sub.add_parser("backup", help="write a consistent copy of the SQLite database")
    b.add_argument("dest", nargs="?")
    b.set_defaults(fn=cmd_backup)
    sub.add_parser("export-report", help="(re)export the closure report files").set_defaults(fn=cmd_export)
    args = p.parse_args(argv)
    return int(args.fn(args))


if __name__ == "__main__":
    raise SystemExit(main())
