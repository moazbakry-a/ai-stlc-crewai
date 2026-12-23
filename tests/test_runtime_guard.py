"""The app-owned conftest stops, at run time, what no static check can see. These tests run the REAL pytest on real files."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from stlc.domain.enums import ExecutionHealth as H, TestOutcome as O
from stlc.services.automation.workspace import CONFTEST, PYTEST_INI
from stlc.services.execution.classifier import classify, classify_collection_failure
from stlc.services.execution.runner import parse_junit
from support.fake_webapp import FakeWebApp
from test_automation_hardening import _chromium_ok

HEAD = "import os, json, httpx, pytest, random, uuid\nfrom collections import namedtuple\nfrom pathlib import Path\n\n"


def run(tmp_path: Path, code: str, app: FakeWebApp, extra_env: dict | None = None):
    """-> ({function: RawResult}, console output). TMPDIR is a sub-folder, so the rest of tmp_path plays the user's own files."""
    suite = tmp_path / "suite"
    (suite / "tests").mkdir(parents=True)
    (tmp_path / "temp").mkdir()
    (suite / "conftest.py").write_text(CONFTEST)
    (suite / "pytest.ini").write_text(PYTEST_INI)
    (suite / "tests" / "test_x.py").write_text(HEAD + code)
    (tmp_path / "secret.txt").write_text("top secret")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "TMPDIR": str(tmp_path / "temp"), "SECRET": str(tmp_path / "secret.txt"),
           "STLC_WEB_BASE_URL": app.url, "STLC_API_BASE_URL": app.url, "PYTHONDONTWRITEBYTECODE": "1", **(extra_env or {})}
    if "PLAYWRIGHT_BROWSERS_PATH" in os.environ:
        env["PLAYWRIGHT_BROWSERS_PATH"] = os.environ["PLAYWRIGHT_BROWSERS_PATH"]
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", f"--base-url={app.url}", "--junitxml=junit.xml", "-o", "junit_family=xunit2", "--tb=short"],
                          cwd=suite, env=env, capture_output=True, text=True, timeout=120, check=False)
    return {r.function: r for r in parse_junit(suite / "junit.xml")}, proc.stdout + proc.stderr


@pytest.fixture
def app():
    a = FakeWebApp()
    yield a
    a.close()


def test_test_code_is_limited_and_ordinary_work_is_not(tmp_path, app):
    results, out = run(tmp_path, '''
def test_allowed(api_client, tmp_path):
    assert api_client.get("/login").status_code == 200
    assert httpx.get(os.environ["STLC_WEB_BASE_URL"] + "/login").status_code == 200
    (tmp_path / "a.txt").write_text("x")
    assert (tmp_path / "a.txt").read_text() == "x" and list(tmp_path.iterdir())
    assert namedtuple("P", "x")(1).x == 1 and "Generated" in (Path(__file__).parents[1] / "conftest.py").read_text()

def test_other_host():
    host = "".join(["evil", ".exam", "ple"])
    httpx.get("http://" + host)

def test_other_address():
    httpx.get("http://" + ".".join(["127", "0", "0", "2"]) + ":9")

def test_read_secret():
    Path(os.environ["SECRET"]).read_text()

def test_write():
    Path(os.environ["SECRET"]).write_text("overwritten")

def test_delete():
    Path(os.environ["SECRET"]).unlink()

def test_program():
    random._os.system("touch " + os.environ["SECRET"] + ".pwned")

def test_environment():
    os.environ["STLC_ALLOWED_HOSTS"] = "evil.example"

def test_swallowed():
    try:
        Path(os.environ["SECRET"]).read_text()
    except Exception:
        pass
''', app)
    assert results["test_allowed"].outcome == "passed", out
    for name in ("other_host", "other_address", "read_secret", "write", "delete", "program", "environment", "swallowed"):
        r = results[f"test_{name}"]
        assert r.outcome == "failed" and "STLC_GUARD_BLOCKED" in r.message + r.trace, (name, r, out[-3000:])
        c = classify(r.outcome, r.err_type, r.message, r.trace)          # a test bug that may be repaired: neither a defect nor an environment problem
        assert (c.outcome, c.health, c.eligible_for_repair) == (O.BLOCKED, H.AUTOMATION_SCRIPT_ERROR, True)
    assert (tmp_path / "secret.txt").read_text() == "top secret" and not (tmp_path / "secret.txt.pwned").exists()
    assert "Exception ignored" not in out and "top secret" not in out


def test_code_that_runs_while_the_file_is_loaded_is_limited_too(tmp_path, app):
    results, out = run(tmp_path, 'DATA = Path(os.environ["SECRET"]).read_text()\n\ndef test_a():\n    assert DATA\n', app)
    assert "STLC_GUARD_BLOCKED" in out and "top secret" not in out
    assert classify_collection_failure(out, "", 2, False).health == H.AUTOMATION_SCRIPT_ERROR


@pytest.mark.skipif(not _chromium_ok(), reason="Playwright Chromium is not installed (playwright install chromium)")
def test_browser_requests_made_by_a_test_stay_on_the_target(tmp_path, app):
    results, out = run(tmp_path, '''
def test_allowed(page, tmp_path):
    page.goto("/login")
    page.screenshot(path=tmp_path / "a.png")
    assert page.request.get("/login").ok and page.title() == "Login"

def test_goto(page):
    page.goto("http" + chr(58) + "//evil.example/")

def test_other_host_without_scheme(page):
    page.goto("//evil.example/")

def test_local_file(page):
    page.goto("file" + "://" + os.environ["SECRET"])

def test_request(page):
    page.request.post("http" + chr(58) + "//evil.example/", data="x")
''', app)
    assert results["test_allowed"].outcome == "passed", out
    for name in ("goto", "other_host_without_scheme", "local_file", "request"):
        assert "STLC_GUARD_BLOCKED" in results[f"test_{name}"].message, (name, out[-3000:])
