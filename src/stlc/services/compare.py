"""What changed between two versions of a stored artifact, so a reviewer reads the differences instead of the whole document again."""
from __future__ import annotations

from typing import Any

# set by the application on every save, or derived from the rest: noise in a comparison
IGNORED = {"version", "artifact_id", "created_at", "generated_at", "plan_version", "design_version", "baseline_version", "coverage_matrix", "static_validation"}
_KEYS = ("id", "ac_id", "number", "criterion", "script_id")


def _key_of(items: list) -> str | None:
    for k in _KEYS:
        if items and all(isinstance(i, dict) and i.get(k) not in (None, "") for i in items) and len({i[k] for i in items}) == len(items):
            return k
    return None


def _text(v: Any) -> str:
    if v is None or v == "" or v == [] or v == {}:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, dict):
        name = v.get("title") or v.get("name") or v.get("description") or v.get("action") or v.get("text")
        return str(name) if name else "; ".join(f"{k}: {_text(x)}" for k, x in v.items() if _text(x))
    if isinstance(v, list):
        return "; ".join(_text(x) for x in v)
    return str(v)


def compare_content(old: Any, new: Any, path: str = "") -> list[dict[str, str]]:
    """[{"Where", "Change", "Before", "After"}]. List items are matched by their ID, so an inserted test case is one addition, not a
    difference in every case after it."""
    if old == new:
        return []

    def row(kind: str, where: str, a: Any = None, b: Any = None) -> dict[str, str]:
        return {"Where": where, "Change": kind, "Before": _text(a), "After": _text(b)}
    here = path or "document"
    if isinstance(old, dict) and isinstance(new, dict):
        out: list[dict[str, str]] = []
        for k in [*old, *[k for k in new if k not in old]]:
            if k not in IGNORED:
                out += compare_content(old.get(k), new.get(k), f"{path} › {k.replace('_', ' ')}" if path else k.replace("_", " "))
        return out
    if isinstance(old, list) and isinstance(new, list):
        key = _key_of(old or new)
        if key and key == _key_of(new or old):
            a, b = {i[key]: i for i in old}, {i[key]: i for i in new}
            out = []
            for k in [*a, *[k for k in b if k not in a]]:
                where = f"{path} › {k}" if path else str(k)
                out += [row("Removed", where, a[k])] if k not in b else [row("Added", where, None, b[k])] if k not in a else compare_content(a[k], b[k], where)
            return out
        if not any(isinstance(i, (dict, list)) for i in old + new):
            gone, added = [i for i in old if i not in new], [i for i in new if i not in old]
            if gone or added:
                return [row("Removed", here, i) for i in gone] + [row("Added", here, None, i) for i in added]
            return [row("Reordered", here, old, new)]
    return [row("Added" if not _text(old) else "Removed" if not _text(new) else "Changed", here, old, new)]
