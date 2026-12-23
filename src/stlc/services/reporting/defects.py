"""Defect report drafts for reliable assertion failures, ready to paste into an issue tracker. Assembled from stored facts (approved test case,
recorded result, evidence); nothing is written by AI, and a person decides whether each one is a real defect."""
from __future__ import annotations

import re
from pathlib import Path

from ...database.store import Store
from ...domain import models as m
from ...domain.enums import Priority, TestOutcome as O
from ..redaction import redact

SEVERITY = {Priority.HIGH: "High", Priority.MEDIUM: "Medium", Priority.LOW: "Low"}


def _fence(text: str, limit: int) -> str:
    text = text.strip()
    cut = text[:limit] + ("\n... (shortened)" if len(text) > limit else "")
    ticks = "`" * max(3, *(len(t) + 1 for t in re.findall(r"`+", cut)), 3)        # evidence may contain ``` itself
    return f"{ticks}text\n{cut}\n{ticks}"


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def assertion_lines(trace: str) -> str:
    """The lines pytest marks with E: expected against actual, without the framework's own frames."""
    lines = [l[1:].strip() for l in trace.splitlines() if re.match(r"^E\s", l)]
    return "\n".join(lines) or trace


def read_evidence(res: m.TestExecutionResult, suffix: str, secrets: list[str]) -> str:
    for p in res.evidence_paths:
        if p.endswith(suffix) and Path(p).is_file():
            return redact(Path(p).read_text(encoding="utf-8", errors="replace"), secrets)
    return ""


def defect_draft(res: m.TestExecutionResult, case: m.TestCase | None, baseline: m.RequirementsBaseline | None, cfg_label: str, target: str,
                 secrets: list[str]) -> str:
    title = _one_line(case.title if case else res.test_case_id)
    acs = {a.id: (r, a) for r in (baseline.requirements if baseline else []) for a in r.acceptance_criteria}
    out = [f"## {title}", "",
           "| | |", "|---|---|",
           f"| Test case | {res.test_case_id}{f' v{case.version}' if case else ''} |",
           f"| Suggested severity | {SEVERITY[case.priority] if case else 'not known'} (from the test case priority; please confirm) |",
           f"| Environment | {_one_line(cfg_label)} {_one_line(target)} |",
           f"| Found | {res.finished_at or res.started_at} UTC, run {res.run_id} |", ""]
    if case:
        broken = [f"- **{i}** ({acs[i][0].id} {_one_line(acs[i][0].title)}): {_one_line(acs[i][1].text)}" for i in case.ac_ids if i in acs]
        out += ["### Requirement not met", *(broken or [f"- {', '.join(case.requirement_ids) or 'not linked'}"]), ""]
        if case.preconditions:
            out += ["### Preconditions", *[f"- {_one_line(p)}" for p in case.preconditions], ""]
        out += ["### Steps to reproduce", *[f"{i}. {_one_line(s.action)}" + (f" ({_one_line(s.expected_result)})" if s.expected_result else "")
                                            for i, s in enumerate(case.steps, 1)], "",
                "### Expected result", _one_line(case.expected_result) or "See the requirement above.", ""]
    out += ["### Actual result", _one_line(res.error_summary), "", _fence(redact(assertion_lines(res.stack_trace), secrets), 1500), ""]
    if http := read_evidence(res, ".http.txt", secrets):
        out += ["### API requests and responses", _fence(http, 3000), ""]
    if page := read_evidence(res, ".aria.txt", secrets):
        out += ["### What the page showed", _fence(page, 2000), ""]
    files = [Path(p).name if len(Path(p).parts) < 3 else "/".join(Path(p).parts[-3:]) for p in res.evidence_paths]
    if files:
        out += ["### Evidence files", *[f"- `{f}`" for f in files], ""]
    return "\n".join(out)


def defects_markdown(store: Store, outcome: m.ExecutionOutcome, design: m.TestDesignPackage | None, baseline: m.RequirementsBaseline | None,
                     cfg_label: str, target: str, secrets: list[str]) -> str:
    failed = [r for r in outcome.final_results if r.status == O.FAILED]
    cases = {t.id: t for t in design.test_cases} if design else {}
    head = [f"# Potential defects: {outcome.artifact_id} v{outcome.version}", "",
            f"{len(failed)} test(s) failed reliably. Each entry is a draft: check it before you file it, a wrong test or requirement is also possible.", ""]
    return "\n".join(head + ["\n---\n\n".join(defect_draft(r, cases.get(r.test_case_id), baseline, cfg_label, target, secrets) for r in failed)]) if failed \
        else "\n".join([head[0], "", "No test failed reliably, so there is nothing to report.", ""])
