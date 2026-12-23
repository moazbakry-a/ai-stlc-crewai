"""The words people use for the parts of a requirement, and the record every reader produces."""
from __future__ import annotations

import re
import unicodedata

from pydantic import BaseModel, Field

from ...domain.enums import Priority


class UnsupportedInput(Exception):
    """Raised for inputs we deliberately do not handle (scanned PDF, unknown extension, oversize files)."""


class RequirementItem(BaseModel):
    title: str
    description: str = ""
    priority: Priority = Priority.MEDIUM
    notes: str = ""
    acceptance_criteria: list[str] = Field(default_factory=list)
    location: str = ""
    hint: str = ""                       # what the reader had to assume; shown before the import, not stored


AC, DONE, DESC, NOTES, PRIO, TITLE, ID, META = "ac", "done", "description", "notes", "priority", "title", "id", "meta"
_NAMES: dict[str, tuple[str, ...]] = {
    AC: ("acceptance criteria", "acceptance criterion", "acceptance criterias", "acceptance", "acceptance conditions", "acceptance condition", "acceptance tests",
         "acceptance test", "acceptance scenarios", "acceptance rules", "ac", "acs", "a/c", "criteria", "criterion", "success criteria", "success conditions", "pass criteria",
         "conditions of satisfaction", "condition of satisfaction", "conditions of acceptance", "satisfaction criteria", "verification criteria", "fit criterion", "fit criteria",
         "expected behaviour", "expected behavior", "expected behaviours", "expected behaviors", "expected result", "expected results", "expected outcome", "expected outcomes",
         "business rules", "business rule", "validation rules", "validations", "rules", "scenarios", "test scenarios", "checklist",
         "akzeptanzkriterien", "critères d acceptation", "critères d acceptance", "criterios de aceptación", "critérios de aceitação", "criteri di accettazione",
         "acceptatiecriteria", "kryteria akceptacji", "معايير القبول"),
    DONE: ("definition of done", "dod"),
    DESC: ("description", "story", "user story", "details", "detail", "narrative", "requirement description", "requirement text", "requirement statement", "statement", "goal",
           "objective", "purpose", "background", "context", "overview", "rationale"),
    NOTES: ("notes", "note", "comments", "comment", "remarks", "remark", "assumptions", "assumption", "constraints", "constraint", "dependencies", "dependency", "out of scope",
            "open questions", "additional information", "additional notes", "preconditions", "precondition", "pre conditions", "prerequisites", "prerequisite", "postconditions",
            "steps", "main flow", "basic flow", "alternative flow", "alternate flow", "exceptions", "links", "attachments"),
    PRIO: ("priority", "prio", "importance", "moscow", "moscow priority", "business priority", "priorität", "priorité", "prioridad", "prioridade", "الأولوية"),
    TITLE: ("title", "name", "requirement", "requirement title", "requirement name", "feature", "feature name", "summary", "story title", "story name", "user story title",
            "use case", "use case name", "headline", "card"),
    ID: ("id", "req id", "requirement id", "requirement no", "requirement number", "req no", "story id", "user story id", "issue key", "issue id", "key", "ref", "reference", "no", "nr",
         "number", "s no", "sr no", "sl no", "ticket"),
    META: ("status", "owner", "author", "version", "date", "type", "category", "module", "component", "estimate", "story points", "points", "sprint", "epic", "source", "actor",
           "actors", "assignee", "reporter", "labels", "tags", "release", "stakeholder", "stakeholders", "area", "risk", "severity"),
}
_FIELD = {name: kind for kind, names in _NAMES.items() for name in names}
# chapters that hold requirements but are none themselves, and chapters that hold background information only
CONTAINERS = {"requirements", "functional requirements", "non functional requirements", "nonfunctional requirements", "user stories", "stories", "features", "use cases", "epics",
              "business requirements", "system requirements", "product requirements", "software requirements", "user requirements", "backlog", "product backlog", "scope", "in scope"}
CHAPTERS = {"introduction", "intro", "table of contents", "contents", "glossary", "definitions", "terms", "references", "revision history", "change history", "changelog", "change log",
            "version history", "document history", "document control", "appendix", "about", "about this document", "purpose", "overview", "background", "goals", "objectives",
            "out of scope", "assumptions", "constraints", "dependencies", "stakeholders", "notes", "open questions", "approvals", "sign off", "summary", "executive summary"}


def norm_label(text: str) -> str:
    """'3.1 **Acceptance_Criteria (AC):**' and 'acceptanceCriteria' -> 'acceptance criteria'."""
    t = unicodedata.normalize("NFKC", text)
    t = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", t)
    t = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", t)
    t = re.sub(r"[^\w/&]+|_", " ", t).casefold()
    return " ".join(re.sub(r"^\s*(?:\d+\s+)+", "", t).split())


def field_of(label: str) -> str | None:
    """The part of a requirement a label stands for, or None. Exact names only: a sentence that merely contains such a word is not a label."""
    n = norm_label(label)
    return _FIELD.get(n) or _FIELD.get(re.sub(r"\s*\d+$", "", n))


