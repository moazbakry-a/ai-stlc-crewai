"""What AI-generated test code may refer to. Every rule works on RESOLVED names, never on the spelling in the file:

    import os as o; o.system(...)      from os import system; system(...)      run = eval; run(...)

all resolve to the same forbidden thing. Local variables that merely share a builtin's name (`input = page.get_by_label(...)`)
stay allowed, because Python's own scoping rule is applied: a name assigned in a function is local in that whole function.

This is the FIRST line of defence (before a human is asked to authorise a run). The generated conftest installs a second one at
run time (workspace.py), for what no static check can see, such as a URL that is only assembled while the test runs.
"""
from __future__ import annotations

import ast
import importlib.util
from typing import Iterator

from ...domain import models as m
from ...domain.enums import ValidationLevel as L

ALLOWED_IMPORTS = {"pytest", "playwright", "httpx", "os", "re", "json", "typing", "pathlib", "datetime", "uuid", "time",
                   "string", "random", "urllib", "base64", "math", "itertools", "collections", "dataclasses"}
THIRD_PARTY = {"pytest", "playwright", "httpx"}
FORBIDDEN_BUILTINS = {"eval", "exec", "compile", "__import__", "open", "input", "breakpoint", "globals", "locals", "vars",
                      "getattr", "setattr", "delattr", "__builtins__", "__loader__", "__spec__"}
ALLOWED_OS = {"environ", "getenv"}
SKIP_NAMES = {"skip", "skipif", "xfail", "importorskip", "exit"}
# allowed modules expose others as attributes (uuid.os, json.codecs, dataclasses.sys): reaching one of these is never legitimate
SENSITIVE_MODULES = {"os", "sys", "subprocess", "shutil", "socket", "builtins", "importlib", "ctypes", "io", "codecs", "inspect", "types",
                     "pickle", "marshal", "runpy", "pty", "signal", "threading", "multiprocessing", "asyncio", "ssl", "tempfile", "glob",
                     "posix", "nt", "code", "pdb", "gc", "platform", "linecache", "tokenize", "operator", "functools", "contextlib"}
# helpers of allowed modules that run code, start processes or resolve attributes from strings
FORBIDDEN_MEMBERS = {"pytest.main", "pytest.console_main", "pytest.Pytester", "pytest.MonkeyPatch", "typing.get_type_hints",
                     "typing.ForwardRef", "typing.evaluate_forward_ref", "string.Formatter", "httpx.NetRCAuth", "httpx.main",
                     "playwright.sync_api.sync_playwright", "playwright.async_api"}
# interpreter internals: with one of these, any object leads to every loaded module
INTERNAL_ATTRS = {"gi_frame", "gi_code", "cr_frame", "cr_code", "ag_frame", "ag_code", "f_back", "f_globals", "f_locals", "f_builtins",
                  "f_code", "tb_frame", "tb_next", "func_globals", "pluginmanager", "import_plugin", "popen"}
SAFE_DUNDERS = {"__name__", "__doc__"}
INTERNAL_TEXT = ("__import__", "__builtins__", "__globals__", "__subclasses__", "__class__", "__getattribute__")
FILE_METHODS = {"read_text", "read_bytes", "write_text", "write_bytes", "unlink", "rmdir", "mkdir", "symlink_to", "hardlink_to",
                "iterdir", "rglob", "expanduser"}
AMBIGUOUS_FILE_METHODS = {"open", "touch", "chmod", "glob", "home", "cwd"}     # also page-object names (menu.open()): only a Path makes them file access
ENV_WRITERS = {"update", "pop", "popitem", "setdefault", "clear"}
FORBIDDEN_FIXTURES = {"monkeypatch": "it can replace any function, including the app's safety checks",
                      "pytester": "it starts other pytest processes", "testdir": "it starts other pytest processes"}
