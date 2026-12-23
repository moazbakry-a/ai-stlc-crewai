"""Requirement draft -> confirmed immutable baseline. Stable REQ/AC IDs; edits create a NEW baseline version."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from ..database.store import Store, now_iso
from ..domain import models as m
from ..domain.enums import ArtifactType, Decision, Gate
from . import traceability as tr
from .ingestion.parsers import ParseResult, RequirementItem
from .validation.validators import validate_baseline

DRAFT_KEY = "requirements_draft"


def match_criteria(old: list[m.AcceptanceCriterion], lines: list[str]) -> list[m.AcceptanceCriterion | None]:
    """For each edited line, the criterion it was before (None: a new one). An ID must stay with its MEANING: matching by position alone
    would, after deleting the first line, hand every ID to the next criterion and point existing test cases at the wrong one."""
    def norm(t: str) -> str:
        return re.sub(r"\W+", " ", t.casefold()).strip()

    def similarity(a: str, b: str) -> float:
        short, long = sorted((norm(a), norm(b)), key=len)
        if " " in short and short in long:                             # detail was added or taken away: "logout works" -> "logout works within 2 seconds"
            return 1.0
        return SequenceMatcher(None, short, long).ratio()
    out: list[m.AcceptanceCriterion | None] = [None] * len(lines)
    free = list(old)
    for i, line in enumerate(lines):                                   # 1. unchanged text
        hit = next((a for a in free if norm(a.text) == norm(line)), None)
        if hit is not None:
            out[i] = hit
            free.remove(hit)
    pairs = sorted(((similarity(a.text, lines[i]), -i, a) for i in range(len(lines)) if out[i] is None for a in free),
                   key=lambda p: p[:2], reverse=True)
    for ratio, neg_i, a in pairs:                                      # 2. reworded text: the most similar pairs first
        if ratio >= 0.6 and out[-neg_i] is None and a in free:
            out[-neg_i] = a
            free.remove(a)
    if len(lines) >= len(old):                                         # 3. rewritten in place: no line was removed, same position
        for i, a in enumerate(old):
            if out[i] is None and a in free:
                out[i] = a
                free.remove(a)
    return out


class RequirementsService:
    def __init__(self, store: Store):
        self.store = store

    # ---- draft
    def get_draft(self) -> m.RequirementsBaseline:
        raw = self.store.get_json(DRAFT_KEY)
        return m.RequirementsBaseline.model_validate(raw) if raw else m.RequirementsBaseline()

    def save_draft(self, draft: m.RequirementsBaseline) -> None:
        self.store.set_json(DRAFT_KEY, draft.model_dump(mode="json"))

    def clear_draft(self) -> None:
        self.save_draft(m.RequirementsBaseline())

    def _to_requirement(self, it: RequirementItem, source: m.SourceRef | None) -> m.Requirement:
        rid = self.store.next_id("REQ")
        acs = [m.AcceptanceCriterion(id=self.store.next_id("AC"), text=t) for t in it.acceptance_criteria if t.strip()]
        src = source.model_copy(update={"location": it.location}) if source else None
        return m.Requirement(id=rid, title=it.title, description=it.description, priority=it.priority, notes=it.notes,
                             acceptance_criteria=acs, source=src)

    def add_items(self, items: list[RequirementItem], source: m.SourceRef | None = None, openapi_summary: str = "") -> list[str]:
        d = self.get_draft()
        new = [self._to_requirement(i, source) for i in items]
        d.requirements.extend(new)
        if openapi_summary:
            d.openapi_summary = openapi_summary
        if source and all(s.file_hash != source.file_hash for s in d.sources):
            d.sources.append(source)
        self.save_draft(d)
        self.store.audit("REQUIREMENTS_DRAFT_ADDED", details={"count": len(new), "source": source.filename if source else "manual"})
        return [r.id for r in new]

    def add_parsed(self, parsed: ParseResult) -> list[str]:
        """Importing the identical file twice is a no-op (same SHA-256) so a retry never duplicates requirements. Once everything that
        came from the file was removed from the draft, it can be imported again."""
        if any(s.file_hash == parsed.source.file_hash for s in self.get_draft().sources):
            return []
        return self.add_items(parsed.items, parsed.source, parsed.openapi_summary)

    def update_from_text(self, requirement_id: str, title: str, description: str, priority: str, notes: str, ac_lines: list[str]) -> None:
        """Edit a draft requirement. Each AC keeps its ID when its line is moved or reworded; new lines get new IDs."""
        d = self.get_draft()
        for r in d.requirements:
            if r.id != requirement_id:
                continue
            lines = [l.strip() for l in ac_lines if l.strip()]
            before = match_criteria(r.acceptance_criteria, lines)
            r.acceptance_criteria = [old.model_copy(update={"text": t}) if old else m.AcceptanceCriterion(id=self.store.next_id("AC"), text=t)
                                     for t, old in zip(lines, before, strict=True)]
            r.title, r.description, r.notes, r.priority = title.strip(), description.strip(), notes.strip(), m.Priority(priority)
        self.save_draft(d)

    def add_manual(self, title: str, description: str, priority: str, notes: str, acs: list[str]) -> str:
        item = RequirementItem(title=title.strip(), description=description.strip(), notes=notes.strip(),
                               acceptance_criteria=[a.strip() for a in acs if a.strip()], location="manual entry")
        item.priority = m.Priority(priority)
        return self.add_items([item], None)[0]

    def remove(self, requirement_id: str) -> None:
        d = self.get_draft()
        gone = next((r for r in d.requirements if r.id == requirement_id), None)
        d.requirements = [r for r in d.requirements if r.id != requirement_id]
        if gone and gone.source and all(r.source is None or r.source.file_hash != gone.source.file_hash for r in d.requirements):
            d.sources = [s for s in d.sources if s.file_hash != gone.source.file_hash]
        self.save_draft(d)

    def update(self, requirement: m.Requirement) -> None:
        d = self.get_draft()
        d.requirements = [requirement if r.id == requirement.id else r for r in d.requirements]
        self.save_draft(d)

    def load_baseline_into_draft(self, ref: m.ArtifactRef) -> None:
        """Start editing a copy of an existing baseline (IDs preserved; confirming creates a NEW version)."""
        b: m.RequirementsBaseline = self.store.load(ref)
        self.save_draft(b.model_copy(update={"stakeholder_review_confirmed": False}))

    # ---- baseline
    def confirm_baseline(self, reviewer: str, stakeholder_review_confirmed: bool, lineage: str | None = None) -> tuple[m.ArtifactRef, m.ValidationResult]:
        d = self.get_draft().model_copy(update={"stakeholder_review_confirmed": stakeholder_review_confirmed, "created_at": now_iso()})
        v = validate_baseline(d)
        if v.has_blocker:
            raise ValueError("Cannot confirm the baseline: " + "; ".join(f.message for f in v.blockers))
        ref = self.store.save_artifact(ArtifactType.REQUIREMENTS_BASELINE, d, display_id=lineage, created_by=reviewer)
        saved: m.RequirementsBaseline = self.store.load(ref)
        self.store.add_links(tr.baseline_links(saved))
        self.store.record_approval(Gate.BASELINE, ref, Decision.APPROVED, reviewer, "Requirements baseline confirmed by the user")
        self.store.audit("BASELINE_CONFIRMED", actor=reviewer, gate=Gate.BASELINE.value, details=ref.model_dump())
        self.store.activity("DECISION", "reviewer", f"{reviewer} confirmed requirements {ref.artifact_id} v{ref.version}",
                            gate=Gate.BASELINE.value, decision=Decision.APPROVED.value, artifact=ref.artifact_id, version=ref.version, reviewer=reviewer)
        return ref, v
