"""Execution + bounded self-healing loop (Phase 3). Deterministic code owns every limit; the agents only diagnose/repair."""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

from ...config.settings import Settings
from ...database.store import Store, id_key
from ...domain import models as m
from ...domain.enums import ArtifactType, ExecutionHealth as H, RepairStatus, RunPurpose, TestOutcome as O
from ..automation.grounding import api_context_text
from ..automation.package import AutomationService
from ..redaction import redact
from .. import traceability as tr
from .classifier import Classification, aggregate_attempts, classify, classify_collection_failure, summarize
from .runner import RawResult, RestrictedRunner, RunnerError, RunnerResult

ALLOWED_SCOPE = ["Syntax/import/runtime errors caused by the automation code", "Incorrect or outdated locators (only if the replacement is tied to the same intended element with DOM/accessibility evidence)",
                 "Element waiting/synchronisation errors caused by the script (use Playwright auto-waiting/web-first assertions)",
                 "Flaky automation behaviour after evidence-based diagnosis", "Missing preconditions that the approved test case already states (for example logging in) using the configured credential env-var names", "Hard-coded or non-existent resource IDs, wrong URLs or HTTP methods (use payload.api_context; create prerequisites through the API)", "Other clearly identified script implementation errors that do not change the intended test"]
FORBIDDEN = ["Changing approved test steps or expected results", "Weakening or removing assertions", "Marking a failure as passed without evidence",
             "Skipping/xfailing a test to get green", "Changing application/business logic or production data", "Treating a real application defect as a script defect",
             "Increasing timeouts or adding retries without root-cause reasoning", "Adding or removing test functions or changing Test Case ID mappings"]
REPAIRABLE = (H.AUTOMATION_SCRIPT_ERROR, H.FLAKY_TEST)
RAW_SEVERITY = {"passed": 0, "skipped": 1, "failed": 3, "error": 3}
OUTCOME_SEVERITY = {O.PASSED: 0, O.SKIPPED: 1, O.NOT_RUN: 2, O.UNSTABLE: 3, O.BLOCKED: 4, O.FAILED: 5}


def index_raw_results(results: list[RawResult]) -> tuple[dict[tuple[str, str], RawResult], dict[str, RawResult]]:
    """-> ({(file, function): result}, {function: result}). Several junit entries share a key for parametrized tests
    ("test_x[a]", "test_x[b]"): the WORST one is kept, never simply the last, so a failing parameter set cannot be hidden."""
    raw_by: dict[tuple[str, str], RawResult] = {}
    by_fn: dict[str, RawResult] = {}
    for r in results:
        for key, table in (((r.file, r.function), raw_by), (r.function, by_fn)):
            if key not in table or RAW_SEVERITY.get(r.outcome, 0) > RAW_SEVERITY.get(table[key].outcome, 0):
                table[key] = r  # type: ignore[index]
    return raw_by, by_fn


def pick_worst(items: list):
    """items are tuples whose first element is a Classification. A SKIPPED function must not hide a FAILED one."""
    return max(items, key=lambda c: OUTCOME_SEVERITY.get(c[0].outcome, 0))


def evidence_belongs_to(path: str, function: str) -> bool:
    """Evidence names start with the test's slug: '<fn>.aria.txt' (our conftest) or '...-py-<fn>-chromium/' (pytest-playwright).
    Match the WHOLE slug so evidence of 'test_login_admin' is never attached to 'test_login'."""
    slug = re.sub(r"[^a-z0-9]+", "-", function.lower()).strip("-")
    parts = re.split(r"[\\/]", path.lower())
    for part in parts:
        stem = next((part[:-len(x)] for x in (".aria.txt", ".http.txt") if part.endswith(x)), part)
        stem = re.sub(r"-(chromium|firefox|webkit)$", "", stem)
        if stem == slug or stem.endswith("-" + slug):
            return True
    return False


_ERROR_LINE = re.compile(r"(?m)((?:[A-Z]\w*\.\w+: )?(?:\w+Error|Error|Timeout\w*)\b:? [^\n]{3,200})")


