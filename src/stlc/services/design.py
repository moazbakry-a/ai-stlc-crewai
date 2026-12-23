"""Normalise an AI-produced design into the persisted form: collision-safe IDs, stable IDs across revisions, derived matrices."""
from __future__ import annotations

from ..database.store import Store, content_hash
from ..domain import models as m
from . import traceability as tr


def normalize_design(pkg: m.TestDesignPackage, previous: m.TestDesignPackage | None, store: Store, baseline: m.RequirementsBaseline,
                     plan_ref: m.ArtifactRef) -> m.TestDesignPackage:
    prev_tc = {t.id: t for t in previous.test_cases} if previous else {}
    prev_ts = {s.id: s for s in previous.scenarios} if previous else {}
    tc_map: dict[str, str] = {}
    ts_map: dict[str, str] = {}
    # one ID per ITEM, not per AI-supplied ID: two different cases both called "TC-3" must not end up sharing one. References by that
    # ID (scenario -> case) mean the first of them.
    tc_ids: list[str] = []
    for t in pkg.test_cases:
        tc_ids.append(t.id if t.id in prev_tc and t.id not in tc_ids else store.next_id("TC"))
        tc_map.setdefault(t.id, tc_ids[-1])
    ts_ids: list[str] = []
    for s in pkg.scenarios:
        ts_ids.append(s.id if s.id in prev_ts and s.id not in ts_ids else store.next_id("TS"))
        ts_map.setdefault(s.id, ts_ids[-1])

    def sig(t: m.TestCase) -> str:
        return content_hash(t.model_dump(mode="json", exclude_none=True) | {"id": "", "version": 0})
    cases: list[m.TestCase] = []
    for t, tc_id in zip(pkg.test_cases, tc_ids, strict=True):
        new = t.model_copy(update={"id": tc_id, "scenario_id": ts_map.get(t.scenario_id, t.scenario_id)})
        old = prev_tc.get(new.id)
        version = 1 if old is None else (old.version if sig(old) == sig(new) else old.version + 1)
        cases.append(new.model_copy(update={"version": version}))
    scenarios = [s.model_copy(update={"id": ts_id, "related_case_ids": [tc_map.get(c, c) for c in s.related_case_ids]})
                 for s, ts_id in zip(pkg.scenarios, ts_ids, strict=True)]
    for s in scenarios:                                   # relate every case to its scenario even if the AI forgot
        s.related_case_ids = sorted(set(s.related_case_ids) | {c.id for c in cases if c.scenario_id == s.id})
    out = pkg.model_copy(update={"test_cases": cases, "scenarios": scenarios, "plan_id": plan_ref.artifact_id, "plan_version": plan_ref.version,
                                 "baseline_id": baseline.artifact_id, "baseline_version": baseline.version})
    out.regression_candidates = sorted({c.id for c in cases if c.regression_candidate} | {tc_map.get(x, x) for x in pkg.regression_candidates if tc_map.get(x, x) in {c.id for c in cases}})
    out.coverage_matrix = tr.build_coverage_matrix(baseline, out) + [e for e in pkg.coverage_matrix if e.ac_id not in {a.id for _, a in tr.testable_acs(baseline)}]
    return out
