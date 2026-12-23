"""Which checks in a generated test can really fail it. Counting `assert` keywords is not enough: a check inside try/except, after a
`return`, or comparing two fixed values passes whatever the application does, and the report would then claim coverage that is not there.

Each check gets a strength:
  2  always runs when the test runs
  1  may be stepped over (inside if / for / except, or after a conditional return)
  0  can never fail the test (swallowed, unreachable, or always true)
"""
from __future__ import annotations

import ast
import re
from collections import Counter
from dataclasses import dataclass

_MATCHER = re.compile(r"^(?:not_)?to_(?:be|have|contain|match|pass)(?:_|$)")
_CATCHES_ASSERTIONS = {"Exception", "BaseException", "AssertionError"}
_PAGE_ROOTS = {"body", "html", "*", ":root", "css=body", "css=html", "//body", "//html", "xpath=//body", "xpath=//html"}
_NO_EXPECTED_VALUE = {"to_be_visible", "to_be_attached", "to_be_enabled", "to_be_in_viewport", "not_to_be_empty", "not_to_be_hidden"}
_PURE = {"len", "str", "int", "float", "bool", "abs", "min", "max", "sorted", "tuple", "isinstance"}
_FUNC = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass
class Check:
    node: ast.AST
    kind: str                      # assert | expect | raises
    strength: int
    reason: str = ""               # why the strength is below 2
    signature: tuple = ()          # what is expected, without the locator: repairs may heal locators, not expectations
    generic: bool = False          # looks only at the whole page (<body>), which is always there

    @property
    def line(self) -> int:
        return getattr(self.node, "lineno", 0)


def _name(node: ast.AST) -> str:
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _fixed(node: ast.AST, names: set[str]) -> bool:
    """True when the value is decided by the file alone, not by the application under test."""
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.Name):
        return node.id in names
    if isinstance(node, ast.Call):
        return isinstance(node.func, ast.Name) and node.func.id in _PURE and not node.keywords and all(_fixed(a, names) for a in node.args)
    if isinstance(node, (ast.Compare, ast.BoolOp, ast.BinOp, ast.UnaryOp, ast.JoinedStr, ast.FormattedValue, ast.Tuple, ast.List, ast.Set, ast.Dict)):
        parts = [c for c in ast.iter_child_nodes(node) if isinstance(c, ast.expr)]
        return all(_fixed(c, names) for c in parts)
    return False


