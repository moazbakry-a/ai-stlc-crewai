"""AST-based static checks for AI-generated test code (untrusted) and the assertion-preserving diff guard for repairs."""
from __future__ import annotations

import ast
import difflib
import re
import warnings
from collections import Counter
from urllib.parse import urlparse

from ...domain import models as m
from ...domain.enums import ValidationLevel as L
from ..redaction import find_hardcoded_credentials
from .assertions import checks_in, module_fixed_names, test_functions
from .code_policy import check_code_policy, constant_text, import_aliases, resolve
from .code_policy import dotted as _dotted

_URL = re.compile(r"https?://[^\s\"'<>)]+", re.I)
_NUMERIC_ID = re.compile(r"/\d+(?:[/?#]|$)")
PROVIDED_FIXTURES = {"page", "env", "api_client", "base_url", "web_base_url", "api_base_url", "cleanup"}


def extract_function_map(code: str) -> tuple[list[m.FunctionMap], list[str]]:
    """Authoritative mapping read from @pytest.mark.testcase("TC-001", ...) decorators -> (maps, unmapped test functions)."""
    tree = ast.parse(code)
    maps: list[m.FunctionMap] = []
    unmapped: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            ids: list[str] = []
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call) and _dotted(dec.func).endswith("mark.testcase"):
                    ids += [a.value for a in dec.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            if ids:
                maps.append(m.FunctionMap(test_function=node.name, test_case_ids=ids))
            else:
                unmapped.append(node.name)
    return maps, unmapped


def _check_urls(path: str, tree: ast.Module, allowed_hosts: set[str], v: m.ValidationResult) -> None:
    """Hosts of every URL the file spells out, including one that is put together from fixed parts ("http" + "://x")."""
    seen: set[tuple[int, str]] = set()
    for node in ast.walk(tree):
        text = constant_text(node) if isinstance(node, (ast.Constant, ast.BinOp, ast.JoinedStr)) else None
        for url in _URL.findall(text or ""):
            try:
                host = urlparse(url).hostname or ""
            except ValueError:
                host = "?"
            line = getattr(node, "lineno", 0)
            if host not in allowed_hosts and (line, host) not in seen:
                seen.add((line, host))
                v.add(L.BLOCKER, "CODE_HOST", f"{path}:{line}: URL host '{host}' is not a configured target.", path)


def _check_style(path: str, tree: ast.Module, v: m.ValidationResult) -> None:
    aliases = import_aliases(tree)[0]
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and (name := resolve(node.func, aliases)).endswith(("time.sleep", "wait_for_timeout")):
            v.add(L.WARNING, "CODE_SLEEP", f"{path}:{node.lineno}: arbitrary wait '{name}'; prefer web-first assertions.", path)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith(("/", "http")) and _NUMERIC_ID.search(node.value):
            v.add(L.WARNING, "CODE_HARDCODED_ID", f"{path}:{node.lineno}: hard-coded numeric ID in URL '{node.value[:60]}' - create the resource in the test and use the returned ID.", path)
        if isinstance(node, ast.FunctionDef) and node.name in PROVIDED_FIXTURES and any("fixture" in _dotted(d.func if isinstance(d, ast.Call) else d) for d in node.decorator_list):
            v.add(L.WARNING, "CODE_FIXTURE_OVERRIDE", f"{path}:{node.lineno}: redefines the provided fixture '{node.name}'; use the one from conftest.py.", path)


def _check_assertions(path: str, tree: ast.Module, v: m.ValidationResult) -> None:
    """A test must be able to fail. One useless check next to real ones is a warning; a test with nothing else is blocked."""
    module_names = module_fixed_names(tree)
    for name, fn in test_functions(tree).items():
        checks = checks_in(fn, module_names)
        useless = [c for c in checks if c.strength == 0]
        if not checks:
            v.add(L.BLOCKER, "CODE_NO_ASSERTION", f"{path}::{name} contains no assertion.", path)
        elif len(useless) == len(checks):
            v.add(L.BLOCKER, "CODE_NO_ASSERTION", f"{path}:{useless[0].line}: {name} can never fail: its only assertion does not count because {useless[0].reason}.", path)
        else:
            for c in useless:
                v.add(L.WARNING, "CODE_USELESS_ASSERTION", f"{path}:{c.line}: this assertion in {name} does not count because {c.reason}.", path)
            if not any(c.strength == 2 for c in checks):
                c = next(c for c in checks if c.strength == 1)
                v.add(L.WARNING, "CODE_CONDITIONAL_ASSERTION", f"{path}:{c.line}: {name} may pass without checking anything: {c.reason}.", path)
            if all(c.generic for c in checks if c.strength):
                v.add(L.WARNING, "CODE_GENERIC_ASSERTION", f"{path}:{checks[0].line}: {name} only checks that the page body exists, which is true for every page.", path)


def run_static_checks(files: dict[str, str], allowed_hosts: set[str], *, check_installed: bool = True) -> m.ValidationResult:
    v = m.ValidationResult()
    for path, code in files.items():
        if not re.fullmatch(r"tests/[A-Za-z0-9_\-/]*test_[A-Za-z0-9_\-]+\.py", path):
            v.add(L.BLOCKER, "CODE_PATH", f"{path}: generated tests must live in tests/test_*.py.", path)
            continue
        try:
            with warnings.catch_warnings():                    # the checked code's own warnings do not belong in the app's log
                warnings.simplefilter("ignore")
                tree = ast.parse(code, filename=path)
                compile(code, path, "exec")
        except (SyntaxError, ValueError) as e:                 # ValueError: the text contains a NUL byte
            v.add(L.BLOCKER, "CODE_SYNTAX", f"{path}:{getattr(e, 'lineno', 0)}: {getattr(e, 'msg', e)}", path)
            continue
        check_code_policy(path, tree, v, check_installed=check_installed)
        _check_urls(path, tree, allowed_hosts, v)
        _check_style(path, tree, v)
        for line_no, line in find_hardcoded_credentials(code):
            v.add(L.BLOCKER, "CODE_HARDCODED_CREDENTIAL", f"{path}:{line_no}: hard-coded credential: {line}", path)
        maps, unmapped = extract_function_map(code)
        for fn in unmapped:
            v.add(L.BLOCKER, "CODE_UNMAPPED_TEST", f"{path}::{fn} has no @pytest.mark.testcase(...) mapping.", path)
        if not maps and not unmapped:
            v.add(L.BLOCKER, "CODE_NO_TESTS", f"{path} contains no test_ functions.", path)
        _check_assertions(path, tree, v)
    return v


def diff_guard(old_files: dict[str, str], new_files: dict[str, str]) -> m.ValidationResult:
    """Repairs may not weaken assertions, delete/skip tests, or change which test case a function verifies."""
    v = m.ValidationResult()
    for path, new in new_files.items():
        old = old_files.get(path)
        if old is None:
            v.add(L.BLOCKER, "REPAIR_NEW_FILE", f"{path}: a repair may not add new files.", path)
            continue
        try:
            old_tree, new_tree = ast.parse(old), ast.parse(new)
        except (SyntaxError, ValueError):
            continue   # syntax errors are reported by run_static_checks
        fo, fn = test_functions(old_tree), test_functions(new_tree)
        names_o, names_n = module_fixed_names(old_tree), module_fixed_names(new_tree)
        for name in fo:
            if name not in fn:
                v.add(L.BLOCKER, "REPAIR_TEST_REMOVED", f"{path}::{name} was removed.", path)
                continue
            before, after = checks_in(fo[name], names_o), checks_in(fn[name], names_n)
            if len(after) < len(before):
                v.add(L.BLOCKER, "REPAIR_ASSERTIONS_REMOVED", f"{path}::{name}: assertions reduced from {len(before)} to {len(after)}.", path)
            elif any(sum(c.strength >= s for c in after) < sum(c.strength >= s for c in before) for s in (1, 2)):
                weak = next((c for c in after if c.strength < 2), None)
                v.add(L.BLOCKER, "REPAIR_ASSERTION_DISABLED", f"{path}::{name}: an assertion no longer decides the result" + (f" (line {weak.line}: {weak.reason})." if weak else "."), path)
            if Counter(c.signature for c in before) - Counter(c.signature for c in after):
                v.add(L.BLOCKER, "REPAIR_ASSERTION_CHANGED", f"{path}::{name}: expected values/matchers of existing assertions were changed.", path)
            if sum(c.generic for c in after) > sum(c.generic for c in before):
                v.add(L.BLOCKER, "REPAIR_ASSERTION_GENERIC", f"{path}::{name}: an assertion now only checks the page body, which is true for every page.", path)
        for name in fn:
            if name not in fo:
                v.add(L.BLOCKER, "REPAIR_TEST_ADDED", f"{path}::{name} is a new test function.", path)
        mo_map = {f.test_function: sorted(f.test_case_ids) for f in extract_function_map(old)[0]}
        mn_map = {f.test_function: sorted(f.test_case_ids) for f in extract_function_map(new)[0]}
        if mo_map != mn_map:
            v.add(L.BLOCKER, "REPAIR_MAPPING_CHANGED", f"{path}: Test Case ID mapping changed.", path)
    return v


def unified_diff(old: dict[str, str], new: dict[str, str]) -> str:
    out = []
    for path in sorted(new):
        out.extend(difflib.unified_diff(old.get(path, "").splitlines(keepends=True), new[path].splitlines(keepends=True),
                                        fromfile=f"a/{path}", tofile=f"b/{path}"))
    return "".join(out)


_TC_ID = re.compile(r"\bTC-\d+\b")


def _norm(text: str) -> str:
    return " ".join(text.casefold().split())


def normalize_testcase_markers(code: str, candidates: dict[str, str]) -> tuple[str, list[str]]:
    """Fix the commonest LLM slip: @pytest.mark.testcase("<title>") instead of ("TC-001").

    A marker value is rewritten ONLY when it unambiguously identifies one approved candidate: it contains exactly one valid candidate ID
    (e.g. "TC-003: Create task"), or it equals a candidate title. Anything else is left alone and will be rejected by validation.
    """
    by_title: dict[str, list[str]] = {}
    for tc_id, title in candidates.items():
        by_title.setdefault(_norm(title), []).append(tc_id)
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code, []
    lines, edits, notes = code.split("\n"), [], []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and _dotted(node.func).endswith("mark.testcase")):
            continue
        for arg in node.args:
            if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)) or arg.value in candidates:
                continue
            ids = {i for i in _TC_ID.findall(arg.value) if i in candidates}
            target = next(iter(ids)) if len(ids) == 1 else (by_title[_norm(arg.value)][0] if len(by_title.get(_norm(arg.value), [])) == 1 else None)
            if target and arg.lineno == arg.end_lineno:
                edits.append((arg.lineno - 1, arg.col_offset, arg.end_col_offset, target, arg.value))
    for row, c0, c1, target, old in sorted(edits, reverse=True):          # rewrite right-to-left so offsets stay valid
        raw = lines[row].encode("utf-8")
        lines[row] = (raw[:c0] + f'"{target}"'.encode("utf-8") + raw[c1:]).decode("utf-8")
        notes.append(f'testcase marker "{old[:60]}" normalised to "{target}"')
    return "\n".join(lines), notes
