"""Reading a free-form file with AI, for text whose layout the rules cannot follow. The AI only sorts what the file says: every criterion it returns
is compared with the file here, and what is not in it is left out, so a requirement can never be invented by a model."""
from __future__ import annotations

import re
from collections import Counter
from difflib import SequenceMatcher

from ...domain import models as m
from .fields import RequirementItem
from .parsers import MAX_ITEMS, ParseResult

# words that turn a sentence around: one that is dropped or added makes it another requirement
_NEGATIONS = {"only", "except", "unless", "not", "no", "never", "cannot", "without", "neither", "nor", "none", "nicht", "kein", "keine", "pas", "sans", "nunca", "sin", "لا", "ليس"}
_FILLERS = {"given", "when", "then", "and", "but", "the", "a", "an", "is", "are", "be", "to", "of", "in", "that", "it", "if", "with"}


def _words(text: str) -> list[str]:
    text = re.sub(r"(?i)n['’]t\b", " not", re.sub(r"(?i)\bcan['’]t\b|\bcannot\b", "can not", text))
    return re.findall(r"\d+(?:[.,]\d+)*|\w+", text.casefold())


class Source:
    """The file as a sequence of words, to look criteria up in."""

    def __init__(self, text: str) -> None:
        self.words: list[str] = []
        self.clause: list[int] = []             # which clause each word is in
        for n, part in enumerate(re.split(r"[.!?;:,](?=\s|$)|\n\s*\n|\n\s*(?=[-*•\d])", text)):
            found = _words(part)
            self.words += found
            self.clause += [n] * len(found)
        self.known = set(self.words)

    def _passage(self, wanted: Counter, size: int) -> tuple[float, int, int]:
        """The stretch of the file (from, to) that has most of these words."""
        have: Counter = Counter()
        hits, best, at = 0, -1, 0
        for i, w in enumerate(self.words):
            if have[w] < wanted[w]:
                hits += 1
            have[w] += 1
            if i >= size:
                old = self.words[i - size]
                have[old] -= 1
                if have[old] < wanted[old]:
                    hits -= 1
            if hits > best:
                best, at = hits, i
        return best / max(1, sum(wanted.values())), max(0, at - size + 1), at + 1

    def known_text(self, text: str) -> str:
        """A description or a note, or "" when most of its words are not in the file."""
        words = _words(text)
        return text.strip() if words and sum(w in self.known for w in words) >= 0.8 * len(words) else ""

    def supports(self, criterion: str) -> bool:
        """True when the file says this: nearly all words stand close together, every number is there, and no 'not' was added or dropped."""
        words = _words(criterion)
        content = [w for w in words if w not in _FILLERS]
        if not content or any(w[0].isdigit() and w not in self.known for w in content):
            return False
        share, start, end = self._passage(Counter(content), 2 * len(words) + 12)
        if share < 0.8:
            return False
        passage = self.words[start:end]
        blocks = [b for b in SequenceMatcher(None, words, passage, autojunk=False).get_matching_blocks() if b.size]
        taken = {i for b in blocks for i in range(b.b, b.b + b.size)}
        used = {i for b in blocks for i in range(b.a, b.a + b.size)}
        first, last = start + blocks[0].b, start + blocks[-1].b + blocks[-1].size - 1
        left_out = {passage[i] for i in range(blocks[0].b, blocks[-1].b + blocks[-1].size) if i not in taken}
        left_out |= {self.words[i] for i in range(max(0, first - 3), first) if self.clause[i] == self.clause[first]}          # "must NOT | show the password"
        left_out |= {self.words[i] for i in range(last + 1, min(len(self.words), last + 4)) if self.clause[i] == self.clause[last]}
        added = {w for i, w in enumerate(words) if i not in used}
        return not _NEGATIONS & (added | left_out) and not any(w[0].isdigit() for w in added)


def unsupported(extraction: m.RequirementsExtraction, source: Source) -> list[str]:
    return [a for r in extraction.requirements for a in r.acceptance_criteria if a.strip() and not source.supports(a)]


def to_result(extraction: m.RequirementsExtraction, parsed: ParseResult) -> ParseResult:
    """The checked result, in the same form the rules produce, with everything that needs a person's eye in its warnings."""
    source = Source(parsed.text)
    invented = set(unsupported(extraction, source))
    items: list[RequirementItem] = []
    for r in extraction.requirements[:MAX_ITEMS]:
        if not r.title.strip():
            continue
        items.append(RequirementItem(title=r.title.strip()[:200], description=source.known_text(r.description), priority=r.priority, notes=source.known_text(r.notes),
                                     acceptance_criteria=[a.strip() for a in r.acceptance_criteria if a.strip() and a not in invented], location="read by AI"))
    if not items:
        return parsed.model_copy(update={"warnings": [*parsed.warnings, "AI found no requirement in this file."]})
    warnings = ["Read by AI: compare the result with your file before you add it."]
    if invented:
        warnings.append(f"{len(invented)} criterion(s) were left out because the file does not say this: " + " / ".join(sorted(invented))[:600])
    told = {w for i in items for w in _words(f"{i.title} {i.description} {i.notes} {' '.join(i.acceptance_criteria)}")}
    unused = [l.strip() for l in parsed.text.split("\n") if len(ws := _words(l)) >= 4 and len([w for w in ws if w in told]) < 0.6 * len(ws)]
    return parsed.model_copy(update={"items": items, "warnings": warnings, "skipped": unused})
