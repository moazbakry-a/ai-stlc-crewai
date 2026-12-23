"""Turns lines into acceptance criteria: bullets of every kind, numbered or lettered lists, plain lines, sub-points and Given/When/Then."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .fields import RequirementItem

_GLYPH = r"[-*+•◦▪▫●○■□►▶‣⁃–—→➢➤➔✓✔✅☐☑·\uf0b7\uf0a7\uf0d8]"
_MARK = re.compile(rf"^(?:{_GLYPH}\s*(?:\[[ xX]?\]\s*)?(?:\(?\d+[.)]\s+)?(?=\S)|\[[ xX]?\]\s+|\(?\d+[.)]\s+|\(?[a-z][.)]\s+|\(?[ivx]{{1,5}}[.)]\s+|\d+(?:\.\d+)+[.)]?\s+(?=[A-Z\"'(])|o\s+(?=[A-Z]))")
LONE_MARK = re.compile(rf"^\s*(?:{_GLYPH}|o|\(?\d+[.)]|\(?[a-z][.)])\s*$")
AC_NUMBER = re.compile(r"^(?:AC|Acceptance [Cc]riteri(?:on|a))\s*[-_#.]?\s*\d+(?:[.\-]\d+)*\s*[:.)\-–—]?\s*(?=\S)")
_SCENARIO = re.compile(r"(?i)^scenario(?: outline| template)?\s*(?:\d+|#\d+)?\s*(?:[:\-–—.]\s*(.*)|)$")
_STEP = re.compile(r"(?i)^(given|when|then|and|but)\b[:,]?\s+\S")
_NEEDS = {"given": (1,), "when": (1, 2), "then": (1, 2, 3)}             # which stages of a scenario a step may follow


@dataclass
class Line:
    text: str                       # without indentation, bullet and emphasis marks
    no: int = 0
    indent: int = 0
    bullet: bool = False
    bold: bool = False              # the whole line is emphasised
    after_blank: bool = False
    level: int = 0                  # > 0: a heading
    number: str = ""                # "3.1" of a numbered line
    item: RequirementItem | None = None      # a requirement already read from a table row


def split_mark(text: str) -> tuple[bool, str]:
    """-> (is a list item, text without the marker). '-5 degrees' and '*Bold*' are no list items."""
    hit = _MARK.match(text)
    if not hit or text[0] in "-*+" and not text[1:2].isspace() and not text[1:2] == "[":
        return False, text
    return True, text[hit.end():].strip()


@dataclass
class _Item:
    text: str
    indent: int
    bullet: bool
    stage: int = 0                  # scenario progress: 1 titled, 2 given, 3 when, 4 then
    steps: int = 0
    children: int = 0
    titled: bool = False            # "AC-1: Valid login", which the next lines may spell out as Given/When/Then
    last_len: int = 0


class Criteria:
    def __init__(self, wrap: bool = True) -> None:
        self.items: list[_Item] = []
        self.open: list[_Item] = []             # the items a deeper bullet may belong to, outermost first
        self.wrap = wrap            # False inside a table cell, where a line never ends because the page is too narrow

    def __bool__(self) -> bool:
        return bool(self.items)

    def _new(self, text: str, line: Line, **kw) -> None:
        titled = (line.bold or text != line.text) and len(text.split()) <= 12 and not text.endswith(".")
        item = _Item(text, line.indent if line.bullet else -1, line.bullet, last_len=len(line.text), titled=titled, **kw)
        while self.open and self.open[-1].indent >= item.indent:
            self.open.pop()
        self.open.append(item)
        self.items.append(item)

    def add(self, line: Line) -> None:
        text = AC_NUMBER.sub("", line.text).strip()
        numbered = text != line.text
        if not text:
            return
        cur = self.items[-1] if self.items else None
        if (hit := _SCENARIO.match(text)) and (hit.group(1) is not None or len(text.split()) <= 3):
            return self._new((hit.group(1) or "").strip(), line, stage=1)
        if step := _STEP.match(text):
            word = step.group(1).lower()
            if cur and not cur.stage and cur.titled and word in ("given", "when") and not numbered:
                cur.stage = 1
            if cur and cur.stage and not numbered:
                follows = cur.stage in _NEEDS[word] if word in _NEEDS else cur.steps != 1 or cur.stage < 4
                if follows:
                    joint = "" if not cur.text else ", " if cur.steps else ": "       # "Title: Given a, When b, Then c"
                    cur.text = f"{cur.text.rstrip('.,; ') if joint else ''}{joint}{text}"
                    cur.stage, cur.steps, cur.last_len = self._stage(text, cur.stage), cur.steps + 1, len(text)
                    return None
            return self._new(text, line, stage=self._stage(text, 0), steps=1) if word in _NEEDS else self._new(text, line)
        if cur is None or numbered:
            return self._new(text, line)
        if cur.stage == 1 and not cur.steps:                                           # "Scenario: x" explained in plain words
            cur.text, cur.steps, cur.stage = f"{cur.text}: {text}" if cur.text else text, 1, 0
            return None
        if line.bullet:
            while self.open and self.open[-1].indent >= line.indent:
                self.open.pop()
            parent = self.open[-1] if self.open else None
            if parent is None or not parent.bullet and not parent.text.endswith(":"):
                return self._new(text, line)
            parent.children += 1
            if parent.text.endswith(":"):                                              # "The password must have:" - every sub-point can fail on its own
                return self._new(f"{parent.text} {text}", line)
            parent.text = f"{parent.text.rstrip('.;,')}{': ' if parent.children == 1 else '; '}{text}"
            return None
        if self.wrap and self._continues(cur, line, text):
            cur.text, cur.last_len = f"{cur.text} {text}", len(text)
            return None
        return self._new(text, line)

    @staticmethod
    def _stage(text: str, stage: int) -> int:
        low = text.lower()
        for word, value in (("then", 4), ("when", 3), ("given", 2)):
            if re.search(rf"\b{word}\b", low):
                return max(stage, value)
        return stage

    def _continues(self, cur: _Item, line: Line, text: str) -> bool:
        """A long line that was wrapped, as opposed to the next criterion of a list without bullets."""
        if line.after_blank:
            return cur.bullet and line.indent > max(cur.indent, 0)
        if cur.bullet:
            return True
        open_end = not cur.text.endswith((".", "!", "?", ":", ";"))
        return open_end and (text[0].islower() and self.items[0].text[:1].isupper() and cur.last_len >= 40 or cur.last_len >= 75)

    def result(self) -> list[str]:
        return [t for i in self.items if (t := i.text.strip()) and not (i.children and t.endswith(":"))]


def split_inline(text: str) -> list[str]:
    """Several criteria on one line: '1) a 2) b', '• a • b', 'a; b'."""
    text = text.strip()
    marks = list(re.finditer(r"(?:^|(?<=\s))\(?(\d{1,2}|[a-z])[.)]\s+", text))
    if len(marks) >= 2 and marks[0].start() == 0 and marks[0].group(1) in ("1", "a") and [_order(m.group(1)) for m in marks] == list(range(1, len(marks) + 1)):
        ends = [m.start() for m in marks[1:]] + [len(text)]
        parts = [text[m.end():e] for m, e in zip(marks, ends, strict=True)]
    elif re.search(r"[•▪●◦]", text):
        parts = re.split(r"[•▪●◦]", text)
    elif re.match(r"^-\s", text):
        parts = re.split(r"(?:^|\s)-\s+", text)
    else:
        parts = re.split(r"\s*[;|]\s*", text)
        if any(_STEP.match(p) for p in parts[1:]):                 # "Given a; when b; then c" is one criterion
            parts = [text]
    return [p.strip().rstrip(";").strip() for p in parts if p.strip(" ;-")]


def _order(mark: str) -> int:
    return int(mark) if mark.isdigit() else ord(mark) - 96


def criteria_from(text: str) -> list[str]:
    """The criteria in one table cell or data field."""
    lines = [l for l in re.split(r"\n|<br\s*/?>", text or "", flags=re.IGNORECASE) if l.strip()]
    if len(lines) == 1:
        lines = split_inline(lines[0])
    out = Criteria(wrap=False)
    for raw in lines:
        bullet, body = split_mark(re.sub(r"\*\*", "", raw).strip())
        out.add(Line(body, indent=len(raw) - len(raw.lstrip()), bullet=bullet))
    return out.result()
