"""Regression tests for the automation phase blockers seen in a real run against Vikunja:

1. every repair was rejected because the agent answered with only the fixed function and the guard read that as "tests removed";
2. tests sharing one broken login step were repaired one by one, each from a different starting point;
3. AI-written login code used get_by_label("Password"), which also matches the "Show the password" toggle (strict mode violation).
"""
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import execute_all
from stlc.agents.gateway import hand_written_login_problems, per_minute_wait, repair_problems
from stlc.domain import models as m
from stlc.domain.enums import ExecutionHealth as H, RepairStatus, TestOutcome as O
from stlc.services.automation.merge import is_partial, merge_function_edits
from stlc.services.automation.static_checks import diff_guard
from stlc.services.automation.workspace import CONFTEST, PYTEST_INI
from stlc.services.execution.classifier import classify
from stlc.services.execution.loop import error_signature
from support.fake_gateway import FakeGateway
from support.fake_webapp import FakeWebApp

FILE = '''import pytest
from playwright.sync_api import expect


@pytest.mark.testcase("TC-001")
def test_a(page, env):
    page.get_by_label("Password").fill(env("STLC_TEST_PASSWORD"))
    expect(page.get_by_text("A")).to_be_visible()


@pytest.mark.testcase("TC-002")
def test_b(page, env):
    page.get_by_label("Password").fill(env("STLC_TEST_PASSWORD"))
    expect(page.get_by_text("B")).to_be_visible()
'''

FRAGMENT = '''import re

@pytest.mark.testcase("TC-001")
def test_a(page, env):
    page.locator("input[type=password]").fill(env("STLC_TEST_PASSWORD"))
    expect(page.get_by_text("A")).to_be_visible()
'''


# ---------------------------------------------------------------- 1. splice a function-only repair into the full file
def test_function_only_repair_is_spliced_not_treated_as_the_whole_file():
    assert is_partial(FILE, FRAGMENT)
    merged = merge_function_edits(FILE, FRAGMENT)
    assert 'page.locator("input[type=password]")' in merged and "def test_b(" in merged       # test_b kept untouched
    assert merged.count('get_by_label("Password")') == 1 and "import re" in merged
    assert not diff_guard({"t.py": FILE}, {"t.py": merged}).has_blocker
    assert merge_function_edits(FILE, FILE) == FILE                                         # a complete file is taken as-is


def test_repair_guardrail_accepts_fragments_but_flags_real_violations():
    req = m.RepairRequest(repair_request_id="REP-1", failure_category=H.AUTOMATION_SCRIPT_ERROR, summary="s", test_case_id="TC-001",
                          automation_id="AUT-001", automation_version=1, run_id="RUN-1", script_path="tests/t.py", file_content=FILE)
    ok = m.AutomationRepairDraft(status=RepairStatus.REPAIRED, changed_files=[m.DraftFile(path="tests/t.py", content=FRAGMENT)])
    assert repair_problems(req, ok) == []
    weakened = FRAGMENT.replace('    expect(page.get_by_text("A")).to_be_visible()\n', "    pass\n")
    bad = m.AutomationRepairDraft(status=RepairStatus.REPAIRED, changed_files=[m.DraftFile(path="tests/t.py", content=weakened)])
    assert any("assertions" in p for p in repair_problems(req, bad))
    other = m.AutomationRepairDraft(status=RepairStatus.REPAIRED, changed_files=[m.DraftFile(path="conftest.py", content="x = 1")])
    assert any("only tests/t.py" in p for p in repair_problems(req, other))


