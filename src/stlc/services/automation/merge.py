"""Deterministic splice of a repair into the CURRENT file.

The repair agent may return either the complete file or only the function(s) it changed (models often do the latter even when
asked for the whole file). Treating a partial answer as the whole file made the diff guard see every other test as "removed" and
reject correct repairs. Here a partial answer is merged by name: changed top-level functions replace their originals in place,
new helper functions and new imports are added, and everything the agent did not return stays exactly as it was.
"""
from __future__ import annotations

import ast


def _top_level_defs(tree: ast.Module) -> dict[str, ast.AST]:
    return {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}


def _span(node: ast.AST) -> tuple[int, int]:
    """0-based [start, end) line span including decorators."""
    decos = getattr(node, "decorator_list", None) or []
    start = (decos[0].lineno if decos else node.lineno) - 1
    return start, node.end_lineno  # type: ignore[attr-defined]


def is_partial(old: str, new: str) -> bool:
    """True when `new` lacks top-level definitions that `old` has, i.e. it is a fragment rather than the whole file."""
    try:
        old_defs, new_defs = _top_level_defs(ast.parse(old)), _top_level_defs(ast.parse(new))
    except SyntaxError:
        return False
    return bool(new_defs) and any(name not in new_defs for name in old_defs)


def merge_function_edits(old: str, new: str) -> str:
    """Return the full new file. A complete file (or unparsable text, left for the static checks to report) is returned unchanged."""
    if not is_partial(old, new):
        return new
    old_tree, new_tree = ast.parse(old), ast.parse(new)
    old_lines, new_lines = old.splitlines(), new.splitlines()
    old_defs = _top_level_defs(old_tree)

    replacements: list[tuple[int, int, list[str]]] = []
    appended: list[str] = []
    for name, node in _top_level_defs(new_tree).items():
        s, e = _span(node)
        body = new_lines[s:e]
        if name in old_defs:
            os_, oe = _span(old_defs[name])
            replacements.append((os_, oe, body))
        else:
            appended += ["", ""] + body

    old_imports = {ast.unparse(n) for n in old_tree.body if isinstance(n, (ast.Import, ast.ImportFrom))}
    new_imports = [ast.unparse(n) for n in new_tree.body if isinstance(n, (ast.Import, ast.ImportFrom)) and ast.unparse(n) not in old_imports]

    lines = list(old_lines)
    for s, e, body in sorted(replacements, key=lambda r: r[0], reverse=True):     # bottom-up keeps earlier spans valid
        lines[s:e] = body
    if new_imports:
        import_ends = [n.end_lineno for n in old_tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
        at = max(import_ends) if import_ends else 0
        lines[at:at] = new_imports
    merged = "\n".join(lines + appended)
    return merged + ("\n" if old.endswith("\n") else "")