APP_OWNED = {"_short_default_timeouts", "_restrict_browser_network", "pytest_plugins"}   # redefining one would switch the app's own off
_FUNC = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def dotted(node: ast.AST) -> str:
    """'page.context.close' for an attribute chain; calls inside the chain appear as 'name()'."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    elif isinstance(node, ast.Call):
        parts.append(dotted(node.func) + "()")
    return ".".join(reversed(parts))


def import_aliases(tree: ast.AST) -> tuple[dict[str, str], set[str]]:
    """-> ({name used in the file: what it really is}, names that are modules). `import a.b` binds `a`."""
    names: dict[str, str] = {}
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                bound = a.asname or a.name.split(".")[0]
                names[bound] = a.name if a.asname else bound
                modules.add(bound)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            for a in node.names:
                names[a.asname or a.name] = f"{node.module}.{a.name}"
                if (node.module, a.name) in {("playwright", "sync_api"), ("urllib", "parse"), ("collections", "abc")}:
                    modules.add(a.asname or a.name)
    return names, modules


def resolve(node: ast.AST, aliases: dict[str, str]) -> str:
    name = dotted(node)
    root, _, rest = name.partition(".")
    real = aliases.get(root, root)
    return f"{real}.{rest}" if rest else real


def constant_text(node: ast.AST) -> str | None:
    """The string an expression always evaluates to ("http" + "://x"), or None when it depends on run-time values."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = constant_text(node.left), constant_text(node.right)
        return a + b if a is not None and b is not None else None
    if isinstance(node, ast.JoinedStr):
        parts = [constant_text(v.value if isinstance(v, ast.FormattedValue) else v) for v in node.values]
        return "".join(p for p in parts if p is not None) if all(p is not None for p in parts) else None
    return None


def _args(fn: ast.AST) -> list[ast.arg]:
    a = fn.args  # type: ignore[attr-defined]
    return [*a.posonlyargs, *a.args, *a.kwonlyargs, *([a.vararg] if a.vararg else []), *([a.kwarg] if a.kwarg else [])]