# ---------------------------------------------------------------- 2. same cause -> one repair; partial answers now succeed end to end
def test_shared_failure_is_repaired_once_and_partial_answers_are_spliced(make):
    gw = FakeGateway(behaviors={0: "script_error", 1: "script_error", 2: "pass", 3: "pass"})
    gw.partial_repairs = True
    ctx, orch, gw = make(gateway=gw)
    out = ctx.store.load(execute_all(ctx, orch).outcome)
    by = {r.test_case_id: r.status for r in out.final_results}
    assert by == {"TC-001": O.PASSED, "TC-002": O.PASSED, "TC-003": O.PASSED, "TC-004": O.PASSED}
    assert gw.calls.count("repair") == 1                                          # one shared repair, not one per test
    req = gw.repair_requests[0]
    assert req.related_test_case_ids == ["TC-002"] and req.file_content and "def test_tc_004" in req.file_content
    assert sorted(h.test_case_id for h in out.repair_history) == ["TC-001", "TC-002"]
    assert all(h.status == RepairStatus.REPAIRED for h in out.repair_history)


def test_error_signature_ignores_durations_but_not_the_locator():
    def res(trace):
        return m.TestExecutionResult(test_case_id="TC-1", status=O.BLOCKED, stack_trace=trace, error_summary="Automation script error")
    a = res('E   playwright._impl._errors.Error: Locator.fill: Error: strict mode violation: get_by_label("Password") resolved to 2 elements')
    b = res('E   playwright._impl._errors.Error: Locator.fill: Error: strict mode violation: get_by_label("Password") resolved to 2 elements')
    c = res('E   playwright._impl._errors.Error: Locator.fill: Error: strict mode violation: get_by_label("Title") resolved to 2 elements')
    assert error_signature(a) == error_signature(b) != error_signature(c)
    t1, t2 = res("E   TimeoutError: Locator.click: Timeout 10000ms exceeded."), res("E   TimeoutError: Locator.click: Timeout 9000ms exceeded.")
    assert error_signature(t1) == error_signature(t2)


# ---------------------------------------------------------------- 3. app-owned login instead of AI-guessed login locators
def test_generation_guardrail_rejects_hand_written_login_once():
    titles = {"TC-001": "Create a project", "TC-002": "Login with a wrong password"}
    code = FILE.replace('"TC-002"', '"TC-002"')
    problems = hand_written_login_problems("tests/t.py", code, titles)
    assert any("test_a logs in by hand" in p for p in problems)
    assert any("test_b: get_by_label('Password') is ambiguous" in p for p in problems)   # a login test may log in, but not with that locator
    good = 'import pytest\n\n@pytest.mark.testcase("TC-001")\ndef test_a(logged_in_page):\n    assert logged_in_page.url\n'
    assert hand_written_login_problems("tests/t.py", good, titles) == []


def test_login_failures_are_configuration_errors_not_repairable_script_errors():
    for msg in ("STLC_LOGIN_FAILED: the login form is still shown", "STLC_LOGIN_FORM_NOT_FOUND: no password field"):
        r = classify("failed", "Failed", msg, msg)
        assert (r.health, r.eligible_for_repair) == (H.TEST_DATA_ERROR, False)


def test_conftest_provides_logged_in_page():
    import ast
    ast.parse(CONFTEST)
    assert "def logged_in_page(page)" in CONFTEST and "input[type=password]" in CONFTEST


def test_per_minute_rate_limit_waits_but_daily_quota_does_not():
    assert per_minute_wait(RuntimeError("429 RESOURCE_EXHAUSTED quotaId: GenerateRequestsPerMinutePerProjectPerModel-FreeTier, retryDelay: 37s")) == 39
    assert per_minute_wait(RuntimeError("429 RESOURCE_EXHAUSTED rate limit per minute")) == 62
    assert per_minute_wait(RuntimeError("429 RESOURCE_EXHAUSTED GenerateRequestsPerDayPerProjectPerModel-FreeTier")) is None
    assert per_minute_wait(RuntimeError("429 RESOURCE_EXHAUSTED quota")) is None


