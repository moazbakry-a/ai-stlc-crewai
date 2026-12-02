"""Requirement -> AC -> test case -> script -> latest result matrix (used by the UI, exports and tests)."""
from __future__ import annotations

from ...database.store import Store
from ...domain import models as m


def traceability_rows(store: Store, state: m.WorkflowState) -> list[dict]:
    if not (state.baseline and state.design):
        return []
    b: m.RequirementsBaseline = store.load(state.baseline)
    d: m.TestDesignPackage = store.load(state.design)
    pkg = store.load(state.automation) if state.automation else None
    outcome = store.load(state.outcome) if state.outcome else None
    final = {r.test_case_id: r for r in outcome.final_results} if outcome else {}
    scripts: dict[str, list[str]] = {}
    for rec in (pkg.records if pkg else []):
        for fn in rec.functions:
            for tc in fn.test_case_ids:
                scripts.setdefault(tc, []).append(f"{rec.file_path}::{fn.test_function}")
    rows = []
    for r in b.requirements:
        for ac in r.acceptance_criteria or [m.AcceptanceCriterion(id="-", text="(no acceptance criteria)", testable=False)]:
            cases = [t for t in d.test_cases if ac.id in t.ac_ids]
            if not cases:
                rows.append({"Requirement": r.id, "Acceptance criterion": ac.id, "Test case": "-", "Script": "-", "Result": "-", "Health": "-"})
            for t in cases:
                res = final.get(t.id)
                rows.append({"Requirement": r.id, "Acceptance criterion": ac.id, "Test case": t.id, "Script": ", ".join(scripts.get(t.id, [])) or "-",
                             "Result": res.status.value if res else "-", "Health": res.execution_health.value if res else "-"})
    return rows
