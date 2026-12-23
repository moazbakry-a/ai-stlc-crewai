"""Reads requirements from free text (Markdown, plain text, wiki markup, and the text of Word, PDF and web pages) without asking for one fixed layout.

1. Every line is described: heading, list item, emphasised, numbered, table.
2. The lines that start a requirement are found: headings when there are any, otherwise IDs, 'Title:' labels, bold lines, numbered titles, user
   stories, or the title above each 'Acceptance Criteria'.
3. Each requirement's lines are sorted into description, priority, notes and acceptance criteria.
What was not taken as a requirement is reported, so nothing disappears silently."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ...domain.enums import Priority
from . import tables
from .criteria import AC_NUMBER, LONE_MARK, Criteria, Line, split_inline, split_mark
from .fields import (
    AC, CHAPTERS, CONTAINERS, DESC, DONE, ID, ID_LINE, META, NOTES, PRIO, STORY, TITLE, RequirementItem, clean_title, field_of, known_priority, norm_label, story_title,
)

_HEAD = re.compile(r"^\s{0,3}(#{1,6}|={2,6})\s+(\S.*?)(?:\s+(?:#+|=+))?\s*$")
_WIKI_HEAD = re.compile(r"^\s*h([1-6])\.\s+(\S.*?)\s*$")
_UNDERLINE = re.compile(r"^\s*(={3,}|-{3,}|~{3,})\s*$")
_RULER = re.compile(r"^\s*([-*_=~])(?:\s*\1){2,}\s*$")
_ROW = re.compile(r"^\s*\|.*\|\s*$")
_DIVIDER = re.compile(r"^[\s|:\-+]+$")
_NUMBER = re.compile(r"^(\d+(?:\.\d+)*)[.)]?\s+\S")
_LABEL = re.compile(r"^([^:：]{1,60}?)\s*[:：]\s*(.*)$", re.DOTALL)
_PRIO_DASH = re.compile(r"(?i)^(priority|prio|importance)\s*[-=–]\s*(\S.*)$")
_MID_LABEL = re.compile(r"(?i)^(.*?[.;!?)])\s+(acceptance criteri(?:a|on)\s*:.*)$")
_SCENARIO = re.compile(r"(?i)^scenario(?: outline| template)?\s*#?\d*\s*(?:[:\-–—.]|$)")
_GIVEN = re.compile(r"(?i)^given\b[:,]?\s+\S")
_STATEMENT = re.compile(r"(?i)\b(shall|must|should|will|can|cannot|may|needs? to|is able to|are able to|has to|have to)\b")
_STORY_PART = re.compile(r"(?i)^(as an?|as the|i want|i need|i can|so that|in order to)\b")
_PLAIN_NOTE = ("note", "notes", "comment", "comments", "remark", "remarks")
ITEM_LEVEL = 99


@dataclass
class Reading:
    items: list[RequirementItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)        # headings and text that were not taken as a requirement
    guessed: bool = False                                   # nothing in the text marks a requirement: blank lines were used


# ------------------------------------------------------------------------------------------ 1. lines
def _emphasis(text: str) -> tuple[str, bool]:
    whole = re.fullmatch(r"(\*\*\*|\*\*|__|\*|_)(?=[^\s*_])([^*]+?)(?<=\S)\1\s*(:?)", text)
    if whole:
        return (whole.group(2) + whole.group(3)).strip(), True
    text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"\1", text)
    text = re.sub(r"(?<!\w)__(?=\S)([^_]*[ :][^_]*)__(?!\w)", r"\1", text)
    return re.sub(r"\\([\\`*_{}\[\]()#+\-.!|<>~])", r"\1", text).strip(), False


def _describe(raw: str, no: int, after_blank: bool) -> list[Line]:
    indent, text = len(raw) - len(raw.lstrip()), raw.strip()
    number = _NUMBER.match(text)
    bullet, body = split_mark(text)
    body, bold = _emphasis(body)
    parts = [body]
    if hit := _MID_LABEL.match(body):                       # "The user logs in. Acceptance criteria: ..."
        parts = [hit.group(1), hit.group(2)]
    return [Line(p, no, indent, bullet, bold, after_blank and not i, number=number.group(1) if number and not i else "") for i, p in enumerate(parts) if p]


def _cells(row: str) -> list[str]:
    row = row.strip()
    row = row.replace("||", "|") if row.startswith("||") else row
    return [_emphasis(re.sub(r"(?i)\s*<br\s*/?>\s*", "\n", c.replace("\\|", "|")).strip())[0] for c in re.split(r"(?<!\\)\|", row)[1:-1]]


def _table_lines(rows: list[list[str]], nos: list[int], level: int, in_criteria: bool) -> tuple[list[Line], list[str]]:
    if (found := tables.criteria_rows(rows, in_criteria)) is not None:
        return [Line("Acceptance criteria:", nos[0]), *(Line(a, nos[n], bullet=True) for n, a in found)], []
    if tables.is_requirement_table(rows):
        items, warns, at = tables.rows_to_items(rows, "")
        for it, n in zip(items, at, strict=True):
            it.location = f"line {nos[n - 1]}"
        above = rows[:tables.find_header(rows)[0]]
        return [Line(" | ".join(filter(None, r)), nos[0]) for r in above if any(r)] + [Line(it.title, nos[n - 1], level=ITEM_LEVEL, item=it) for it, n in zip(items, at, strict=True)], warns
    head = [norm_label(c) for c in rows[0]]
    if len(head) == 2 and head[0] in ("", "field", "attribute", "property", "item", "element") and (head[1] in ("", "value", "description", "details", "content")):
        rows, nos = rows[1:], nos[1:]
    out: list[Line] = []
    if pairs := tables.field_pairs(rows):
        title = next((v for k, v in pairs if field_of(k) == TITLE and v), None) or next((v for k, v in pairs if field_of(k) == ID and v), None)
        if title:
            out.append(Line(title, nos[0], level=level + 1))
        for k, v in pairs:
            if field_of(k) in (TITLE, ID):
                continue
            values = v.split("\n")
            out.append(Line(f"{k}: {values[0] if len(values) == 1 else ''}".strip(), nos[0]))
            if len(values) > 1:
                out += [Line(b, nos[0], bullet=True) for b in (split_mark(x.strip())[1] for x in values) if b]
        return out, []
    return [Line(" | ".join(c.replace("\n", " ") for c in r if c), no) for r, no in zip(rows, nos, strict=True) if any(r)], []


def to_lines(text: str) -> tuple[list[Line], list[str]]:
    raw = [l.expandtabs(4).rstrip() for l in text.replace("\u00a0", " ").replace("\u200b", "").replace("\ufeff", "").replace("\ufe0f", "").split("\n")]
    wiki = any(_WIKI_HEAD.match(l) for l in raw)
    out: list[Line] = []
    warns: list[str] = []
    level, blank, i = 0, True, 0
    if raw and raw[0] == "---" and "---" in raw[1:40] and all(re.match(r"^[\w-]+\s*:|^\s+\S|^- |^#", l) for l in raw[1:raw.index("---", 1)]):
        i = raw.index("---", 1) + 1                          # properties at the top of a note
    while i < len(raw):
        line, no = re.sub(r"^\s{0,3}>\s?", "", raw[i]), i + 1
        i += 1
        if not line.strip() or _RULER.match(line) or line.strip().startswith("```"):
            blank = True
            continue
        if _ROW.match(line) and i < len(raw) and _ROW.match(raw[i]):
            rows, nos = [], []
            while i <= len(raw) and _ROW.match(raw[i - 1]):
                if not _DIVIDER.match(raw[i - 1]):
                    rows.append(_cells(raw[i - 1]))
                    nos.append(i)
                i += 1
            i -= 1
            got, w = _table_lines(rows, nos, level, bool(out) and _is_label(out[-1], AC)) if rows else ([], [])
            out, warns, blank = out + got, warns + w, True
            continue
        wiki_head = _WIKI_HEAD.match(line)
        head = _HEAD.match(line) if not wiki else None
        under = _UNDERLINE.match(raw[i]) if i < len(raw) else None
        if wiki_head or head:
            level = int(wiki_head.group(1)) if wiki_head else len(head.group(1))
            out.append(Line(_emphasis((wiki_head or head).group(2))[0], no, level=level, after_blank=True))
        elif under and len(line) <= 100 and not line.rstrip().endswith((".", ",", ";")) and not split_mark(line.strip())[0]:
            level = 1 if under.group(1)[0] == "=" else 2
            out.append(Line(_emphasis(line.strip())[0], no, level=level, after_blank=True))
            i += 1
        else:
            if wiki and (hit := re.match(r"^\s*([#*-]+)\s+(\S.*)$", line)):
                line = "  " * (len(hit.group(1)) - 1) + "- " + hit.group(2)
            elif LONE_MARK.match(line) and i < len(raw) and raw[i].strip():      # PDF: the bullet stands on its own line
                line = line[:len(line) - len(line.lstrip())] + "- " + raw[i].strip()
                i += 1
            out += _describe(line, no, blank)
        blank = bool(wiki_head or head or under)
    return out, warns


def label_of(line: Line) -> tuple[str, str, str] | None:
    """(field, label, value) of 'Priority: High', '**Acceptance Criteria**' or 'Priority - High'."""
    if AC_NUMBER.match(line.text) or _SCENARIO.match(line.text):
        return None
    if hit := _PRIO_DASH.match(line.text) or _LABEL.match(line.text):
        if kind := field_of(hit.group(1)):
            return kind, hit.group(1).strip(), hit.group(2).strip()
    if len(line.text) <= 60 and (not line.bullet or line.bold) and not line.text.endswith(".") and (kind := field_of(line.text)) in (AC, DONE, DESC, NOTES, PRIO):
        return kind, line.text.strip(), ""
    return None


# ------------------------------------------------------------------------------------------ 2. where requirements start
def _is_label(line: Line | None, *kinds: str) -> bool:
    found = label_of(line) if line else None
    return bool(found and (not kinds or found[0] in kinds))


def _title_like(line: Line) -> bool:
    t = line.text
    return bool(t) and not line.bullet and len(t) <= 90 and len(t.split()) <= 12 and (t[0].isupper() or t[0].isdigit() or t[0] in "\"'([") and not t.endswith((".", ";", ",", ":", "?", "!")) \
        and label_of(line) is None and not AC_NUMBER.match(t) and not _SCENARIO.match(t) and not _GIVEN.match(t)


def _by_id(lines: list[Line]) -> bool:
    hits = [l for l in lines if ID_LINE.match(l.text) and (not l.bullet or not _is_label(l))]
    if any(ID_LINE.match(l.text) for l in lines if l.level):      # the headings carry the IDs: a line with an ID refers to one
        return True
    for l in hits:
        l.level = 8
    found = {id(l) for l in hits}
    for n in range(len(lines) - 2, -1, -1):                # "2.2 Checkout" right above "FR-2.2.1 ..." is a chapter
        l, above = lines[n], lines[n - 1] if n else None
        in_list = above is not None and (_is_label(above, AC, DONE, NOTES) or bool(above.number and l.number) and above.number.count(".") == l.number.count("."))
        if not l.level and id(lines[n + 1]) in found and (l.number or l.text.isupper()) and not l.text.endswith(".") and not in_list:
            l.level = min(7, l.number.count(".") + 2)
            found.add(id(l))
    return bool(hits)


def _by_label(lines: list[Line]) -> bool:
    """Records: 'ID: ... / Title: ... / Description: ...'. The label that comes first starts each record."""
    found = [(n, l, label_of(l)) for n, l in enumerate(lines) if not l.bullet]
    found = [(n, l, (TITLE, *lab[1:]) if lab and norm_label(lab[1]) in ("story", "user story") and lab[2] and not STORY.match(lab[2]) else lab) for n, l, lab in found]
    starts = [(n, l, lab) for n, l, lab in found if lab and lab[0] in (ID, TITLE) and lab[2]]
    if not starts or len(starts) == 1 and starts[0][0] > 2:
        return False
    first = starts[0][2][0]
    for _, l, lab in starts:
        if lab[0] == first:
            l.level, l.text = 2, lab[2] if first == TITLE else ""
    return True


def _by_bold(lines: list[Line]) -> bool:
    hits = [l for l in lines if l.bold and not l.bullet and label_of(l) is None and not AC_NUMBER.match(l.text) and not _SCENARIO.match(l.text) and len(l.text) <= 150]
    if not hits or len(hits) == 1 and hits[0] is not lines[0]:
        return False
    for l in hits:
        l.level = 2
    return True


def _by_number(lines: list[Line]) -> bool:
    """'2. Logout' followed by a label, a list or text is a title; followed by another number of its kind it is a list item."""
    def depth(l: Line) -> int:
        return l.number.count(".") + 1 if l.number else 0

    def starts(n: int) -> bool:
        l, nxt = lines[n], lines[n + 1] if n + 1 < len(lines) else None
        return bool(l.number and nxt and not (nxt.number and depth(nxt) <= depth(l)) and len(l.text) <= 120 and not nxt.text[0].islower())
    heads = [n for n in range(len(lines)) if starts(n)]
    if not heads or not any(_is_label(l, AC) for l in lines) and len(heads) < 2:
        return False
    with_label = [depth(lines[n]) for n in heads if not lines[n + 1].number]
    deepest = max(with_label or [1])
    expected, running = 1, 0                                       # a last title without any text below it: recognised by its number
    for n, l in enumerate(lines):
        if not l.number or depth(l) > deepest:
            continue
        last = int(l.number.split(".")[-1])
        in_list = running and last == running + 1 and last != expected          # the last step of "1. ... 2. ... 3. ..." right above a label
        if n in heads and not in_list or depth(l) == deepest and last == expected and running != expected - 1 and last > 1:
            l.level = depth(l) + 1
            expected, running = (last + 1, 0) if depth(l) == deepest else (1, 0)
        else:
            running = last
    return True


def _by_story(lines: list[Line]) -> bool:
    found = False
    for n, l in enumerate(lines):
        if l.level or not re.match(r"(?i)^(?:user story\s*:\s*)?as (?:an?|the)\s", l.text) or n and _title_like(lines[n - 1]) and (n == 1 or lines[n - 1].after_blank):
            continue
        k = n + 1                                                  # "As a user / I want to log in / so that ..."
        while k < len(lines) and not lines[k].after_blank and not lines[k].bullet and not lines[k].level and not _is_label(lines[k]) and (
                lines[k].text[0].islower() or _STORY_PART.match(lines[k].text)):
            l.text += " " + lines[k].text
            lines[k].text = ""
            k += 1
        if STORY.match(l.text):
            l.level, found = 2, True
    lines[:] = [l for l in lines if l.text or l.level]
    return found


def _by_criteria(lines: list[Line]) -> bool:
    """Plain titles: each 'Acceptance Criteria' belongs to the title above it."""
    if _is_label(lines[0], AC):                                    # criteria without any title above them
        lines.insert(0, Line("", lines[0].no, level=2))
    marks = [n for n, l in enumerate(lines) if _is_label(l, AC) or AC_NUMBER.match(l.text) and not (n and AC_NUMBER.match(lines[n - 1].text))]
    if not marks:
        return False
    begin = 0
    for mark in marks:
        region = range(begin, mark)
        listed = [n for n in region if lines[n].bullet]
        if listed and begin:
            region = range(listed[-1] + 1, mark)
        cands = [n for n in region if not lines[n].level and _title_like(lines[n]) and (lines[n].after_blank or n == 0 or _is_label(lines[n + 1]) or STORY.match(lines[n + 1].text))]
        while len(cands) > 1 and (cands[1] == cands[0] + 1 if listed or not begin else True):       # a document title right above the first title
            cands.pop(0)
        if cands:
            lines[cands[0]].level = 2
        elif not begin and not lines[0].level:
            lines[0].level = 2
        begin = mark + 1
    return True


def _statements(lines: list[Line]) -> list[Line]:
    """'The system shall ...' lines and one-line user stories, wrapped lines joined."""
    out: list[Line] = []
    for l in lines:
        if out and not l.bullet and not l.after_blank and not l.number and l.text[0].islower():
            out[-1].text += " " + l.text
        elif l.text:
            out.append(Line(l.text, l.no, l.indent, l.bullet, after_blank=l.after_blank, number=l.number))
    return out


def _is_statement(l: Line) -> bool:
    return bool(_STATEMENT.search(l.text) or STORY.match(l.text)) and not l.text.endswith(":")


def own_statements(title: str, description: str) -> list[str]:
    """The sentences of a requirement that already say what must happen, for a file that has no separate criteria ("The system shall ...")."""
    out = []
    for text in (description, title):
        if not STORY.match(" ".join(text.split())):
            out += [t for s in re.split(r"(?<=[.!?])\s+|\n", text) if (t := s.strip()) and len(t.split()) > 2 and (_STATEMENT.search(t) or re.match(r"(?i)(if|when|after|once|given|only)\b", t))]
        if out:
            break
    return out


def _by_statement(lines: list[Line]) -> bool:
    if any(_is_label(l) for l in lines):
        return False
    joined = _statements(lines)
    hits = [l for l in joined if _is_statement(l)]
    if len(hits) < 2 or len(hits) < 0.6 * len(joined):
        return False
    for l in joined:
        l.level = 2 if l in hits else 0
    lines[:] = joined
    return True


# ------------------------------------------------------------------------------------------ 3. one requirement
@dataclass
class _Section:
    title: str
    no: int
    level: int
    lines: list[Line] = field(default_factory=list)
    item: RequirementItem | None = None
    desc: str = ""
    notes: str = ""
    prio: Priority | None = None
    acs: list[str] = field(default_factory=list)
    explicit: bool = False                                  # the criteria were labelled as such

    @property
    def strong(self) -> bool:
        return self.item is not None or self.explicit or self.prio is not None or bool(STORY.search(self.desc))


def _read_body(s: _Section) -> None:
    s.title, s.prio = clean_title(s.title)
    acs, done, loose = Criteria(), Criteria(), Criteria()
    desc: list[tuple[str, bool]] = []                       # (text, is a list item)
    notes: list[str] = []
    state, one_line, label_indent, note_label = DESC, False, -1, ""

    def is_field(kind: str, value: str, line: Line) -> bool:
        if state in (AC, DONE):
            if line.bullet and line.indent > label_indent:
                return kind in (AC, DONE) or kind == PRIO and known_priority(value) is not None and len(value.split()) <= 3
            if kind == DESC:
                return not desc or not value
            return kind in (AC, DONE, NOTES) or kind == PRIO and (not value or known_priority(value) is not None) or kind == META and 0 < len(value.split()) <= 3
        if kind in (TITLE, ID):
            return not s.title or not line.bullet and bool(re.fullmatch(r"(?i)(?:requirement|story|user story|use case|feature)?\s*\d*", s.title))
        return kind != META or not line.bullet or len(value.split()) <= 3

    for line in s.lines:
        found = label_of(line)
        if found and is_field(found[0], found[2], line):
            kind, label, value = found
            state, one_line = kind, bool(value)
            if kind in (AC, DONE):
                s.explicit, label_indent = s.explicit or kind == AC, line.indent if line.bullet else -1
                for part in split_inline(value):
                    (acs if kind == AC else done).add(Line(part, line.no))
            elif kind == DESC and value:
                desc.append((value, False))
            elif kind == NOTES:
                note_label = "" if norm_label(label) in _PLAIN_NOTE else label
                notes.append(f"{note_label}: {value}" if note_label else value)
            elif kind == PRIO and value:
                s.prio, state = known_priority(value) or s.prio, DESC
            elif kind == TITLE and value:
                (s.title, tag), state = clean_title(value), DESC
                s.prio = s.prio or tag
            elif kind == META and value:
                notes.append(f"{label}: {value}")
                state = DESC
            elif kind == ID:
                state = DESC
            continue
        if state == NOTES and one_line and line.after_blank:
            state = DESC
        if state in (AC, DONE):
            (acs if state == AC else done).add(line)
        elif state == NOTES:
            notes[-1] = f"{notes[-1].rstrip()} {line.text}".strip()
        elif state == PRIO and known_priority(line.text) and len(line.text.split()) <= 3:      # the value stands on the next line
            s.prio, state = known_priority(line.text), DESC
        elif not line.bullet and len(line.text.split()) <= 3 and known_priority(line.text):     # "Must have" as a small heading
            s.prio = s.prio or known_priority(line.text)
        elif AC_NUMBER.match(line.text) or _SCENARIO.match(line.text) or not line.bullet and _GIVEN.match(line.text):
            state, s.explicit, label_indent = AC, True, -1
            acs.add(line)
        elif line.bullet and not _STORY_PART.match(line.text):
            loose.add(line)
            desc.append((line.text, True))
        elif desc and desc[-1][1] and not line.after_blank and not line.bullet:
            loose.add(line)
            desc[-1] = (f"{desc[-1][0]} {line.text}", True)
        else:
            desc.append((line.text, False))
    s.acs = acs.result()
    if done and not s.acs:
        s.acs = done.result()
    elif done:
        notes.append("Definition of done: " + "; ".join(done.result()))
    if not s.acs and loose:                                # no label anywhere: the list under the description is what there is to test
        s.acs = loose.result()
        desc = [d for d in desc if not d[1]]
    s.desc, s.notes = " ".join(t for t, _ in desc).strip(), " ".join(n for n in notes if n).strip()


def _finish(s: _Section, raw_title: str) -> RequirementItem | None:
    if s.item is not None:
        return s.item
    plain = raw_title.replace("**", "").strip()
    if STORY.search(plain):                                # the title was made from the story: keep the story itself
        s.desc = f"{STORY.search(plain).group(0).strip()} {s.desc}".strip()
    elif len(plain) > 200:
        s.desc = f"{plain} {s.desc}".strip()
    title = s.title or story_title(s.desc) or re.split(r"(?<=[.!?])\s", s.desc)[0][:200] or (s.acs[0][:200] if s.acs else plain)
    if not title:
        return None
    hint = "" if s.explicit or not s.acs else "No 'Acceptance Criteria' label in the file: the list under this requirement was used."
    return RequirementItem(title=title, description=s.desc, priority=s.prio or Priority.MEDIUM, notes=s.notes, acceptance_criteria=s.acs,
                           location=f"line {s.no}", hint=hint)


def _sections(lines: list[Line]) -> tuple[list[_Section], list[str]]:
    out: list[_Section] = []
    before: list[str] = []
    cur: _Section | None = None
    ac_level = 0
    for line in lines:
        if line.item is not None:
            out.append(_Section(line.text, line.no, ITEM_LEVEL, item=line.item))
            cur, ac_level = None, 0
            continue
        if not line.level:
            (cur.lines.append(line) if cur else before.append(line.text))
            continue
        kind, _, value = label_of(line) or (None, "", "")
        if kind in (AC, DONE):
            if cur is None or not value and line.level < cur.level:
                cur = _Section("", line.no, line.level)
                out.append(cur)
            ac_level = line.level
        elif cur and ac_level and line.level > ac_level and not ID_LINE.match(line.text):       # headings below 'Acceptance Criteria' name scenarios
            line.text = line.text if _SCENARIO.match(line.text) or AC_NUMBER.match(line.text) else f"Scenario: {clean_title(line.text)[0]}"
        elif cur and (_SCENARIO.match(line.text) or AC_NUMBER.match(line.text)):
            pass
        elif cur and line.level > cur.level and (kind in (PRIO, NOTES, META) or kind == DESC and not value):
            ac_level = 0
        else:
            cur, ac_level = _Section(line.text, line.no, line.level), 0
            out.append(cur)
            continue
        line.level = 0
        cur.lines.append(line)
    return out, before


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w{2,}", text.casefold()))


def read_text(text: str) -> Reading:
    lines, warnings = to_lines(text)
    if not lines:
        return Reading(warnings=warnings)
    said = [(found[2] if (found := label_of(l)) else l.text if STORY.match(l.text) else AC_NUMBER.sub("", clean_title(l.text)[0])) for l in lines if l.item is None]
    result = _read(lines, Reading(warnings=warnings))
    told = _words(" ".join([*(f"{i.title} {i.description} {i.notes} {' '.join(i.acceptance_criteria)}" for i in result.items), *result.skipped]))
    result.skipped += [t for t in said if not _words(t) <= told and known_priority(t) is None]      # a line that got lost anywhere above is still reported
    return result


def _read(lines: list[Line], result: Reading) -> Reading:
    if any(l.level for l in lines):
        _by_id(lines)
    elif not any(find(lines) for find in (_by_id, _by_label, _by_bold, _by_number, _by_story, _by_criteria, _by_statement)):
        result.guessed = True
        result.warnings.append("No headings found; treated each blank-line separated block as one requirement (first line = title).")
        for n, l in enumerate(lines):
            if (n == 0 or l.after_blank and not l.bullet and label_of(l) is None) and not l.text.endswith(","):       # "Hi team," / "Thanks,"
                l.level = 2
    sections, before = _sections(lines)
    result.skipped = [t for t in before if t.strip()]
    raw_titles = [s.title for s in sections]
    for s in sections:
        if s.item is None:
            _read_body(s)
    marked = [s.level for s in sections if s.strong]          # chapters around clearly marked requirements are background: "1. Purpose", "Test data"
    chapter_level = min(marked) - 1 if marked else 0
    parent: _Section | None = None                          # a requirement whose sub-headings describe parts of it
    for n, s in enumerate(sections):
        has_parts = n + 1 < len(sections) and sections[n + 1].level > s.level
        name = norm_label(s.title or raw_titles[n])
        if parent and s.level > parent.level:
            if not s.strong:
                parent.acs += [f"{s.title}: {a}" for a in s.acs]
                parent.desc = f"{parent.desc} {s.title}: {s.desc}".strip() if s.desc else parent.desc
                parent.notes = f"{parent.notes} {s.notes}".strip()
                s.level = -1
                continue
        else:
            parent = None
        ranked = known_priority(name) if re.fullmatch(r"(?:must|should|could|won t|nice to) have|(?:high|medium|low) priority", name) else None
        if s.item is None and not s.explicit and (name in CONTAINERS or ranked) and not has_parts and s.lines:      # "Functional requirements" / "Must have", one per line
            joined = _statements(s.lines)
            made = [_Section(l.text, l.no, s.level + 1) for l in joined if l.bullet or l.number or _is_statement(l)]
            for part in made:
                part_title = part.title
                _read_body(part)
                part.prio = part.prio or ranked
                if item := _finish(part, part_title):
                    result.items.append(item)
            if made:
                result.skipped += [l.text for l in joined if not (l.bullet or l.number or _is_statement(l))]
                continue
        empty_title = n == 0 and not s.lines and s.item is None and any(x.lines or x.item for x in sections[1:]) and not ID_LINE.match(raw_titles[0]) \
            and not _STATEMENT.search(raw_titles[0])
        background = s.level <= chapter_level or name in CHAPTERS or name in CONTAINERS
        if has_parts and s.strong and s.item is None:
            parent = s
        elif has_parts or empty_title or s.item is None and not s.strong and background:
            body = " ".join(l.text for l in s.lines)
            result.skipped.append(f"{raw_titles[n] or 'text without a title'}{': ' if body else ''}{body}")
            s.level = -1
            continue
        if s.item is None:
            s.no = s.no or 0
        result.items.append(RequirementItem(title="?", location=str(n)))       # filled below: sub-headings may still add to it
    ready: list[RequirementItem] = []
    for it in result.items:
        if it.title == "?" and it.location.isdigit():
            n = int(it.location)
            if (item := _finish(sections[n], raw_titles[n])) is None:
                continue
            it = item
        ready.append(it)
    result.items = ready
    return result