# ---------------------------------------------------------------- real Chromium: the exact failure from the Vikunja run, and the fix
def _chromium_ok() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _chromium_ok(), reason="Playwright Chromium is not installed (playwright install chromium)")
def test_logged_in_page_works_where_get_by_label_password_fails(tmp_path):
    app = FakeWebApp(password="pw-123456", show_password_toggle=True)
    try:
        (tmp_path / "conftest.py").write_text(CONFTEST)
        (tmp_path / "pytest.ini").write_text(PYTEST_INI)
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_login.py").write_text(
            'import pytest\nfrom playwright.sync_api import expect\n\n'
            '@pytest.mark.testcase("TC-001")\ndef test_ai_guessed_login(page, env):\n    page.goto("/")\n'
            '    page.get_by_label("Username").fill(env("STLC_TEST_USERNAME"))\n'
            '    page.get_by_label("Password").fill(env("STLC_TEST_PASSWORD"))\n'
            '    expect(page.get_by_role("heading", name="Dashboard")).to_be_visible()\n\n'
            '@pytest.mark.testcase("TC-002")\ndef test_fixture_login(logged_in_page):\n'
            '    expect(logged_in_page.get_by_role("heading", name="Dashboard")).to_be_visible()\n')
        env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "STLC_TEST_USERNAME": app.user, "STLC_TEST_PASSWORD": "pw-123456"}
        proc = subprocess.run([sys.executable, "-m", "pytest", "-q", f"--base-url={app.url}", "-rA"], cwd=tmp_path, env=env,
                              capture_output=True, text=True, timeout=180, check=False)
        out = proc.stdout + proc.stderr
        assert "PASSED tests/test_login.py::test_fixture_login" in out, out[-3000:]
        assert "FAILED tests/test_login.py::test_ai_guessed_login" in out and "strict mode violation" in out, out[-3000:]

        (tmp_path / "tests" / "test_login.py").write_text(
            'from playwright.sync_api import expect\n\ndef test_wrong_password_is_reported(logged_in_page):\n    pass\n')
        env["STLC_TEST_PASSWORD"] = "wrong-password"
        proc = subprocess.run([sys.executable, "-m", "pytest", "-q", f"--base-url={app.url}", "-rA"], cwd=tmp_path, env=env,
                              capture_output=True, text=True, timeout=180, check=False)
        assert "STLC_LOGIN_FAILED" in proc.stdout + proc.stderr
    finally:
        app.close()


# ---------------------------------------------------------------- API tests: real responses as evidence, response shapes in the spec summary
def test_openapi_summary_states_list_envelopes_and_created_types():
    import yaml
    from stlc.services.ingestion.parsers import summarize_openapi
    spec = yaml.safe_load((Path(__file__).parents[1] / "samples" / "vikunja" / "vikunja-api-v2-openapi.yaml").read_text())
    lines = {l.split(" - ")[0]: l for l in summarize_openapi(spec).splitlines() if l.startswith("- ")}
    assert lines["- GET /projects"].endswith("returns: 200 -> {items: [Project], page, per_page, total, total_pages}")
    assert lines["- GET /projects/{project}/tasks"].endswith("returns: 200 -> {items: [Task], page, per_page, total, total_pages}")
    assert lines["- POST /projects"].endswith("returns: 201 -> Project")


def test_assertion_that_appears_only_after_a_repair_is_not_reported_as_a_defect(make):
    gw = FakeGateway(behaviors={0: "assert_after_repair", 1: "pass", 2: "pass", 3: "pass"})
    ctx, orch, gw = make(gateway=gw)
    out = ctx.store.load(execute_all(ctx, orch).outcome)
    r = next(x for x in out.final_results if x.test_case_id == "TC-001")
    assert (r.status, r.execution_health) == (O.BLOCKED, H.AUTOMATION_SCRIPT_ERROR) and "after an AI repair" in r.error_summary
    assert "POTENTIAL_APPLICATION_DEFECT" not in [i.category for i in out.unresolved_issues]
    assert out.totals.failed == 0
    assert '"items"' in gw.repair_requests[0].http_log                      # the repair agent sees the REAL response body