def error_signature(res: m.TestExecutionResult) -> str:
    """The concrete error line (e.g. 'Locator.fill: Error: strict mode violation: get_by_label("Password") resolved to 2 elements'),
    used to recognise tests that fail for the same reason. Durations are dropped; anything else must match exactly."""
    mt = _ERROR_LINE.search(res.stack_trace or "")
    sig = mt.group(1) if mt else res.error_summary
    return re.sub(r"\b\d+(?:\.\d+)?\s*ms\b", "", sig).strip()


@dataclass
class _Issue:
    attempts: int = 0
    closed: bool = False


def function_source(code: str, name: str) -> str:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code[:3000]
    lines = code.splitlines()
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name:
            start = (n.decorator_list[0].lineno if n.decorator_list else n.lineno) - 1
            return "\n".join(lines[start:n.end_lineno])
    return ""


class ExecutionLoop:
    def __init__(self, store: Store, settings: Settings, automation: AutomationService, runner: RestrictedRunner, gateway):
        self.store, self.settings, self.automation, self.runner, self.gateway = store, settings, automation, runner, gateway
        self._asked: set[str] = set()

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _tc_nodes(pkg: m.AutomationPackage) -> dict[str, list[tuple[str, str, str]]]:
        out: dict[str, list[tuple[str, str, str]]] = {}
        for r in pkg.records:
            for fn in r.functions:
                for tc in fn.test_case_ids:
                    out.setdefault(tc, []).append((r.file_path, fn.test_function, r.script_id))
        return out

    def _secrets(self, cfg: m.ProjectConfig) -> list[str]:
        return self.settings.secret_values() + [self.settings.credential(n) for n in cfg.auth_env_var_names]

    def _run_tests(self, ref: m.ArtifactRef, pkg: m.AutomationPackage, tcs: list[str], purpose: RunPurpose, attempt: int,
                   cfg: m.ProjectConfig) -> dict[str, tuple[Classification, m.TestExecutionResult, RawResult | None]]:
        tc_nodes = self._tc_nodes(pkg)
        nodes = sorted({f"{f}::{fn}" for tc in tcs for f, fn, _ in tc_nodes.get(tc, [])})
        run_id = self.store.next_id("RUN")
        run_dir = self.settings.artifacts_dir / "execution" / run_id
        kind = {RunPurpose.INITIAL: "running", RunPurpose.POST_REPAIR: "re-running repaired", RunPurpose.REGRESSION: "regression run of"}.get(purpose, "re-checking")
        self.store.activity("LAB_RUN", "lab", f"{run_id}: {kind} {len(tcs)} test(s)", run=run_id, purpose=purpose.value, tests=list(tcs))
        rr: RunnerResult = self.runner.run(self.automation.workspace_of(pkg), pkg, nodes, run_dir, cfg)
        raw_by, by_fn = index_raw_results(rr.results)
        out: dict[str, tuple[Classification, m.TestExecutionResult, RawResult | None]] = {}
        results: list[m.TestExecutionResult] = []
        for tc in tcs:
            cls_list: list[tuple[Classification, RawResult | None, tuple[str, str, str]]] = []
            for file, fn, script in tc_nodes.get(tc, []):
                raw = raw_by.get((file, fn)) or by_fn.get(fn)
                if raw is None:
                    cls_list.append((classify_collection_failure(rr.stdout, rr.stderr, rr.exit_code, rr.timed_out), None, (file, fn, script)))
                else:
                    cls_list.append((classify(raw.outcome, raw.err_type, raw.message, raw.trace), raw, (file, fn, script)))
            if not cls_list:
                continue
            worst = pick_worst(cls_list)
            cls, raw, (file, fn, script) = worst
            evidence = [p for p in rr.evidence_files if evidence_belongs_to(p, fn)] + [str(rr.junit_path), str(run_dir / "stdout.log")]
            trace = redact(raw.trace if raw else rr.stdout[-3000:], self._secrets(cfg))[:4000]
            res = m.TestExecutionResult(test_case_id=tc, automation_script_id=script, test_function=fn, status=cls.outcome,
                                        execution_health=cls.health, duration=raw.duration if raw else 0.0, attempt=attempt,
                                        error_summary=redact(cls.summary, self._secrets(cfg)), stack_trace=trace,
                                        evidence_paths=[p for p in evidence if Path(p).exists()] if cls.outcome != O.PASSED else [str(rr.junit_path)],
                                        started_at=rr.started_at, finished_at=rr.finished_at, run_id=run_id,
                                        note=summarize(raw.message, "") if raw and raw.outcome == "skipped" else "")
            results.append(res)
            out[tc] = (cls, res, raw)
        report = m.ExecutionRunReport(
            run_id=run_id, purpose=purpose, automation_id=pkg.artifact_id, automation_version=pkg.version,
            target_environment_label=cfg.env_label, selected_test_ids=list(tcs), started_at=rr.started_at, finished_at=rr.finished_at,
            exit_code=rr.exit_code, timed_out=rr.timed_out, results=results, totals=tr.totals_from(results, list(tcs)),
            environment_notes=[redact(rr.stderr[-500:], self._secrets(cfg))] if rr.exit_code not in (0, 1, None) else [],
            artifact_paths=[str(run_dir / "junit.xml"), str(run_dir / "stdout.log"), str(run_dir / "stderr.log")], command_summary=rr.command_summary)
        self.store.save_artifact(ArtifactType.EXECUTION_RUN, report, display_id=run_id, created_by="execution_agent")
        self.store.save_results(run_id, results)
        self.store.add_links(tr.run_links(report))
        self.store.audit("EXECUTION_RUN_RECORDED", details={"run": run_id, "purpose": purpose.value, "tests": len(tcs)})
        t = report.totals
        self.store.activity("LAB_RESULT", "lab", f"{run_id}: {t.passed} passed, {t.failed} failed, {t.blocked} blocked", run=run_id,
                            purpose=purpose.value, results={r.test_case_id: r.status.value for r in results},
                            passed=t.passed, failed=t.failed, blocked=t.blocked)
        return out

    def _settle(self, ref, pkg, first: dict, cfg, force_verify: set[str] = frozenset()) -> dict[str, tuple[Classification, m.TestExecutionResult, RawResult | None]]:
        """Controlled verification reruns (max N) for tests that need them; returns the aggregated per-test verdicts.

        A test keeps being re-run while every attempt so far agrees (all failed / all passed); once the outcomes
        disagree, flakiness is evidenced and further reruns are unnecessary.
        """
        attempts: dict[str, list[Classification]] = {tc: [v[0]] for tc, v in first.items()}
        last = dict(first)
        need = {tc for tc, v in first.items() if v[0].verify_by_rerun or tc in force_verify}
        for i in range(self.settings.flaky_verification_reruns):
            if not need:
                break
            rerun = self._run_tests(ref, pkg, sorted(need), RunPurpose.VERIFICATION, 2 + i, cfg)
            for tc, v in rerun.items():
                attempts[tc].append(v[0])
                last[tc] = v
            need = {tc for tc in need if len({a.outcome == O.PASSED for a in attempts[tc]}) == 1}
        settled = {}
        for tc, atts in attempts.items():
            agg = aggregate_attempts(atts)
            res = first[tc][1].model_copy(update={"status": agg.outcome, "execution_health": agg.health, "error_summary": agg.summary,
                                                  "attempt": len(atts), "run_id": last[tc][1].run_id})
            settled[tc] = (agg, res, first[tc][2])
        return settled

    # ------------------------------------------------------------------ main entry
    def execute(self, approved_ref: m.ArtifactRef, design: m.TestDesignPackage, cfg: m.ProjectConfig) -> tuple[m.ArtifactRef, m.ExecutionOutcome]:
        pkg: m.AutomationPackage = self.store.load(approved_ref)
        bad = self.automation.verify_integrity(pkg)
        if bad:
            raise RunnerError(f"Package files changed since validation/approval: {bad}")
        self._asked = set()
        ref, cur = approved_ref, pkg
        selected = sorted(self._tc_nodes(pkg), key=id_key)
        run_ids_before = {a.display_id for a in self.store.list_artifacts(ArtifactType.EXECUTION_RUN)}
        first = self._run_tests(ref, cur, selected, RunPurpose.INITIAL, 1, cfg)
        settled = self._settle(ref, cur, first, cfg)
        verdict = {tc: v[0] for tc, v in settled.items()}
        final = {tc: v[1] for tc, v in settled.items()}
        raws = {tc: v[2] for tc, v in settled.items()}
        self._resolve_unknowns(final, verdict)
        issues = {tc: _Issue() for tc in final}
        history: list[m.RepairHistoryEntry] = []
        max_cycles = self.settings.max_repair_cycles
        for _cycle in range(max_cycles):
            todo = [tc for tc, r in final.items() if r.execution_health in REPAIRABLE and verdict[tc].eligible_for_repair
                    and not issues[tc].closed and issues[tc].attempts < max_cycles]
            if not todo:
                break
            repaired: list[str] = []
            entries: dict[str, m.RepairHistoryEntry] = {}
            for group in self._group_by_cause(todo, final, cur):
                tc, related = group[0], group[1:]
                for member in group:
                    issues[member].attempts += 1
                req = self._build_request(tc, final[tc], raws.get(tc), cur, ref, design, issues[tc].attempts, history, cfg)
                if related:
                    files = self.automation.files_of(cur)
                    secrets = self.settings.secret_values()
                    req = req.model_copy(update={
                        "related_test_case_ids": related,
                        "related_failures": [f"{r} {final[r].test_function}: {error_signature(final[r])}" for r in related],
                        "code_excerpt": (req.code_excerpt + "".join("\n\n" + redact(function_source(files[req.script_path], final[r].test_function), secrets)
                                                                    for r in related))[:8000]})
                self.store.save_repair(req)
                try:
                    draft = self.gateway.repair(req)
                    result, new_ref, new_pkg, retryable = self._handle_repair(req, draft, cur, ref, design, cfg)
                except Exception as e:      # agent/quota/format problems must never crash the loop
                    result, new_ref, new_pkg, retryable = m.AutomationRepairResult(
                        repair_request_id=req.repair_request_id, status=RepairStatus.UNRESOLVED, root_cause="repair agent unavailable",
                        change_summary=str(e)[:300], repair_attempt_number=req.attempt_number), None, None, False
                self.store.save_repair(req, result)
                self.store.activity("REPAIR", "automation_engineer", f"{', '.join(group)}: repair {result.status.value.lower().replace('_', ' ')}",
                                    tests=list(group), status=result.status.value, version=result.new_package_version)
                for member in group:                # one shared repair, one history entry per test it covers
                    entry = m.RepairHistoryEntry(repair_request_id=req.repair_request_id, test_case_id=member, attempt_number=req.attempt_number,
                                                 status=result.status, summary=result.change_summary or result.root_cause,
                                                 diff_reference=result.diff_reference, package_version_before=cur.version,
                                                 package_version_after=result.new_package_version)
                    entries[member] = entry
                    history.append(entry)
                if result.status == RepairStatus.REPAIRED and new_ref and new_pkg:
                    ref, cur = new_ref, new_pkg
                    repaired.extend(group)
                else:
                    # NOT_ELIGIBLE / agent-declared UNRESOLVED / agent failure close the issue; only a guard-rejected repair may retry
                    for member in group:
                        issues[member].closed = not (retryable and issues[member].attempts < max_cycles)
            if repaired:
                prev_flaky = {tc for tc in repaired if final[tc].execution_health == H.FLAKY_TEST}
                again = self._settle(ref, cur, self._run_tests(ref, cur, repaired, RunPurpose.POST_REPAIR, 1, cfg), cfg, force_verify=prev_flaky)
                for tc, (cls, res, raw) in again.items():
                    if cls.outcome == O.FAILED and cls.health == H.OK:
                        # the test never reached this assertion before the AI rewrote it: the failure is as likely to come from the
                        # repair (e.g. a guessed response shape) as from the product, so it is NOT reported as an application defect
                        cls = Classification(O.BLOCKED, H.AUTOMATION_SCRIPT_ERROR,
                                             f"Assertion failed only after an AI repair changed this test (before: {final[tc].error_summary[:80]}); "
                                             f"not proven to be an application defect - review the repair diff: {res.error_summary[:150]}",
                                             eligible_for_repair=True, root_cause_hint="assertion introduced/exposed by repair", confidence="LOW")
                        res = res.model_copy(update={"status": cls.outcome, "execution_health": cls.health, "error_summary": cls.summary})
                    verdict[tc], final[tc], raws[tc] = cls, res, raw
                    entries[tc].outcome_after = f"{res.status.value}/{res.execution_health.value}"
                self._resolve_unknowns(final, verdict)
        return self._finalize(approved_ref, ref, final, history, selected, cfg, run_ids_before)

    # ------------------------------------------------------------------ Execution Agent: only for UNKNOWN verdicts, validated deterministically
    def _resolve_unknowns(self, final: dict, verdict: dict) -> None:
        unknown = [tc for tc, r in final.items() if r.execution_health == H.UNKNOWN_EXECUTION_ERROR and tc not in self._asked]
        if not unknown or self.gateway is None:
            return
        self._asked.update(unknown)
        items = [{"test_case_id": tc, "summary": final[tc].error_summary, "stack_trace": final[tc].stack_trace[:2500]} for tc in unknown]
        try:
            proposals = self.gateway.classify_unknowns(items).proposals
        except Exception:
            return
        for p in proposals:
            if p.test_case_id not in final or p.test_case_id not in unknown:
                continue
            trace = final[p.test_case_id].stack_trace + final[p.test_case_id].error_summary
            grounded = bool(p.evidence) and all(e and e in trace for e in p.evidence)     # evidence must literally occur in the logs
            allowed = p.proposed_health in (H.ENVIRONMENT_ERROR, H.TEST_DATA_ERROR, H.AUTOMATION_SCRIPT_ERROR, H.UNKNOWN_EXECUTION_ERROR)
            if grounded and allowed and p.proposed_health != H.UNKNOWN_EXECUTION_ERROR:
                final[p.test_case_id] = final[p.test_case_id].model_copy(update={"execution_health": p.proposed_health,
                                                                                 "error_summary": f"[agent-classified, evidence-checked] {p.reason}"[:300]})
                verdict[p.test_case_id] = Classification(O.BLOCKED, p.proposed_health, p.reason,
                                                         eligible_for_repair=p.proposed_health == H.AUTOMATION_SCRIPT_ERROR, confidence="LOW")

    # ------------------------------------------------------------------ repair plumbing
    @staticmethod
    def _group_by_cause(todo: list[str], final: dict, pkg: m.AutomationPackage) -> list[list[str]]:
        """Tests in the SAME file failing with the SAME error line get ONE repair (e.g. a shared login step). Separate repairs
        of the same file would each rebuild the file from a different starting point and undo each other."""
        path_of = {r.script_id: r.file_path for r in pkg.records}
        groups: dict[tuple[str, str], list[str]] = {}
        for tc in todo:
            key = (path_of.get(final[tc].automation_script_id, tc), error_signature(final[tc]))
            groups.setdefault(key, []).append(tc)
        return list(groups.values())

    def _build_request(self, tc: str, res: m.TestExecutionResult, raw: RawResult | None, pkg: m.AutomationPackage, ref: m.ArtifactRef,
                       design: m.TestDesignPackage, attempt: int, history: list[m.RepairHistoryEntry], cfg: m.ProjectConfig) -> m.RepairRequest:
        case = next((t for t in design.test_cases if t.id == tc), None)
        files = self.automation.files_of(pkg)
        rec = next(r for r in pkg.records if r.script_id == res.automation_script_id)
        secrets = self.settings.secret_values()
        snapshot = ""
        for ev in res.evidence_paths:                      # ARIA snapshot written by the generated conftest at the moment of failure
            if ev.endswith(".aria.txt") and Path(ev).is_file() and not snapshot:
                snapshot = redact(Path(ev).read_text(encoding="utf-8", errors="replace"), secrets)[:5000]
        http_log = ""
        for ev in res.evidence_paths:                      # real API requests/responses written by the generated conftest (API analogue of the snapshot)
            if ev.endswith(".http.txt") and Path(ev).is_file():
                http_log = redact(Path(ev).read_text(encoding="utf-8", errors="replace"), secrets)[:6000]
                break
        case_words = set((case.title.lower() if case else "").split())
        api_ctx = api_context_text(self.store, cfg, design.baseline_id, design.baseline_version, keywords=case_words, cap=6000)
        return m.RepairRequest(
            repair_request_id=self.store.next_id("REP"), failure_category=res.execution_health, summary=res.error_summary[:300],
            test_case_id=tc, automation_id=pkg.artifact_id, automation_version=pkg.version, run_id=res.run_id, script_path=rec.file_path,
            code_excerpt=redact(function_source(files[rec.file_path], res.test_function), secrets)[:4000],
            test_function=res.test_function, file_content=redact(files[rec.file_path], secrets)[:30000],
            stack_trace=redact(res.stack_trace, secrets)[:4000], log_excerpt=redact(raw.system_out[-1500:], secrets) if raw else "",
            evidence_paths=res.evidence_paths, page_snapshot=snapshot, http_log=http_log, api_context=api_ctx, retry_history=[f"attempt {res.attempt}: {res.status.value}/{res.execution_health.value}"],
            prior_repairs=[f"{h.repair_request_id} ({h.status.value}): {h.summary[:120]}" for h in history if h.test_case_id == tc],
            suspected_root_cause=res.error_summary[:200], root_cause_confidence="MEDIUM", attempt_number=attempt,
            allowed_scope=ALLOWED_SCOPE, forbidden_changes=FORBIDDEN,
            approved_steps=[f"{s.number}. {s.action} -> {s.expected_result}" for s in (case.steps if case else [])],
            approved_expected_result=case.expected_result if case else "")

    def _handle_repair(self, req: m.RepairRequest, draft: m.AutomationRepairDraft, pkg: m.AutomationPackage, ref: m.ArtifactRef,
                       design: m.TestDesignPackage, cfg: m.ProjectConfig):
        base = dict(repair_request_id=req.repair_request_id, root_cause=draft.root_cause, evidence=draft.evidence,
                    change_summary=draft.change_summary, remaining_risk=draft.remaining_risk, repair_attempt_number=req.attempt_number)
        if draft.status != RepairStatus.REPAIRED:
            return m.AutomationRepairResult(status=draft.status, **base), None, None, False
        new_ref, validation, diff_path = self.automation.apply_repair(pkg, draft.changed_files, req, design, cfg)
        if new_ref is None or validation.has_blocker:
            base["root_cause"] = (draft.root_cause + " | repair rejected by guard: " + "; ".join(f.message for f in validation.blockers))[:600]
            return m.AutomationRepairResult(status=RepairStatus.UNRESOLVED, validation_results=validation, **base), None, None, True
        new_pkg = self.store.load(new_ref)
        return (m.AutomationRepairResult(status=RepairStatus.REPAIRED, files_changed=[f.path for f in draft.changed_files], diff_reference=diff_path,
                                         validation_results=validation, new_package_version=new_ref.version, **base), new_ref, new_pkg, False)

    # ------------------------------------------------------------------ outcome
    def _finalize(self, approved_ref, final_ref, final: dict, history, selected, cfg, run_ids_before):
        results = [final[tc] for tc in selected if tc in final]
        issues, env = [], []
        for r in results:
            if r.status == O.FAILED:
                issues.append(m.UnresolvedIssue(test_case_id=r.test_case_id, category="POTENTIAL_APPLICATION_DEFECT", summary=r.error_summary,
                                                evidence_paths=r.evidence_paths))
            elif r.status in (O.BLOCKED, O.UNSTABLE):
                issues.append(m.UnresolvedIssue(test_case_id=r.test_case_id, category=r.execution_health.value, summary=r.error_summary,
                                                evidence_paths=r.evidence_paths))
                if r.execution_health in (H.ENVIRONMENT_ERROR, H.TEST_DATA_ERROR):
                    env.append(f"{r.test_case_id}: {r.error_summary}")
        run_ids = [a.display_id for a in self.store.list_artifacts(ArtifactType.EXECUTION_RUN) if a.display_id not in run_ids_before]
        outcome = m.ExecutionOutcome(
            automation_id=approved_ref.artifact_id, approved_automation_version=approved_ref.version, final_automation_version=final_ref.version,
            run_ids=run_ids, final_results=results, totals=tr.totals_from(results, selected), repair_history=history, unresolved_issues=issues,
            environment_issues=env, selected_test_ids=selected,
            notes=[f"Self-healing limits: {self.settings.max_repair_cycles} repair cycle(s) per issue, {self.settings.flaky_verification_reruns} verification rerun(s)."])
        oref = self.store.save_artifact(ArtifactType.EXECUTION_OUTCOME, outcome, created_by="execution_agent")
        self.store.audit("EXECUTION_OUTCOME_CREATED", details=oref.model_dump())
        return oref, self.store.load(oref)