def _own_nodes(fn: ast.AST) -> Iterator[ast.AST]:
    """Nodes that belong to this function's scope: nested functions and classes are other scopes."""
    body = fn.body if isinstance(fn.body, list) else [fn.body]  # type: ignore[attr-defined]
    stack = list(body)
    while stack:
        n = stack.pop()
        yield n
        if not isinstance(n, (*_FUNC, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(n))


def local_names(fn: ast.AST) -> set[str]:
    """Names that are local in the WHOLE function (Python's rule), so they can never mean the builtin of the same name."""
    out, not_local = {a.arg for a in _args(fn)}, set()
    for n in _own_nodes(fn):
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            out.add(n.id)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            out.add(n.name)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
        elif isinstance(n, (ast.Global, ast.Nonlocal)):
            not_local.update(n.names)
    return out - not_local


class _Policy(ast.NodeVisitor):
    def __init__(self, path: str, tree: ast.Module, v: m.ValidationResult, check_installed: bool):
        self.path, self.v, self.check_installed = path, v, check_installed
        self.aliases, self.modules = import_aliases(tree)
        self.scopes: list[set[str]] = []
        self.params: list[set[str]] = []
        self.seen: set[tuple[int, str]] = set()
        self.paths = {t.id for n in ast.walk(tree) if isinstance(n, ast.Assign) and self.has_path(n.value) for t in n.targets if isinstance(t, ast.Name)}

    # ---- helpers
    def block(self, node: ast.AST, code: str, text: str) -> None:
        line = getattr(node, "lineno", 0)
        if (line, code) not in self.seen:                       # one finding per line and rule: `os.system(...)` is one mistake, not three
            self.seen.add((line, code))
            self.v.add(L.BLOCKER, code, f"{self.path}:{line}: {text}", self.path)

    def has_path(self, node: ast.AST) -> bool:
        return any(isinstance(n, ast.Name) and (self.aliases.get(n.id, "").startswith("pathlib") or n.id in getattr(self, "paths", ())) for n in ast.walk(node))

    def is_local(self, name: str) -> bool:
        return any(name in s for s in self.scopes)

    def real(self, node: ast.AST) -> str:
        root = dotted(node).partition(".")[0]
        return dotted(node) if self.is_local(root) else resolve(node, self.aliases)

    def check_reference(self, node: ast.AST, real: str) -> None:
        """`real` is a resolved dotted name that starts at an import."""
        parts = real.split(".")
        if parts[0] not in ALLOWED_IMPORTS:
            self.block(node, "CODE_FORBIDDEN_CALL", f"use of '{real}' is prohibited.")
        elif parts[0] == "os" and len(parts) > 1 and parts[1] not in ALLOWED_OS:
            self.block(node, "CODE_FORBIDDEN_CALL", f"'{'.'.join(parts[:2])}' is prohibited (only os.environ/os.getenv).")
        elif parts[0] == "urllib" and len(parts) > 1 and parts[1] != "parse":
            self.block(node, "CODE_FORBIDDEN_CALL", f"'{real}' is prohibited (only urllib.parse; use api_client for HTTP).")
        elif any(real == f or real.startswith(f + ".") for f in FORBIDDEN_MEMBERS):
            self.block(node, "CODE_FORBIDDEN_CALL", f"'{real}' is prohibited" +
                       (" (use the `page` fixture; the app starts the browser)." if "playwright" in real else "."))
        elif parts[0] in ALLOWED_IMPORTS and any(p in SENSITIVE_MODULES or (p.startswith("_") and not p.startswith("__")) for p in parts[1:]):
            self.block(node, "CODE_FORBIDDEN_CALL", f"'{real}' reaches a module or internals that are not on the allow-list.")
        elif parts[0] == "pytest" and parts[-1] in SKIP_NAMES or "pytest" == parts[0] and any(p in SKIP_NAMES for p in parts[1:]):
            self.block(node, "CODE_SKIP", "skipping/xfailing tests is prohibited.")

    # ---- scopes
    def _function(self, node) -> None:
        for d in getattr(node, "decorator_list", []):
            self.visit(d)
        for default in [*node.args.defaults, *[d for d in node.args.kw_defaults if d is not None]]:
            self.visit(default)                                # evaluated in the enclosing scope
        for annotation in [*[a.annotation for a in _args(node)], getattr(node, "returns", None)]:
            if annotation is not None:                         # an annotation is code that runs when the file is loaded
                self.visit(annotation)
        params = {a.arg for a in _args(node)}
        for name in sorted(params & set(FORBIDDEN_FIXTURES)):
            self.block(node, "CODE_FORBIDDEN_FIXTURE", f"the fixture '{name}' is prohibited: {FORBIDDEN_FIXTURES[name]}.")
        self.scopes.append(local_names(node))
        self.params.append(params)
        for child in node.body if isinstance(node.body, list) else [node.body]:
            self.visit(child)
        self.scopes.pop()
        self.params.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        if node.name in APP_OWNED:
            self.block(node, "CODE_APP_OWNED", f"'{node.name}' is owned by the application and may not be redefined.")
        self._function(node)

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self._function(node)

    # ---- imports
    def _module(self, node: ast.AST, mod: str) -> bool:
        top = mod.split(".")[0]
        if top not in ALLOWED_IMPORTS:
            self.block(node, "CODE_IMPORT", f"import of '{mod}' is not on the allow-list.")
            return False
        if self.check_installed and top in THIRD_PARTY and importlib.util.find_spec(top) is None:
            self.v.add(L.BLOCKER, "CODE_DEP_MISSING", f"{self.path}: required package '{top}' is not installed.", self.path)
        return True

    def visit_Import(self, node: ast.Import) -> None:
        for a in node.names:
            if self._module(node, a.name):
                self.check_reference(node, a.name)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        mod = node.module or "" if node.level == 0 else "."
        if not self._module(node, mod):
            return
        for a in node.names:
            if a.name == "*":
                self.block(node, "CODE_IMPORT", f"'from {mod} import *' hides what is imported; name each import.")
            else:
                self.check_reference(node, f"{mod}.{a.name}")

    # ---- references
    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Store):
            if node.id in APP_OWNED:
                self.block(node, "CODE_APP_OWNED", f"'{node.id}' is owned by the application and may not be redefined.")
            return
        if self.is_local(node.id):
            return
        if node.id in FORBIDDEN_BUILTINS:
            self.block(node, "CODE_FORBIDDEN_CALL", f"use of '{node.id}' is prohibited.")
        elif node.id in self.modules:                          # `x = os` would hide every later use of x from these checks
            self.block(node, "CODE_FORBIDDEN_CALL", f"the module '{node.id}' may not be stored or passed around; use its functions directly.")
        elif node.id in self.aliases:
            self.check_reference(node, self.aliases[node.id])

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr.startswith("__") and node.attr.endswith("__") and node.attr not in SAFE_DUNDERS or node.attr in INTERNAL_ATTRS:
            self.block(node, "CODE_FORBIDDEN_CALL", f"access to the internal attribute '{node.attr}' is prohibited.")
        root: ast.AST = node
        while isinstance(root, ast.Attribute):
            root = root.value
        if isinstance(root, ast.Name):
            if root.id in self.aliases and not self.is_local(root.id):
                self.check_reference(node, resolve(node, self.aliases))
            else:
                self.visit_Name(root)
        else:
            self.visit(root)

    def _text(self, node: ast.AST) -> None:
        text = constant_text(node) or ""
        if hit := next((x for x in INTERNAL_TEXT if x in text), None):
            self.block(node, "CODE_FORBIDDEN_CALL", f"the text '{hit}' refers to interpreter internals and is prohibited.")
        elif text == "executable_path":
            self.block(node, "CODE_FORBIDDEN_CALL", "'executable_path' would start another program instead of the test browser.")

    def visit_Constant(self, node: ast.Constant) -> None:
        self._text(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        self._text(node)
        self.generic_visit(node)

    # ---- statements
    def visit_Subscript(self, node: ast.Subscript) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)) and self.real(node.value) == "os.environ":
            self.block(node, "CODE_ENV_WRITE", "changing environment variables is prohibited (they hold the run's safety settings).")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Attribute):
            attr, receiver = node.func.attr, self.real(node.func.value)
            if receiver == "os.environ" and attr in ENV_WRITERS:
                self.block(node, "CODE_ENV_WRITE", "changing environment variables is prohibited (they hold the run's safety settings).")
            if attr == "add_marker":
                self.block(node, "CODE_SKIP", "adding markers at run time is prohibited (it can skip or xfail tests).")
            # a test may work with files it creates in pytest's tmp_path, or read a file the browser downloaded (download.path())
            temp = any(p & {"tmp_path", "tmp_path_factory"} for p in self.params) or \
                any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "path" for n in ast.walk(node.func.value))
            if (attr in FILE_METHODS or attr in AMBIGUOUS_FILE_METHODS and self.has_path(node.func.value)) and not temp:
                self.block(node, "CODE_FILE_ACCESS", f"file access ('{attr}') is prohibited outside pytest's `tmp_path` fixture.")
            if attr == "save_as" and node.args:
                self._output_path(node, node.args[0])
        for kw in node.keywords:
            if kw.arg == "executable_path":
                self.block(node, "CODE_FORBIDDEN_CALL", "'executable_path' would start another program instead of the test browser.")
            elif kw.arg == "path":
                self._output_path(node, kw.value)
        self.generic_visit(node)

    def _output_path(self, node: ast.AST, value: ast.AST) -> None:
        text = constant_text(value)
        if text and (text.startswith(("/", "\\", "~")) or ".." in text.replace("\\", "/").split("/") or text[1:2] == ":"):
            self.block(node, "CODE_FILE_ACCESS", f"writing to '{text[:60]}' (outside the run folder) is prohibited.")


def check_code_policy(path: str, tree: ast.Module, v: m.ValidationResult, *, check_installed: bool = True) -> None:
    _Policy(path, tree, v, check_installed).visit(tree)