@pytest.mark.skipif(not _chromium_ok(), reason="pytest-playwright needs Chromium")
def test_failing_api_test_leaves_its_real_http_exchanges_as_evidence(tmp_path):
    app = FakeWebApp()
    try:
        (tmp_path / "conftest.py").write_text(CONFTEST)
        (tmp_path / "pytest.ini").write_text(PYTEST_INI)
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_api.py").write_text(
            'def test_list(api_client):\n    r = api_client.post("/login", json={"title": "x"})\n    assert r.json() == []\n')
        ev = tmp_path / "evidence"
        env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "STLC_API_BASE_URL": app.url, "STLC_EVIDENCE_DIR": str(ev)}
        subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120, check=False)
        log = (ev / "test-list.http.txt").read_text()
        assert f"POST {app.url}/login" in log and '"title"' in log and "-> 303" in log
    finally:
        app.close()


# ---------------------------------------------------------------- classifier truth table (reviewer-supplied cases L01-L12)
CLASSIFIER_CASES = [
    ("L01", "TimeoutError", 'playwright._impl._errors.TimeoutError: Locator.click: Timeout 30000ms exceeded.\nwaiting for locator("#add-tsk-btn")', O.BLOCKED, H.AUTOMATION_SCRIPT_ERROR),
    ("L02", "AssertionError", "assert 500 == 200", O.FAILED, H.OK),
    ("L03", "NameError", "NameError: name 'base_url' is not defined", O.BLOCKED, H.AUTOMATION_SCRIPT_ERROR),
    ("L04", "Error", "playwright._impl._errors.Error: net::ERR_CONNECTION_REFUSED at http://localhost:3456/login", O.BLOCKED, H.ENVIRONMENT_ERROR),
    ("L05", "Error", 'playwright._impl._errors.Error: strict mode violation: locator("button") resolved to 4 elements', O.BLOCKED, H.AUTOMATION_SCRIPT_ERROR),
    ("L06", "AssertionError", "assert 'Task created' in 'Task not saved'", O.FAILED, H.OK),
    ("L07", "ModuleNotFoundError", "ModuleNotFoundError: No module named 'pytest_playwright'", O.BLOCKED, H.ENVIRONMENT_ERROR),
    ("L08", "AssertionError", "assert 3 == 2", O.FAILED, H.OK),
    ("L09", "TimeoutError", 'playwright._impl._errors.TimeoutError: Page.goto: Timeout 30000ms exceeded.\nnavigating to "http://localhost:3456/"', O.BLOCKED, H.ENVIRONMENT_ERROR),
    ("L10", "AssertionError", "assert 403 == 200", O.BLOCKED, H.TEST_DATA_ERROR),
    ("L11", "Error", "playwright._impl._errors.Error: Element is not attached to the DOM", O.BLOCKED, H.AUTOMATION_SCRIPT_ERROR),
    ("L12", "AssertionError", "assert 'Buy milk' == 'buy milk'", O.FAILED, H.OK),
]


@pytest.mark.parametrize("cid,err_type,text,outcome,health", CLASSIFIER_CASES, ids=[c[0] for c in CLASSIFIER_CASES])
def test_classifier_truth_table(cid, err_type, text, outcome, health):
    r = classify("failed", err_type, text.splitlines()[0], "E   " + text.replace("\n", "\nE   "))
    assert (r.outcome, r.health) == (outcome, health), r.summary
    assert r.eligible_for_repair == (health == H.AUTOMATION_SCRIPT_ERROR)


def test_detached_element_is_rerun_and_missing_test_module_stays_a_script_error():
    assert classify("failed", "Error", "Error: Element is not attached to the DOM", "").verify_by_rerun   # timing: confirm by rerun first
    r = classify("failed", "ModuleNotFoundError", "ModuleNotFoundError: No module named 'helpers'", "")
    assert (r.health, r.eligible_for_repair) == (H.AUTOMATION_SCRIPT_ERROR, True)                      # the TEST imports a missing module
    r = classify("failed", "ModuleNotFoundError", "ModuleNotFoundError: No module named 'playwright.sync_api'", "")
    assert r.health == H.ENVIRONMENT_ERROR
