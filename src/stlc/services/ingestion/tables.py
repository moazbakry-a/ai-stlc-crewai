"""Requirement tables: one row per requirement (or per criterion), or one small 'field | value' table per requirement."""
from __future__ import annotations

import re

from .criteria import criteria_from
from .fields import AC, DESC, DONE, ID, NOTES, PRIO, TITLE, RequirementItem, UnsupportedInput, clean_title, column_of, field_of, known_priority, norm_label, priority_of, story_title
from .markup import html_to_text

_ROWS_TO_SEARCH = 15                # a title, a version or an empty row often stands above the real header


def find_header(rows: list[list[str]]) -> tuple[int, dict[int, str]] | None:
    """-> (row number, {column: field}) of the row that names the most fields and has a title or a description."""
    best: tuple[int, dict[int, str]] | None = None
    for n, row in enumerate(rows[:_ROWS_TO_SEARCH]):
        cols = {i: kind for i, cell in enumerate(row) if cell and len(cell) <= 60 and (kind := column_of(cell))}
        kinds = set(cols.values())
        if kinds & {TITLE, DESC} and len(kinds) > (len(set(best[1].values())) if best else 0):
            best = (n, cols)
    return best


def is_requirement_table(rows: list[list[str]]) -> bool:
    """Inside a document, 'Name | Description' may just as well list the fields of a form: ask for a column only requirements have."""
    found = find_header(rows[:2])
    if not found:
        return False
    n, cols = found
    return bool({AC, PRIO, ID, "given"} & set(cols.values())) or any(w in norm_label(rows[n][i]) for i in cols for w in ("requirement", "story", "feature", "use case"))


def cell_text(value: str) -> str:
    """Azure DevOps and Jira export rich text as HTML inside a cell."""
    return re.sub(r"\n{2,}", "\n", html_to_text(value)).strip() if re.search(r"(?i)</(?:div|p|li|ul|ol|span|b|strong)>|<br\s*/?>", value) else value.strip()


def _steps(cell, columns: dict[str, list[int]]) -> str:
    return ", ".join(v if v.lower().startswith(w) else f"{w.capitalize()} {v}" for w in ("given", "when", "then") for i in columns.get(w, []) if (v := cell(i)))


def criteria_rows(rows: list[list[str]], in_criteria: bool) -> list[tuple[int, str]] | None:
    """A table that lists the criteria of ONE requirement: [(row number, criterion)]. None when it is something else."""
    columns: dict[str, list[int]] = {}
    for i, c in enumerate(rows[0]):
        columns.setdefault(column_of(c) or "", []).append(i)
    if not (columns.keys() & {AC, "given", "when", "then"} or in_criteria and columns.keys() & {DESC, TITLE}):
        return None
    if not in_criteria and columns.keys() & {TITLE, DESC} and "scenario" not in columns:
        return None
    out = []
    for n, row in enumerate(rows[1:], 1):
        def cell(i: int, row=row) -> str:
            return cell_text(row[i]) if i < len(row) and row[i] else ""
        name = next((v for k in ("scenario", TITLE) for i in columns.get(k, []) if (v := cell(i))), "")
        found = [a for i in columns.get(AC, []) or columns.get(DESC, []) for a in criteria_from(cell(i))] + ([s] if (s := _steps(cell, columns)) else [])
        out += [(n, f"{name}: {a}" if name else a) for a in found] or ([(n, name)] if name else [])
    return out


def rows_to_items(rows: list[list[str]], loc: str) -> tuple[list[RequirementItem], list[str], list[int]]:
    """-> (items, warnings, row number of each item). A row without its own title continues the requirement above it (merged cells)."""
    found = find_header(rows)
    if not found:
        raise UnsupportedInput(f"{loc}: could not find a title/description column. Found columns: {rows[0] if rows else []}. See templates/requirements_template.md.")
    head, cols = found

    def first(kind: str) -> int | None:
        hits = [i for i, k in cols.items() if k == kind]
        exact = [i for i in hits if norm_label(rows[head][i]) in (kind, "name", "summary")]
        return (exact or hits or [None])[0]
    at = {k: first(k) for k in (TITLE, DESC, PRIO, ID)}
    if at[DESC] is None and at[TITLE] is not None:            # "Title | Requirement": the second one is the text
        at[DESC] = next((i for i, k in cols.items() if k == TITLE and i != at[TITLE]), None)
    many = {k: [i for i, kind in cols.items() if kind == k] for k in (AC, DONE, NOTES, "given", "when", "then")}
    used = {i for i in at.values() if i is not None} | {i for v in many.values() for i in v}
    items: dict[str, RequirementItem] = {}
    nos: list[int] = []
    cur: RequirementItem | None = None
    for n, row in enumerate(rows[head + 1:], head + 2):
        def cell(i: int | None, row=row) -> str:
            return cell_text(row[i]) if i is not None and i < len(row) and row[i] else ""
        acs = [a for i in many[AC] or many[DONE] for a in criteria_from(cell(i))]
        if steps := _steps(cell, many):
            acs.append(steps)
        text = cell(at[TITLE]) or cell(at[DESC])
        key = cell(at[ID]) or text
        if text and key not in items:
            title, tag = clean_title(text)
            desc = cell(at[DESC]) if cell(at[TITLE]) else text if story_title(text) or len(text) > 200 else ""
            cur = items[key] = RequirementItem(title=title or text[:200], description=desc, priority=known_priority(cell(at[PRIO])) or tag or priority_of(""),
                                               notes="; ".join(filter(None, map(cell, many[NOTES]))), location=f"{loc}row {n}")
            nos.append(n)
        elif key in items:
            cur = items[key]
        if cur is not None:
            cur.acceptance_criteria.extend(a for a in acs if a not in cur.acceptance_criteria)
    warns = [] if items else [f"{loc}no data rows found."]
    if items and (rest := [h.strip() for i, h in enumerate(rows[head]) if h and h.strip() and i not in used]):
        warns.append(f"{loc}columns not imported: {', '.join(rest)}.")
    return list(items.values()), warns, nos


def field_pairs(rows: list[list[str]]) -> list[tuple[str, str]] | None:
    """'Title | Login', 'Priority | High', ... as [(label, value)], also with two pairs in a row. None when the table is something else."""
    pairs: list[tuple[str, str]] = []
    known = 0
    for row in rows:
        if len(row) < 2 or len(row) % 2 and any(row[2:]):
            return None
        for i in range(0, len(row) - 1, 2):
            if row[i].strip():
                kind = field_of(row[i])
                known += kind is not None
                pairs.append((row[i].strip().rstrip(":"), row[i + 1].strip()))
    if rows and all(field_of(c) for c in rows[0][:2]) and len(rows) > 1:       # both are field names: a header row, not a pair
        return None
    kinds = {field_of(k) for k, _ in pairs}
    return pairs if known * 2 >= len(pairs) and kinds & {TITLE, AC, PRIO, ID, DESC} else None