def fixed_names(scope: ast.AST) -> set[str]:
    """Names bound exactly once, to an immutable fixed value. Two bindings mean control flow decides (`found = False ... found = True`),
    and a list or dict may be filled later, so neither counts."""
    bound = Counter(n.id for n in ast.walk(scope) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
    bound.update(a.arg for n in ast.walk(scope) if isinstance(n, ast.arguments) for a in [*n.posonlyargs, *n.args, *n.kwonlyargs])
    out: set[str] = set()
    for n in ast.walk(scope):
        if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None:
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            mutable = any(isinstance(c, (ast.List, ast.Dict, ast.Set)) for c in ast.walk(n.value))
            if len(targets) == 1 and isinstance(targets[0], ast.Name) and bound[targets[0].id] == 1 and not mutable and _fixed(n.value, out):
                out.add(targets[0].id)
    return out


def _always_true(test: ast.AST, names: set[str]) -> bool:
    if isinstance(test, ast.Tuple) and test.elts:                      # assert (x == 1, "message") is a non-empty tuple
        return True
    if isinstance(test, ast.BoolOp):
        hits = [_always_true(v, names) and not _falsy(v) for v in test.values]
        return any(hits) if isinstance(test.op, ast.Or) else all(hits)
    if isinstance(test, ast.Compare) and len(test.ops) == 1:
        left, op, right = test.left, test.ops[0], test.comparators[0]
        if ast.dump(left) == ast.dump(right) and not any(isinstance(n, ast.Call) for n in ast.walk(left)):
            return isinstance(op, (ast.Eq, ast.Is, ast.GtE, ast.LtE))
        if isinstance(left, ast.Call) and _name(left.func) == "len" and isinstance(right, ast.Constant):
            return isinstance(op, ast.GtE) and right.value == 0 or isinstance(op, ast.Gt) and right.value == -1
    return _fixed(test, names)


def _falsy(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and not node.value


def _constant_truth(test: ast.AST) -> bool | None:
    return bool(test.value) if isinstance(test, ast.Constant) else None


def _covers_whole_page(node: ast.AST) -> bool:
    """`page.locator("body")`, also when it hides behind .first or .or_()."""
    if isinstance(node, ast.Attribute) and node.attr in ("first", "last"):
        return _covers_whole_page(node.value)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        arg = node.args[0] if node.args else None
        if node.func.attr == "locator":
            return isinstance(arg, ast.Constant) and str(arg.value).strip().lower() in _PAGE_ROOTS
        if node.func.attr == "or_":
            return _covers_whole_page(node.func.value) or arg is not None and _covers_whole_page(arg)
        if node.func.attr == "nth":
            return _covers_whole_page(node.func.value)
    return False


def _expect_subject(call: ast.Call) -> ast.AST | None:
    value = call.func.value if isinstance(call.func, ast.Attribute) else None
    return value.args[0] if isinstance(value, ast.Call) and value.args else None


def _assert_signature(test: ast.AST) -> tuple:
    consts = tuple(sorted(repr(c.value) for c in ast.walk(test) if isinstance(c, ast.Constant)))
    ops = [type(o).__name__ for c in ast.walk(test) if isinstance(c, ast.Compare) for o in c.ops]
    ops += [type(c.op).__name__ for c in ast.walk(test) if isinstance(c, ast.BoolOp) or isinstance(c, ast.UnaryOp) and isinstance(c.op, ast.Not)]
    ops += [c.func.id for c in ast.walk(test) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id in ("any", "all")]
    return "assert", consts, tuple(sorted(ops))


class _Walker:
    """Follows the statements in order and tracks whether a check is reached for certain. Outcomes of a block:
    "next" (falls through), "quiet" (return/break/continue: the rest is silently skipped), "raise" (the test fails, nothing is hidden)."""

    def __init__(self, names: set[str]):
        self.names, self.found = names, []  # type: ignore[var-annotated]

    def add(self, node: ast.AST, kind: str, live: bool, sure: str, held: str, signature: tuple, always: bool = False, generic: bool = False) -> None:
        if not live:
            strength, reason = 0, "it is never reached"
        elif held:
            strength, reason = 0, held
        elif always:
            strength, reason = 0, "it is always true, whatever the application does"
        else:
            strength, reason = (1, sure) if sure else (2, "")
        self.found.append(Check(node, kind, strength, reason, signature, generic))

    # `sure` is "" when the code certainly runs, otherwise the reason why it may not
    def block(self, stmts: list[ast.stmt], live: bool, sure: str, held: str) -> set[str]:
        seen: set[str] = set()
        for s in stmts:
            out = self.stmt(s, live, sure, held)
            seen |= out - {"next"}
            if "quiet" in out and not sure:
                sure = "the test can return before it"
            if "next" not in out:
                live = False
        return seen | ({"next"} if live else set())

    def expr(self, node: ast.AST | None, live: bool, sure: str, held: str) -> None:
        if node is None:
            return
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and _MATCHER.match(node.func.attr):
            attr, subject = node.func.attr, _expect_subject(node)
            sig = ("expect", attr, tuple(ast.dump(a) for a in node.args), tuple(ast.dump(k) for k in node.keywords if k.arg != "timeout"))
            self.add(node, "expect", live, sure, held, sig, generic=attr in _NO_EXPECTED_VALUE and subject is not None and _covers_whole_page(subject))
        if isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            sure = sure or "it only runs inside a function or loop"
        for i, child in enumerate(ast.iter_child_nodes(node)):
            optional = isinstance(node, ast.IfExp) and child is not node.test or isinstance(node, ast.BoolOp) and i > 1      # child 0 is the operator
            self.expr(child, live, sure or ("it depends on a condition" if optional else ""), held)

    def stmt(self, s: ast.stmt, live: bool, sure: str, held: str) -> set[str]:
        if isinstance(s, ast.Assert):
            self.expr(s.test, live, sure, held)
            self.add(s, "assert", live, sure, held, _assert_signature(s.test), always=_always_true(s.test, self.names))
            return {"next"}
        if isinstance(s, ast.If):
            self.expr(s.test, live, sure, held)
            truth = _constant_truth(s.test)
            cond = "" if truth is not None else "it depends on a condition"
            a = self.block(s.body, live and truth is not False, sure or cond, held)
            b = self.block(s.orelse, live and truth is not True, sure or cond, held)
            return a if truth is True else b if truth is False else a | b
        if isinstance(s, (ast.For, ast.AsyncFor, ast.While)):
            self.expr(s.test if isinstance(s, ast.While) else s.iter, live, sure, held)
            never = isinstance(s, ast.While) and _constant_truth(s.test) is False
            out = self.block(s.body, live and not never, sure or "it is inside a loop that may run zero times", held)
            self.block(s.orelse, live, sure, held)
            returns = any(isinstance(n, ast.Return) for n in ast.walk(s))      # break/continue only leave this loop
            return {"next"} | ({"quiet"} if returns else set()) | (out & {"raise"})
        if isinstance(s, (ast.With, ast.AsyncWith)):
            for item in s.items:
                self.expr(item.context_expr, live, sure, held)
                if isinstance(item.context_expr, ast.Call) and _name(item.context_expr.func) == "raises":
                    kinds = {_name(n) for a in item.context_expr.args for n in ast.walk(a)}
                    too_broad = "it accepts any error, including one that means the test itself is broken" if kinds & _CATCHES_ASSERTIONS else ""
                    self.add(item.context_expr, "raises", live, sure, held or too_broad, ("raises", tuple(sorted(k for k in kinds if k))))
                    if kinds & _CATCHES_ASSERTIONS:
                        held = held or "pytest.raises around it expects the failure"
            return self.block(s.body, live, sure, held)
        if isinstance(s, (ast.Try, ast.TryStar)):
            return self.try_(s, live, sure, held)
        if isinstance(s, ast.Match):
            self.expr(s.subject, live, sure, held)
            out = {"next"}
            for case in s.cases:
                out |= self.block(case.body, live, sure or "it depends on a condition", held)
            return out
        if isinstance(s, (*_FUNC, ast.ClassDef)):
            self.block(s.body, live, sure or "it only runs inside a function or loop", held)
            return {"next"}
        for child in ast.iter_child_nodes(s):
            self.expr(child, live, sure, held)
        if isinstance(s, (ast.Return, ast.Break, ast.Continue)):
            return {"quiet"}
        if isinstance(s, ast.Raise) or isinstance(s, ast.Expr) and isinstance(s.value, ast.Call) and _name(s.value.func) == "fail":
            return {"raise"}
        return {"next"}

    def try_(self, s: ast.Try, live: bool, sure: str, held: str) -> set[str]:
        inner, may_skip = held, sure
        out: set[str] = set()
        for h in s.handlers:
            result = self.block(h.body, live, sure or "it is in an exception handler", held)
            out |= result
            if result == {"raise"}:                                    # the handler re-raises: nothing is hidden
                continue
            kinds = {_name(n) for n in ast.walk(h.type)} if h.type is not None else _CATCHES_ASSERTIONS
            may_skip = may_skip or "an earlier error in the same try block skips it"
            if kinds & _CATCHES_ASSERTIONS:
                inner = inner or "a try/except around it swallows the failure"
        body = self.block(s.body, live, may_skip, inner)
        if "next" in body:
            body = body - {"next"} | self.block(s.orelse, live, may_skip, held)
        final = self.block(s.finalbody, live, sure, held)
        return (out | body) if "next" in final else final


def test_functions(tree: ast.Module) -> dict[str, ast.AST]:
    return {n.name: n for n in tree.body if isinstance(n, _FUNC) and n.name.startswith("test_")}


test_functions.__test__ = False  # type: ignore[attr-defined]  # not a test: pytest would collect the name when it is imported in a test module


def checks_in(fn: ast.AST, module_names: set[str] | None = None) -> list[Check]:
    local = fixed_names(fn)
    stored = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    w = _Walker(local | ((module_names or set()) - stored))
    w.block(fn.body, True, "", "")  # type: ignore[attr-defined]
    return w.found


def module_fixed_names(tree: ast.Module) -> set[str]:
    top = ast.Module(body=[s for s in tree.body if isinstance(s, (ast.Assign, ast.AnnAssign))], type_ignores=[])
    return fixed_names(top)
