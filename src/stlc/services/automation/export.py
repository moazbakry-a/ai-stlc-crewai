"""The approved scripts as a standalone zip: plain pytest + Playwright, usable in any repository or CI without this application."""
from __future__ import annotations

import csv
import io
import zipfile

from ...database.store import Store
from ...domain import models as m
from .package import AutomationService

ENV_HELP = {"STLC_WEB_BASE_URL": "address of the web application, e.g. http://localhost:3456", "STLC_API_BASE_URL": "address of the API, e.g. http://localhost:3456/api/v1",
            "STLC_TEST_USERNAME": "test account", "STLC_TEST_PASSWORD": "password of the test account", "STLC_API_TOKEN": "API token; api_client sends it as a Bearer token",
            "STLC_LOGIN_PATH": "optional: path of the login page (default /)"}


class ExportError(Exception):
    pass


def _readme(pkg: m.AutomationPackage, names: list[str], cases: dict[str, m.TestCase], generated: str) -> str:
    rows = [f"| {t} | {' '.join(cases[t].title.split()) if t in cases else ''} | `{r.file_path}::{f.test_function}` |"
            for r in pkg.records for f in r.functions for t in f.test_case_ids]
    return "\n".join([
        f"# Test suite {pkg.artifact_id} v{pkg.version}", "",
        f"Exported {generated}. Generated with AI assistance, checked and approved by a person before its first run. Plain pytest and Playwright; nothing else is needed.", "",
        "## Run it", "", "Python 3.11 or newer.", "", "```bash", "python -m venv .venv && . .venv/bin/activate", "pip install -r requirements.txt",
        "playwright install chromium", "cp .env.example .env      # then fill in the values", "set -a; . ./.env; set +a", 'pytest --base-url "$STLC_WEB_BASE_URL"', "```", "",
        "In CI, set the same variables as secrets and run the last line. Exit code 0 means every test passed.", "",
        "Run it only against systems you are authorised to test. `conftest.py` stops tests from contacting other hosts, starting programs or",
        "touching files outside pytest's temporary folder; that is a safety net, not a sandbox.", "",
        "## Variables", "", "| Name | Meaning |", "|---|---|", *[f"| `{n}` | {ENV_HELP.get(n, 'read by the tests')} |" for n in names], "",
        "## Tests", "", "| Test case | Title | Function |", "|---|---|---|", *[r.replace("|  |", "| |") for r in rows], ""])


def suite_zip(store: Store, automation: AutomationService, ref: m.ArtifactRef, generated: str) -> bytes:
    pkg: m.AutomationPackage = store.load(ref)
    if bad := automation.verify_integrity(pkg):
        raise ExportError(f"The script files changed since they were validated: {bad}")
    design_rec = store.get_artifact(pkg.design_id, pkg.design_version)
    cases = {t.id: t for t in design_rec.model().test_cases} if design_rec else {}
    names = list(dict.fromkeys(["STLC_WEB_BASE_URL", "STLC_API_BASE_URL", "STLC_TEST_USERNAME", "STLC_TEST_PASSWORD", *pkg.env_var_names]))
    ws = automation.workspace_of(pkg)
    files = {**automation.files_of(pkg), **{name: ws.read(name) for name in pkg.support_files}}
    table = io.StringIO()
    w = csv.writer(table)
    w.writerow(["Test case", "Requirements", "Acceptance criteria", "File", "Function"])
    for r in pkg.records:
        for f in r.functions:
            for t in f.test_case_ids:
                w.writerow([t, " ".join(cases[t].requirement_ids) if t in cases else "", " ".join(cases[t].ac_ids) if t in cases else "", r.file_path, f.test_function])
    files["README.md"] = _readme(pkg, names, cases, generated)
    files["traceability.csv"] = table.getvalue()
    files[".env.example"] = "".join(f"# {ENV_HELP.get(n, 'read by the tests')}\n{n}=\n" for n in names)       # names only, never values
    files[".gitignore"] = ".env\n.venv/\n__pycache__/\ntest-results/\n"
    buf = io.BytesIO()
    root = f"{pkg.artifact_id}_v{pkg.version}"
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(files):
            z.writestr(f"{root}/{name}", files[name])
    return buf.getvalue()
