"""HTML / PDF / JSON / CSV / XLSX exports and JUnit collection. Spreadsheet cells are neutralised against formula injection."""
from __future__ import annotations

import csv
import json
import shutil
from enum import Enum
from pathlib import Path
from xml.sax.saxutils import escape

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ...config.settings import Settings
from ...database.store import Store
from ...domain import models as m
from ...domain.enums import Gate
from .. import traceability as tr
from .defects import defects_markdown

TEMPLATE_DIR = Path(__file__).parent
MANIFEST = "export.json"
EXPORT_FORMAT = 2              # raise it when the files' content or layout changes, so older exports are rebuilt


def _safe(v):
    """Prevent CSV/Excel formula injection from AI- or user-supplied text."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def _plain(v):
    """str() of a (str, Enum) member is "Recommendation.GO", not "GO": unwrap it before it is turned into text."""
    return v.value if isinstance(v, Enum) else v


def _label(v) -> str:
    """Readable form of an enum for the HTML/PDF reports (CONDITIONAL_GO -> "CONDITIONAL GO"); data exports keep the raw value."""
    return str(_plain(v)).replace("_", " ")


def render_html(report: m.TestClosureReport) -> str:
    # finalize runs on every {{ expression }}, so no enum can reach the page (text or CSS class) as "ClassName.MEMBER"
    env = Environment(loader=FileSystemLoader(str(TEMPLATE_DIR)), autoescape=select_autoescape(["html", "j2"]), finalize=_plain)
    env.filters["label"] = _label
    return env.get_template("closure_report.html.j2").render(r=report)


def render_pdf(report: m.TestClosureReport, path: Path) -> None:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    st = getSampleStyleSheet()
    P = lambda t, s="BodyText": Paragraph(escape(str(t)), st[s])     # noqa: E731  (escape: ReportLab parses a mini-markup)
    doc = SimpleDocTemplate(str(path), pagesize=A4, title=f"Closure report {report.report_id}")
    story = [P("Test Summary & Closure Report", "Title"),
             P(f"{report.report_id} v{report.version} - generated {report.generated_at} - approval: {report.final_approval_status}"), Spacer(1, 8)]

    def table(rows, widths=None):
        t = Table([[Paragraph(escape(str(c)), st["BodyText"]) for c in r] for r in rows], colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.whitesmoke), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        return t
    story += [table([["Baseline", f"{report.baseline_id} v{report.baseline_version}", "Plan", f"{report.plan_id} v{report.plan_version}"],
                     ["Design", f"{report.design_id} v{report.design_version}", "Automation", f"{report.automation_id} v{report.automation_version}"],
                     ["Outcome", f"{report.outcome_id} v{report.outcome_version}", "Runs", ", ".join(report.run_ids)]]), Spacer(1, 8)]
    if report.narrative:
        story += [P(f"QA Lead recommendation: {_label(report.narrative.recommendation)}", "Heading2"), P(report.narrative.executive_summary),
                  P(report.narrative.recommendation_rationale)]
    story += [P("Objective", "Heading2"), P(report.objective), P("Metrics", "Heading2"),
              table([["Metric", "Value", "Num / Den", "Definition"]] + [[x.name, x.value, f"{x.numerator} / {x.denominator}", x.formula]
                                                                  for x in report.coverage_metrics + report.execution_metrics], [110, 50, 60, 260])]
    t = report.execution_totals
    story += [Spacer(1, 6), table([["Passed", "Failed", "Blocked", "Skipped", "Unstable", "Not run"], [t.passed, t.failed, t.blocked, t.skipped, t.unstable, t.not_run]]),
              P("Exit criteria", "Heading2"), table([["Criterion", "Status", "Evidence"]] + [[c.criterion, _label(c.status), c.evidence] for c in report.exit_criteria_assessment], [280, 60, 140])]
    story += [P("Potential application defects", "Heading2")]
    story += [table([["Test case", "Summary"]] + [[f.test_case_id, f.summary] for f in report.findings])] if report.findings else [P("None recorded.")]
    story += [P("Automation repair history", "Heading2")]
    story += [table([["Repair", "Test", "Attempt", "Status", "Summary"]] + [[h.repair_request_id, h.test_case_id, h.attempt_number, _label(h.status), h.summary[:140]]
                                                                         for h in report.repair_history])] if report.repair_history else [P("No repairs were needed or attempted.")]
    story += [P("Flaky tests: " + (", ".join(report.flaky_tests) or "none")), P("Requirements not covered: " + ("; ".join(report.requirements_not_covered) or "none"))]
    if report.narrative:
        story += [P("Unresolved risks and limitations", "Heading2")] + [P("- " + x) for x in report.narrative.unresolved_risks + report.narrative.known_limitations]
    doc.build(story)


def write_csv(path: Path, header: list[str], rows: list[list]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows([[_safe(c) for c in r] for r in rows])


def _case_rows(design: m.TestDesignPackage):
    return [[t.id, t.version, t.title, t.scenario_id, t.test_type.value, ",".join(c.value for c in t.categories), t.priority.value, ",".join(t.requirement_ids),
             ",".join(t.ac_ids), t.automation_candidate.value, t.regression_candidate, t.expected_result,
             " | ".join(f"{s.number}. {s.action} => {s.expected_result}" for s in t.steps)] for t in design.test_cases]


CASE_HEAD = ["Test case", "Version", "Title", "Scenario", "Type", "Categories", "Priority", "Requirements", "Acceptance criteria", "Automation", "Regression", "Expected result", "Steps"]


def report_with_decision(store: Store, report_ref: m.ArtifactRef) -> m.TestClosureReport:
    """The stored report is immutable and was written before anyone could approve it; the decision is added when it is shown or exported."""
    report: m.TestClosureReport = store.load(report_ref)
    appr = store.get_approval(Gate.PHASE_4, report_ref.artifact_id, report_ref.version)
    if appr:
        report = report.model_copy(update={"final_approval_status": f"{appr.decision.value} by {appr.reviewer} ({appr.approval_id}) at {appr.timestamp}"})
    return report


def existing_export(store: Store, settings: Settings, report_ref: m.ArtifactRef) -> dict[str, Path] | None:
    """Files of an earlier export of exactly this report, decision and app format; None when one is missing or outdated."""
    out_dir = settings.artifacts_dir / "reports" / f"{report_ref.artifact_id}_v{report_ref.version}"
    try:
        known = json.loads((out_dir / MANIFEST).read_text(encoding="utf-8"))
        files = {k: out_dir / v for k, v in known["files"].items()}
    except (OSError, ValueError, KeyError, AttributeError):
        return None
    current = known.get("format") == EXPORT_FORMAT and known.get("report") == report_ref.content_hash \
        and known.get("status") == report_with_decision(store, report_ref).final_approval_status
    return files if current and all(p.is_file() for p in files.values()) else None


def export_all(store: Store, settings: Settings, report_ref: m.ArtifactRef) -> dict[str, Path]:
    report = report_with_decision(store, report_ref)
    base: m.RequirementsBaseline = store.get_artifact(report.baseline_id, report.baseline_version).model()   # type: ignore[union-attr]
    design: m.TestDesignPackage = store.get_artifact(report.design_id, report.design_version).model()          # type: ignore[union-attr]
    outcome: m.ExecutionOutcome = store.get_artifact(report.outcome_id, report.outcome_version).model()        # type: ignore[union-attr]
    out_dir = settings.artifacts_dir / "reports" / f"{report.report_id}_v{report.version}"
    out_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, Path] = {}
    files["html"] = out_dir / "closure_report.html"
    files["html"].write_text(render_html(report), encoding="utf-8")
    files["pdf"] = out_dir / "closure_report.pdf"
    render_pdf(report, files["pdf"])
    files["json"] = out_dir / "closure_report.json"
    files["json"].write_text(json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False), encoding="utf-8")
    cov = tr.build_coverage_matrix(base, design)
    files["csv_test_cases"] = out_dir / "test_cases.csv"
    write_csv(files["csv_test_cases"], CASE_HEAD, _case_rows(design))
    files["csv_coverage"] = out_dir / "coverage.csv"
    write_csv(files["csv_coverage"], ["Requirement", "Acceptance criterion", "Test cases", "Uncovered reason"], [[e.requirement_id, e.ac_id, ",".join(e.test_case_ids), e.uncovered_reason] for e in cov])
    files["csv_results"] = out_dir / "execution_results.csv"
    res_rows = [[r.test_case_id, r.automation_script_id, r.test_function, r.status.value, r.execution_health.value, r.attempt, round(r.duration, 3), r.error_summary, r.run_id] for r in outcome.final_results]
    write_csv(files["csv_results"], ["Test case", "Script", "Function", "Outcome", "Execution health", "Attempts", "Duration (s)", "Error summary", "Run"], res_rows)
    env_label = next((r.target_environment_label for rid in outcome.run_ids if (rec := store.get_artifact(rid)) and (r := rec.model())), "")
    cfg = store.get_json("project_config") or {}
    files["defects"] = out_dir / "defects.md"
    files["defects"].write_text(defects_markdown(store, outcome, design, base, env_label, cfg.get("web_base_url") or cfg.get("api_base_url") or "",
                                                 settings.secret_values()), encoding="utf-8")
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.append(["Report", f"{report.report_id} v{report.version}"])
    for x in report.coverage_metrics + report.execution_metrics:
        ws.append([_safe(x.name), x.value, x.numerator, x.denominator, _safe(x.formula)])
    for name, head, rows in (("Test cases", CASE_HEAD, _case_rows(design)),
                             ("Coverage", ["Requirement", "Acceptance criterion", "Test cases", "Uncovered reason"], [[e.requirement_id, e.ac_id, ",".join(e.test_case_ids), e.uncovered_reason] for e in cov]),
                             ("Execution results", ["Test case", "Script", "Function", "Outcome", "Health", "Attempts", "Duration", "Error", "Run"], res_rows),
                             ("Repair history", ["Repair", "Test case", "Attempt", "Status", "Summary", "Outcome after"],
                              [[h.repair_request_id, h.test_case_id, h.attempt_number, h.status.value, h.summary, h.outcome_after] for h in report.repair_history])):
        sh = wb.create_sheet(name)
        sh.append(head)
        for row in rows:
            sh.append([_safe(c) for c in row])
    files["xlsx"] = out_dir / "closure_report.xlsx"
    wb.save(files["xlsx"])
    junit_dir = out_dir / "junit"
    junit_dir.mkdir(exist_ok=True)
    for rid in report.run_ids:
        src = settings.artifacts_dir / "execution" / rid / "junit.xml"
        if src.is_file():
            shutil.copy2(src, junit_dir / f"{rid}.xml")
            files[f"junit_{rid}"] = junit_dir / f"{rid}.xml"
    (out_dir / MANIFEST).write_text(json.dumps({"format": EXPORT_FORMAT, "report": report_ref.content_hash, "status": report.final_approval_status,
                                               "files": {k: p.relative_to(out_dir).as_posix() for k, p in files.items()}}, indent=1), encoding="utf-8")
    store.audit("REPORT_EXPORTED", details={"report": report_ref.artifact_id, "files": sorted(files)})
    return files
