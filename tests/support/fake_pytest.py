"""Stand-in for `python -m pytest` used by the runner tests (injected via RestrictedRunner(command_prefix=...)).

It reads the generated test files and decides each outcome from a marker comment inside the test body, then writes a junit.xml in
the same shape real pytest writes. State for flaky simulation lives in <artifacts>/fake_state.json.
"""
import json
import re
import sys
from pathlib import Path
from xml.sax.saxutils import quoteattr

args = sys.argv[1:]
junit = next(a.split("=", 1)[1] for a in args if a.startswith("--junitxml="))
nodes = [a for a in args if "::" in a]
cwd = Path.cwd()
state_file = cwd.parents[2] / "fake_state.json"
state = json.loads(state_file.read_text()) if state_file.exists() else {}
override_file = cwd.parents[2] / "fake_override.json"          # {function: kind}: how the "application" behaves NOW, whatever the script says
override = json.loads(override_file.read_text()) if override_file.exists() else {}
cases, failures = [], 0
for node in nodes:
    rel, func = node.split("::")
    text = (cwd / rel).read_text()
    chunk = next((c for c in re.split(r"(?m)^(?=@pytest\.mark\.testcase)", text) if re.search(rf"def {func}\(", c)), "")
    mk = re.search(r"# FAKE: (\w+)", chunk)
    kind = override.get(func, mk.group(1) if mk else "pass")
    classname = rel[:-3].replace("/", ".")
    body, outcome = "", "passed"
    if kind == "assert_fail":
        outcome, body = "failed", '<failure message="assert 200 == 201">tests/x.py:5: in %s\n    assert r.status_code == 201\nE   assert 200 == 201</failure>' % func
    elif kind == "assert_after_repair":           # a script error whose "repair" only exposes an assertion (e.g. guessed response shape)
        if "BROKEN" in chunk:
            outcome, body = "failed", '<failure message="AttributeError: \'str\' object has no attribute \'get\'">E   AttributeError: \'str\' object has no attribute \'get\'</failure>'
        else:
            outcome, body = "failed", '<failure message="AssertionError: assert \'API Test Project\' in [\'items\', \'total\']">E   AssertionError: assert \'API Test Project\' in [\'items\', \'total\']</failure>'
        import os
        ev = Path(os.environ.get("STLC_EVIDENCE_DIR", ""))
        if str(ev):
            ev.mkdir(parents=True, exist_ok=True)
            (ev / (re.sub(r"[^a-z0-9]+", "-", func.lower()).strip("-") + ".http.txt")).write_text(
                'GET http://localhost:3456/api/v1/projects\n-> 200\n{"items": [{"id": 7, "title": "API Test Project"}], "total": 1}')
    elif kind in ("script_error", "weaken", "unfixable") and ("BROKEN" in chunk or kind == "unfixable"):
        outcome, body = "failed", '<failure message="NameError: name \'locator_x\' is not defined">E   NameError: name \'locator_x\' is not defined</failure>'
    elif kind == "flaky" and "FLAKY_TIMING" in chunk:
        n = state.get(func, 0)
        state[func] = n + 1
        if n % 2 == 0:
            outcome, body = "failed", '<failure message="AssertionError: Locator expected to be visible">E   AssertionError: Locator expected to be visible\nE   waiting for get_by_text(&quot;ok&quot;)</failure>'
    elif kind == "env_error":
        outcome, body = "failed", '<failure message="Error: Page.goto: net::ERR_CONNECTION_REFUSED at http://localhost:3456/">net::ERR_CONNECTION_REFUSED</failure>'
    elif kind == "skipped":
        outcome, body = "skipped", '<skipped message="not applicable">skipped</skipped>'
    if outcome == "failed" and kind in ("script_error", "weaken", "unfixable"):
        import os
        ev = Path(os.environ.get("STLC_EVIDENCE_DIR", ""))
        if str(ev):
            ev.mkdir(parents=True, exist_ok=True)
            (ev / (re.sub(r"[^a-z0-9]+", "-", func.lower()).strip("-") + ".aria.txt")).write_text("URL: http://localhost:3456/login\n\n- heading \"Login\"\n- textbox \"Username\"")
    failures += outcome == "failed"
    cases.append(f'<testcase classname={quoteattr(classname)} name={quoteattr(func)} time="0.01">{body}</testcase>')
state_file.write_text(json.dumps(state))
Path(junit).write_text(f'<?xml version="1.0"?><testsuites><testsuite name="pytest" tests="{len(cases)}" failures="{failures}">{"".join(cases)}</testsuite></testsuites>')
print(f"fake pytest ran {len(cases)} test(s) with secret-ish value hunter2hunter in output")   # lets tests prove redaction
sys.exit(1 if failures else 0)