def column_of(header: str) -> str | None:
    """Like field_of, for table headers and data keys, where 'Acceptance Criteria / Tests' or 'Req. description' are unambiguous."""
    n = norm_label(header)
    if n in ("given", "when", "then", "scenario"):
        return n
    if kind := field_of(header):
        return kind
    if header.strip() == "#":
        return ID
    if (inner := re.search(r"\(([^)]+)\)", header)) and (kind := field_of(inner.group(1))):       # Jira: "Custom field (Acceptance Criteria)"
        return kind
    words = n.split()
    if not words or len(words) > 5:
        return None
    if "acceptance" in words or "criteria" in words or "expected" in words:
        return AC
    if words[0].startswith("prio") or words[-1].startswith("prio"):
        return PRIO
    if words[-1] in ("id", "no", "nr", "number", "key", "ref") and len(words) <= 3:
        return ID
    if words[-1] in ("description", "statement", "text", "details", "story"):
        return DESC
    if words[-1] in ("title", "name", "summary") or words[-1] in ("requirement", "requirements", "feature") and len(words) <= 3:
        return TITLE
    if words[-1] in ("notes", "comments", "remarks", "assumptions"):
        return NOTES
    return None


_LEVELS = {Priority.HIGH: r"high|highest|h|p[01]|1|crit\w*|must(?: have)?|blocker|urgent|essential|mandatory|major|very high",
           Priority.MEDIUM: r"med\w*|m|p2|2|should(?: have)?|normal|moderate|average",
           Priority.LOW: r"low|lowest|l|p[3-5]|[345]|could(?: have)?|won'?t(?: have)?|minor|trivial|optional|nice to have"}


def known_priority(text: str) -> Priority | None:
    t = " ".join(re.sub(r"[^\w' ]+", " ", (text or "").casefold()).split())
    for level, words in _LEVELS.items():
        if re.match(rf"(?:{words})(?: priority)?\b", t):
            return level
    return None


def priority_of(text: str) -> Priority:
    return known_priority(text) or Priority.MEDIUM


# ------------------------------------------------------------------------------------------ titles
_KIND = r"requirement|user story|story|use case|feature|epic"
# "REQ-12: Login", "User story 3 - Reset password", "SHOP-123 Login" (any tracker key; AC-1 and TC-1 number other things)
_ID = rf"(?:(?i:{_KIND})\s+(?=[A-Z]+-\d))?(?:(?i:REQ|FR|NFR|US|BR|UC|{_KIND})[-_\s]?\d+(?:\.\d+)*|(?!AC-|TC-)[A-Z][A-Z0-9]{{1,9}}-\d+(?:\.\d+)*)"
ID_LINE = re.compile(rf"^\s*{_ID}(?:\s*[:.)\-–—|]\s*|\s+(?=[A-Z\"'(]))(\S.*?)\s*$")
_ID_PREFIX = re.compile(rf"^\s*(?:{_ID}(?:\s*[:.)\-–—|]\s*|\s+|$)|(?i:REQ|title|{_KIND})\s*[:\-–—]\s*)")
_PRIO_TAG = re.compile(r"(?i)\s*[\[(]\s*(?:priority\s*[:=-]?\s*)?(highest|high|medium|low|lowest|critical|must|should|could|p[0-5])(?:\s+(?:priority|have))?\s*[\])]\s*")
STORY = re.compile(r"(?i)^\s*(?:user story\s*:\s*)?as (?:an?|the)\s+(.+?),?\s+(?:i|we)\s+(?:want|need|would like|wish|can|should be able|must be able|expect)\b\s*(?:to\s+)?(?:be able to\s+)?"
                   r"(.+?)(?:,?\s+(?:so that|so|in order to|because)\b.*)?[.\s]*$", re.DOTALL)


def story_title(text: str) -> str:
    """'As a user, I want to log in so that ...' -> 'Log in'."""
    hit = STORY.match(" ".join(text.split()))
    return hit.group(2)[:1].upper() + hit.group(2)[1:] if hit else ""


def clean_title(raw: str) -> tuple[str, Priority | None]:
    """The title without numbering, IDs and tags, and the priority when the title carries one: '3.1 REQ-7: **Login** [High]'."""
    t = re.sub(r"\*\*|__|`", "", raw).strip().rstrip("#").strip()
    while t and (unicodedata.category(t[0]) in ("So", "Sk") or t[0].isspace()):              # a decorating emoji
        t = t[1:]
    t = re.sub(r"^\d+(?:\.\d+)*[.):]?\s+(?=\S)", "", t) if not re.match(r"^\d+\s+[a-z]", t) else t
    prio = None
    if tag := _PRIO_TAG.search(t):
        prio = known_priority(tag.group(1))
        t = (t[:tag.start()] + " " + t[tag.end():]).strip()
    for _ in range(2):                                       # "Story: US-3 - Login"
        t = _ID_PREFIX.sub("", t, count=1).strip()
    t = t.rstrip(":").strip()
    return (story_title(t) or t)[:200], prio
