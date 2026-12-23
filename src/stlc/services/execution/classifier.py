"""Deterministic failure classification: execution health is separate from test outcome.

A RELIABLE assertion failure is FAILED (a potential application defect) and is never self-healed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ...domain.enums import ExecutionHealth as H, TestOutcome as O

ENV = [r"net::ERR_", r"ERR_CONNECTION", r"ERR_NAME_NOT_RESOLVED", r"httpx\.Connect(Error|Timeout)", r"ConnectionRefused", r"Connection refused",
       r"getaddrinfo failed", r"Name or service not known", r"Executable doesn't exist", r"playwright install", r"missing dependencies to run browsers",
       r"BrowserType\.launch", r"ECONNREFUSED", r"Page\.goto: Timeout", r"Max retries exceeded", r"Temporary failure in name resolution",
       # a package the RUNNER needs is not installed: setup problem, not test code (checked before SCRIPT's ModuleNotFoundError)
       r"No module named '(?:pytest_playwright|playwright|pytest|httpx|_pytest|greenlet)(?:\.[\w.]+)?'"]
DATA = [r"STLC_MISSING_ENV", r"STLC_LOGIN_FAILED", r"STLC_LOGIN_FORM_NOT_FOUND", r"KeyError: ['\"]STLC_"]
SCRIPT = [r"SyntaxError", r"IndentationError", r"\bImportError\b", r"ModuleNotFoundError", r"\bNameError\b", r"UnboundLocalError",
          r"fixture '[^']+' not found", r"strict mode violation", r"has no attribute", r"unexpected keyword argument", r"required positional argument",
          r"object is not callable", r"ERROR collecting", r"Locator\.(click|fill|check|uncheck|select_option|hover|press|type|dblclick|focus|text_content|inner_text|input_value|set_input_files)[^\n]*Timeout",
          r"Page\.(click|fill|check|select_option|hover|press|type|wait_for_selector)[^\n]*Timeout", r"Element is not (visible|enabled|stable)", r"(?:Element is )?not attached to the DOM"]
ASSERT_TYPES = ("AssertionError",)
ASSERT_LIKE = [r"httpx\.HTTPStatusError", r"Client error '\d{3}", r"Server error '\d{3}"]
AMBIGUOUS = [r"\bKeyError\b", r"\bIndexError\b", r"JSONDecodeError", r"\bTypeError\b", r"\bValueError\b"]
AUTH_REJECTED = re.compile(r"assert\s+(40[13])\s*==\s*(\d{3})|Client error '(40[13])")
WRONG_TARGET = re.compile(r"assert\s+(404|405)\s*==\s*(20\d)")
GUARD = re.compile(r"STLC_GUARD_BLOCKED: ([^\n]*)")
TIMING = [r"Timeout", r"waiting for", r"not visible", r"detached", r"not attached"]


@dataclass
class Classification:
    outcome: O
    health: H
    summary: str
    eligible_for_repair: bool = False
    verify_by_rerun: bool = False
    root_cause_hint: str = ""
    confidence: str = "LOW"
    locator_uncertain: bool = False


def _any(patterns: list[str], text: str) -> str | None:
    for p in patterns:
        mt = re.search(p, text)
        if mt:
            return mt.group(0)
    return None


def summarize(message: str, trace: str, limit: int = 300) -> str:
    first = (message or trace or "").strip().splitlines()
    return (first[0] if first else "")[:limit]


def classify(outcome: str, err_type: str, message: str, trace: str) -> Classification:
    text = "\n".join((err_type or "", message or "", trace or ""))
    if outcome == "passed":
        return Classification(O.PASSED, H.OK, "passed")
    if outcome == "skipped":
        return Classification(O.SKIPPED, H.OK, summarize(message, trace) or "skipped")
    summ = summarize(message, trace)
    if (guard := GUARD.search(text)):                         # before ENV: httpx reports a refused connection as a connect error
        return Classification(O.BLOCKED, H.AUTOMATION_SCRIPT_ERROR, f"Stopped by the safety guard: {guard.group(1).strip()[:220]}", eligible_for_repair=True,
                              root_cause_hint="STLC_GUARD_BLOCKED", confidence="HIGH")
    if (hit := _any(DATA, text)):
        return Classification(O.BLOCKED, H.TEST_DATA_ERROR, f"Missing/invalid test data or configuration: {hit}", root_cause_hint=hit, confidence="HIGH")
    if (hit := _any(ENV, text)):
        return Classification(O.BLOCKED, H.ENVIRONMENT_ERROR, f"Environment problem: {hit}", root_cause_hint=hit, confidence="MEDIUM")
    wt = WRONG_TARGET.search(text)
    if wt:                                                    # 404/405 where success was expected: wrong URL/method/ID is far likelier than a product bug
        return Classification(O.BLOCKED, H.AUTOMATION_SCRIPT_ERROR, f"HTTP {wt.group(1)} where {wt.group(2)} was expected: wrong URL, HTTP method, or a resource ID that does not exist "
                              "(hard-coded ID? missing precondition?). Not proven to be an application defect.", eligible_for_repair=True,
                              root_cause_hint=f"HTTP {wt.group(1)}", confidence="MEDIUM")
    mt = AUTH_REJECTED.search(text)
    if mt and not (mt.group(2) in ("401", "403")):          # got 401/403 while expecting something else: credentials/permissions, not a product bug
        code = mt.group(1) or mt.group(3)
        return Classification(O.BLOCKED, H.TEST_DATA_ERROR, f"HTTP {code}: the target rejected the configured credentials/token. Check STLC_API_TOKEN / the test account and its permissions "
                              "(this is not treated as an application defect).", root_cause_hint=f"HTTP {code}", confidence="MEDIUM")
    # assertion failures first: expected-vs-actual mismatches are product behaviour, not script bugs
    is_assertion = (any(t in (err_type or "") or re.search(rf"\b{t}\b", text) for t in ASSERT_TYPES) or _any(ASSERT_LIKE, text)
                    or bool(re.match(r"\s*assert\b", message or "")) or bool(re.search(r"(?m)^E\s+assert\b", text)))   # --tb=short prints plain asserts without the exception name
    script_hit = _any(SCRIPT, text)
    if script_hit and not (is_assertion and not re.search(r"strict mode violation|has no attribute|SyntaxError|NameError|ImportError", script_hit)):
        timing = bool(_any(TIMING, text))
        return Classification(O.BLOCKED, H.AUTOMATION_SCRIPT_ERROR, f"Automation script error: {script_hit}", eligible_for_repair=True,
                              verify_by_rerun=timing, root_cause_hint=script_hit, confidence="MEDIUM")
    if is_assertion:
        uncertain = bool(re.search(r"waiting for|element\(s\) not found|Locator expected", text))
        return Classification(O.FAILED, H.OK, summ or "assertion failed", verify_by_rerun=True,
                              root_cause_hint="assertion mismatch", confidence="MEDIUM", locator_uncertain=uncertain)
    if _any(AMBIGUOUS, text):
        return Classification(O.BLOCKED, H.UNKNOWN_EXECUTION_ERROR, f"Insufficient evidence to classify: {summ}", root_cause_hint=summ)
    return Classification(O.BLOCKED, H.UNKNOWN_EXECUTION_ERROR, f"Unclassified execution error: {summ}", root_cause_hint=summ)


def classify_collection_failure(stdout: str, stderr: str, exit_code: int | None, timed_out: bool) -> Classification:
    """For selected tests that produced no junit result (collection error, crash, timeout)."""
    text = stdout + "\n" + stderr
    if timed_out:
        return Classification(O.BLOCKED, H.UNKNOWN_EXECUTION_ERROR, "The run exceeded the runner timeout.")
    if (guard := GUARD.search(text)):
        return Classification(O.BLOCKED, H.AUTOMATION_SCRIPT_ERROR, f"Stopped by the safety guard: {guard.group(1).strip()[:220]}", eligible_for_repair=True,
                              root_cause_hint="STLC_GUARD_BLOCKED", confidence="HIGH")
    if (hit := _any(ENV, text)):
        return Classification(O.BLOCKED, H.ENVIRONMENT_ERROR, f"Environment problem: {hit}", root_cause_hint=hit)
    if (hit := _any(SCRIPT, text)):
        return Classification(O.BLOCKED, H.AUTOMATION_SCRIPT_ERROR, f"Automation script error during collection: {hit}",
                              eligible_for_repair=True, root_cause_hint=hit, confidence="MEDIUM")
    if "unrecognized arguments" in text:
        return Classification(O.BLOCKED, H.ENVIRONMENT_ERROR, "pytest plugin missing (is pytest-playwright installed?)")
    return Classification(O.BLOCKED, H.UNKNOWN_EXECUTION_ERROR, f"No result produced (exit code {exit_code}).")


def aggregate_attempts(attempts: list[Classification]) -> Classification:
    """attempts[0] is the initial run, the rest are controlled verification reruns of the same test."""
    first = attempts[0]
    if len(attempts) == 1:
        return first
    passes = [a for a in attempts if a.outcome == O.PASSED]
    if passes and len(passes) < len(attempts):
        fail = next(a for a in attempts if a.outcome != O.PASSED)
        return Classification(O.UNSTABLE, H.FLAKY_TEST, f"Inconsistent across {len(attempts)} executions ({len(passes)} passed); first failure: {fail.summary}",
                              eligible_for_repair=True, root_cause_hint=fail.root_cause_hint or "timing/race", confidence="MEDIUM")
    if not passes:
        keys = {(a.outcome, a.health) for a in attempts}
        if len(keys) > 1:      # different failures each time = unstable behaviour but not a pass/fail flip
            return Classification(O.UNSTABLE, H.FLAKY_TEST, "Different failures across reruns: " + "; ".join(a.summary for a in attempts),
                                  eligible_for_repair=True, root_cause_hint="inconsistent failures", confidence="LOW")
        return first.__class__(**{**first.__dict__, "verify_by_rerun": False, "confidence": "HIGH",
                                  "summary": first.summary + f" (reproduced in {len(attempts)}/{len(attempts)} executions)"})
    return first
