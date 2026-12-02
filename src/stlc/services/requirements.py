"""Requirement draft -> confirmed immutable baseline. Stable REQ/AC IDs; edits create a NEW baseline version."""
from __future__ import annotations

from ..database.store import Store, now_iso
from ..domain import models as m
from ..domain.enums import ArtifactType, Decision, Gate
from . import traceability as tr
from .ingestion.parsers import ParseResult, RequirementItem
from .validation.validators import validate_baseline

DRAFT_KEY = "requirements_draft"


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
        """Importing the identical file twice is a no-op (same SHA-256) so a retry never duplicates requirements."""
        if any(s.file_hash == parsed.source.file_hash for s in self.get_draft().sources):
            return []
        return self.add_items(parsed.items, parsed.source, parsed.openapi_summary)

    def update_from_text(self, requirement_id: str, title: str, description: str, priority: str, notes: str, ac_lines: list[str]) -> None:
        """Edit a draft requirement; existing AC IDs are kept in order, new lines get new IDs (IDs stay stable across edits)."""
        d = self.get_draft()
        for r in d.requirements:
            if r.id != requirement_id:
                continue
            lines = [l.strip() for l in ac_lines if l.strip()]
            old = r.acceptance_criteria
            r.acceptance_criteria = [m.AcceptanceCriterion(id=old[i].id if i < len(old) else self.store.next_id("AC"), text=t, testable=old[i].testable if i < len(old) else True)
                                     for i, t in enumerate(lines)]
            r.title, r.description, r.notes, r.priority = title.strip(), description.strip(), notes.strip(), m.Priority(priority)
        self.save_draft(d)

    def add_manual(self, title: str, description: str, priority: str, notes: str, acs: list[str]) -> str:
        item = RequirementItem(title=title.strip(), description=description.strip(), notes=notes.strip(),
                               acceptance_criteria=[a.strip() for a in acs if a.strip()], location="manual entry")
        item.priority = m.Priority(priority)
        return self.add_items([item], None)[0]

    def remove(self, requirement_id: str) -> None:
        d = self.get_draft()
        d.requirements = [r for r in d.requirements if r.id != requirement_id]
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
        return ref, v
