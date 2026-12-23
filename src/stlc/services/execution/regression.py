"""Re-run an approved suite, for example after a bug fix or on a new build, and say what changed. No AI is involved: exactly the code whose
results a human approved is run again, nothing is repaired, and the approved outcome and closure report stay as they are."""
from __future__ import annotations

from ...database.store import Store, id_key, now_iso
from ...domain import models as m
from ...domain.enums import ArtifactType, Decision, Gate, RegressionChange as C, RunPurpose, TestOutcome as O
from .. import traceability as tr
from .loop import ExecutionLoop

SELECTIONS = {"all": "All tests", "not_passed": "Only tests that did not pass last time", "candidates": "Regression candidates of the test design"}


class RegressionError(Exception):
    """An expected, user-facing reason why a regression run cannot start."""


def compare(before: O | None, after: O) -> C:
    """A blocked, skipped or unstable result says nothing about the application, so it is never reported as fixed or newly failing."""
    if after == O.PASSED:
        return C.STILL_PASSING if before == O.PASSED else C.FIXED if before == O.FAILED else C.NOW_PASSING
    if after == O.FAILED:
        return C.STILL_FAILING if before == O.FAILED else C.NEWLY_FAILING
    return C.INCONCLUSIVE


class RegressionService:
    def __init__(self, store: Store, loop: ExecutionLoop):
        self.store, self.loop = store, loop

    # ------------------------------------------------------------------ queries
    def approved_suites(self) -> list[m.ArtifactRef]:
        """Execution outcomes a human approved, newest first: each one names the exact package version its results came from."""
        return [m.ArtifactRef(artifact_id=a.artifact_id, version=a.artifact_version, content_hash=a.artifact_hash)
                for a in reversed(self.store.list_approvals()) if a.gate == Gate.PHASE_3 and a.decision == Decision.APPROVED]

    def history(self, outcome: m.ArtifactRef) -> list[m.RegressionReport]:
        """Regression runs of this suite, oldest first."""
        return [r for a in self.store.list_artifacts(ArtifactType.REGRESSION_REPORT)
                if (r := a.model()).outcome_id == outcome.artifact_id and r.outcome_version == outcome.version]

    def last_known(self, outcome: m.ArtifactRef) -> dict[str, tuple[O, str]]:
        """{test case: (latest result, where it comes from)}. A partial run must not erase what is known about the other tests."""
        known = {r.test_case_id: (r.status, f"{outcome.artifact_id} v{outcome.version}") for r in self.store.load(outcome).final_results}
        for rep in self.history(outcome):
            known.update({r.test_case_id: (r.status, rep.regression_id) for r in rep.results})
        return known

    def select(self, outcome_ref: m.ArtifactRef, selection: str) -> list[str]:
        outcome: m.ExecutionOutcome = self.store.load(outcome_ref)
        pkg = self._package(outcome)
        ids = set(self.loop._tc_nodes(pkg))
        if selection == "not_passed":
            known = self.last_known(outcome_ref)
            ids = {i for i in ids if i not in known or known[i][0] != O.PASSED}
        elif selection == "candidates":
            design = self.store.get_artifact(pkg.design_id, pkg.design_version)
            ids &= {t.id for t in design.model().test_cases if t.regression_candidate} | set(design.model().regression_candidates) if design else set()
        elif selection != "all":
            raise RegressionError(f"Unknown selection '{selection}'. Use one of: {', '.join(SELECTIONS)}.")
        return sorted(ids, key=id_key)

    def _package(self, outcome: m.ExecutionOutcome) -> m.AutomationPackage:
        rec = self.store.get_artifact(outcome.automation_id, outcome.final_automation_version)
        if rec is None:
            raise RegressionError(f"The scripts of this suite ({outcome.automation_id} v{outcome.final_automation_version}) are not stored any more.")
        return rec.model()

    # ------------------------------------------------------------------ run
    def run(self, outcome_ref: m.ArtifactRef, selection: str, cfg: m.ProjectConfig, requested_by: str) -> tuple[m.ArtifactRef, m.RegressionReport]:
        if not self.store.is_approved(Gate.PHASE_3, outcome_ref):
            raise RegressionError("Only a suite whose execution outcome was approved can be run again.")
        outcome: m.ExecutionOutcome = self.store.load(outcome_ref)
        pkg = self._package(outcome)
        if bad := self.loop.automation.verify_integrity(pkg):
            raise RegressionError(f"The script files changed since they were approved: {bad}. They will not be run.")
        selected = self.select(outcome_ref, selection)
        if not selected:
            raise RegressionError("No test matches this selection." + (" Every test passed last time." if selection == "not_passed" else ""))
        before = self.last_known(outcome_ref)
        started = now_iso()
        self.store.audit("REGRESSION_STARTED", actor=requested_by, details={"outcome": outcome_ref.model_dump(), "selection": selection, "tests": len(selected),
                                                                           "automation": f"{pkg.artifact_id} v{pkg.version}"})
        pkg_ref = m.ArtifactRef(artifact_id=pkg.artifact_id, version=pkg.version, content_hash="")
        seen = {a.display_id for a in self.store.list_artifacts(ArtifactType.EXECUTION_RUN)}
        first = self.loop._run_tests(pkg_ref, pkg, selected, RunPurpose.REGRESSION, 1, cfg)
        settled = self.loop._settle(pkg_ref, pkg, first, cfg)                       # the same bounded reruns as the approved run: a flaky failure is not a regression
        results = [settled[tc][1] for tc in selected if tc in settled]
        changes = [m.RegressionDelta(test_case_id=r.test_case_id, before=before[r.test_case_id][0].value if r.test_case_id in before else "",
                                     before_source=before[r.test_case_id][1] if r.test_case_id in before else "", after=r.status.value,
                                     change=compare(before[r.test_case_id][0] if r.test_case_id in before else None, r.status)) for r in results]
        report = m.RegressionReport(
            outcome_id=outcome_ref.artifact_id, outcome_version=outcome_ref.version, automation_id=pkg.artifact_id, automation_version=pkg.version,
            design_id=pkg.design_id, design_version=pkg.design_version, selection=selection, requested_by=requested_by, environment_label=cfg.env_label,
            target=cfg.web_base_url or cfg.api_base_url, started_at=started, finished_at=now_iso(), selected_test_ids=selected, results=results,
            run_ids=[a.display_id for a in self.store.list_artifacts(ArtifactType.EXECUTION_RUN) if a.display_id not in seen],
            totals=tr.totals_from(results, selected), changes=changes)
        ref = self.store.save_artifact(ArtifactType.REGRESSION_REPORT, report, created_by="execution_agent")
        broke = [c.test_case_id for c in changes if c.change == C.NEWLY_FAILING]
        self.store.audit("REGRESSION_FINISHED", details={"report": ref.artifact_id, "newly_failing": broke, "totals": report.totals.model_dump()})
        return ref, self.store.load(ref)
