"""AST-based static checks for AI-generated test code (untrusted) and the assertion-preserving diff guard for repairs."""
from __future__ import annotations

import ast
import difflib
import importlib.util
import re
from collections import Counter
from urllib.parse import urlparse

from ...domain import models as m
from ...domain.enums import ValidationLevel as L
from ..redaction import find_hardcoded_credentials

ALLOWED_IMPORTS = {"pytest", "playwright", "httpx", "os", "re", "json", "typing", "pathlib", "datetime", "uuid", "time",
                   "string", "random", "urllib", "base64", "math", "itertools", "collections", "dataclasses"}
THIRD_PARTY = {"pytest", "playwright", "httpx"}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "open", "input", "breakpoint", "globals", "locals", "getattr", "setattr", "delattr"}
ALLOWED_OS_ATTRS = {"environ", "getenv"}
SKIP_NAMES = {"skip", "skipif", "xfail"}
_URL = re.compile(r"https?://[^\s\"'<>)]+", re.I)
_NUMERIC_ID = re.compile(r"/\d+(?:[/?#]|$)")
PROVIDED_FIXTURES = {"page", "env", "api_client", "base_url", "web_base_url", "api_base_url", "cleanup"}


def _dotted(node: ast.AST) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    elif isinstance(node, ast.Call):
        parts.append(_dotted(node.func) + "()")
    return ".".join(reversed(parts))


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


def _assertion_signature(fn: ast.AST) -> tuple[int, Counter, Counter]:
    """(#assertions, matcher-call signature counter, assert-literal signature counter) for one test function."""
    count, matchers, asserts = 0, Counter(), Counter()
    for n in ast.walk(fn):
        if isinstance(n, ast.Assert):
            count += 1
            consts = tuple(sorted(repr(c.value) for c in ast.walk(n.test) if isinstance(c, ast.Constant)))
            ops = tuple(sorted(type(o).__name__ for c in ast.walk(n.test) if isinstance(c, ast.Compare) for o in c.ops))
            asserts[(consts, ops)] += 1
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr.startswith("to_"):
            count += 1
            matchers[(n.func.attr, tuple(ast.dump(a) for a in n.args), tuple(ast.dump(k) for k in n.keywords))] += 1
    return count, matchers, asserts


def _functions(code: str) -> dict[str, ast.AST]:
    return {n.name: n for n in ast.parse(code).body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test_")}


def run_static_checks(files: dict[str, str], allowed_hosts: set[str], *, check_installed: bool = True) -> m.ValidationResult:
    v = m.ValidationResult()
    for path, code in files.items():
        if not re.fullmatch(r"tests/[A-Za-z0-9_\-/]*test_[A-Za-z0-9_\-]+\.py", path):
            v.add(L.BLOCKER, "CODE_PATH", f"{path}: generated tests must live in tests/test_*.py.", path)
            continue
        try:
            tree = ast.parse(code, filename=path)
            compile(code, path, "exec")
        except SyntaxError as e:
            v.add(L.BLOCKER, "CODE_SYNTAX", f"{path}:{e.lineno}: {e.msg}", path)
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                mods = [node.module or ""] if node.level == 0 else ["."]
            else:
                mods = []
            for mod in mods:
                top = mod.split(".")[0]
                if top not in ALLOWED_IMPORTS:
                    v.add(L.BLOCKER, "CODE_IMPORT", f"{path}:{node.lineno}: import of '{mod}' is not on the allow-list.", path)
                elif check_installed and top in THIRD_PARTY and importlib.util.find_spec(top) is None:
                    v.add(L.BLOCKER, "CODE_DEP_MISSING", f"{path}: required package '{top}' is not installed.", path)
            if isinstance(node, ast.Call):
                name = _dotted(node.func)
                if name in FORBIDDEN_CALLS or name.startswith(("subprocess.", "shutil.", "socket.", "sys.")):
                    v.add(L.BLOCKER, "CODE_FORBIDDEN_CALL", f"{path}:{node.lineno}: call to '{name}' is prohibited.", path)
                if name.split(".")[0] == "os" and name.split(".")[1:2] and name.split(".")[1] not in ALLOWED_OS_ATTRS:
                    v.add(L.BLOCKER, "CODE_FORBIDDEN_CALL", f"{path}:{node.lineno}: '{name}' is prohibited (only os.environ/os.getenv).", path)
                if name in ("time.sleep", "page.wait_for_timeout"):
                    v.add(L.WARNING, "CODE_SLEEP", f"{path}:{node.lineno}: arbitrary wait '{name}'; prefer web-first assertions.", path)
                if name.split(".")[-1] in SKIP_NAMES and ("pytest" in name or "mark" in name):
                    v.add(L.BLOCKER, "CODE_SKIP", f"{path}:{node.lineno}: skipping/xfailing tests is prohibited.", path)
            if isinstance(node, ast.Attribute) and _dotted(node).split(".")[:2] == ["pytest", "mark"] and node.attr in SKIP_NAMES:
                v.add(L.BLOCKER, "CODE_SKIP", f"{path}:{node.lineno}: skipping/xfailing tests is prohibited.", path)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith(("/", "http")) and _NUMERIC_ID.search(node.value):
                v.add(L.WARNING, "CODE_HARDCODED_ID", f"{path}:{node.lineno}: hard-coded numeric ID in URL '{node.value[:60]}' - create the resource in the test and use the returned ID.", path)
            if isinstance(node, ast.FunctionDef) and node.name in PROVIDED_FIXTURES and any("fixture" in _dotted(d.func if isinstance(d, ast.Call) else d) for d in node.decorator_list):
                v.add(L.WARNING, "CODE_FIXTURE_OVERRIDE", f"{path}:{node.lineno}: redefines the provided fixture '{node.name}'; use the one from conftest.py.", path)
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for url in _URL.findall(node.value):
                    host = urlparse(url).hostname or ""
                    if host not in allowed_hosts:
                        v.add(L.BLOCKER, "CODE_HOST", f"{path}:{node.lineno}: URL host '{host}' is not a configured target.", path)
        for line_no, line in find_hardcoded_credentials(code):
            v.add(L.BLOCKER, "CODE_HARDCODED_CREDENTIAL", f"{path}:{line_no}: hard-coded credential: {line}", path)
        maps, unmapped = extract_function_map(code)
        for fn in unmapped:
            v.add(L.BLOCKER, "CODE_UNMAPPED_TEST", f"{path}::{fn} has no @pytest.mark.testcase(...) mapping.", path)
        if not maps and not unmapped:
            v.add(L.BLOCKER, "CODE_NO_TESTS", f"{path} contains no test_ functions.", path)
        for name, fn in _functions(code).items():
            if _assertion_signature(fn)[0] == 0:
                v.add(L.BLOCKER, "CODE_NO_ASSERTION", f"{path}::{name} contains no assertion.", path)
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
            fo, fn = _functions(old), _functions(new)
        except SyntaxError:
            continue   # syntax errors are reported by run_static_checks
        for name in fo:
            if name not in fn:
                v.add(L.BLOCKER, "REPAIR_TEST_REMOVED", f"{path}::{name} was removed.", path)
                continue
            co, mo, ao = _assertion_signature(fo[name])
            cn, mn, an = _assertion_signature(fn[name])
            if cn < co:
                v.add(L.BLOCKER, "REPAIR_ASSERTIONS_REMOVED", f"{path}::{name}: assertions reduced from {co} to {cn}.", path)
            if mo - mn or ao - an:
                v.add(L.BLOCKER, "REPAIR_ASSERTION_CHANGED", f"{path}::{name}: expected values/matchers of existing assertions were changed.", path)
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
