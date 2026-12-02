"""`stlc validate`: integrity of the local STLC database (hashes, approvals, references, traceability)."""
from __future__ import annotations

from ...database.store import Store, content_hash
from ...domain import models as m
from .. import traceability as tr


def check_integrity(store: Store) -> list[str]:
    problems: list[str] = []
    arts = store.list_artifacts()
    index = {(a.display_id, a.version): a for a in arts}
    for a in arts:
        if content_hash(a.content) != a.content_hash:
            problems.append(f"{a.display_id} v{a.version}: stored hash does not match its content (tampering or corruption).")
        try:
            a.model()
        except Exception as e:      # noqa: BLE001
            problems.append(f"{a.display_id} v{a.version}: content no longer validates against its schema ({str(e)[:80]}).")
    for ap in store.list_approvals():
        a = index.get((ap.artifact_id, ap.artifact_version))
        if a is None:
            problems.append(f"{ap.approval_id}: approves {ap.artifact_id} v{ap.artifact_version}, which does not exist.")
        elif a.content_hash != ap.artifact_hash:
            problems.append(f"{ap.approval_id}: approved hash differs from the stored artifact hash.")
    st = store.get_workflow()
    for name in ("baseline", "readiness", "plan", "design", "automation", "approved_automation", "outcome", "report"):
        ref = getattr(st, name)
        if ref is not None and (ref.artifact_id, ref.version) not in index:
            problems.append(f"workflow.{name} points to missing {ref.artifact_id} v{ref.version}.")
    if st.design and st.baseline:
        d: m.TestDesignPackage = store.load(st.design)
        b: m.RequirementsBaseline = store.load(st.baseline)
        for e in tr.build_coverage_matrix(b, d):
            if not e.test_case_ids and not e.uncovered_reason:
                problems.append(f"{e.ac_id}: testable acceptance criterion has neither a test case nor an uncovered reason.")
    return problems
