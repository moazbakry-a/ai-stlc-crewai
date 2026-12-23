"""Closure report exports show enum VALUES: str() of a (str, Enum) member is "Recommendation.GO", which must never reach a reader."""
import csv
import json
import re
from enum import Enum

import pytest

from conftest import approve, execute_all
from stlc.domain import enums, models as m
from stlc.domain.enums import CriterionStatus as C, Gate, Recommendation, RepairStatus
from stlc.services.reporting.exporters import export_all, render_html, render_pdf

ENUM_NAMES = [n for n, c in vars(enums).items() if isinstance(c, type) and issubclass(c, Enum) and c is not Enum]
LEAK = re.compile(rf"\b(?:{'|'.join(ENUM_NAMES)})\.[A-Z]\w*")


def _report(recommendation=Recommendation.CONDITIONAL_GO):
    return m.TestClosureReport(
        report_id="RPT-001", version=1,
        exit_criteria_assessment=[m.ExitCriterionAssessment(criterion="All covered", status=C.MET), m.ExitCriterionAssessment(criterion="None failed", status=C.NOT_MET)],
        repair_history=[m.RepairHistoryEntry(repair_request_id="REP-001", test_case_id="TC-001", attempt_number=1, status=RepairStatus.NOT_ELIGIBLE, summary="Locator")],
        narrative=m.QANarrative(executive_summary="Summary.", recommendation=recommendation, recommendation_rationale="Because.",
                                plan_exit_criteria_judgement=[m.ExitCriterionAssessment(criterion="Plan criterion", status=C.UNKNOWN)]))


def _pdf_text(path):
    from pypdf import PdfReader
    return " ".join(" ".join(p.extract_text() for p in PdfReader(str(path)).pages).split())


@pytest.mark.parametrize("rec, shown", [(Recommendation.GO, "GO"), (Recommendation.CONDITIONAL_GO, "CONDITIONAL GO"),
                                        (Recommendation.NO_GO, "NO GO"), (Recommendation.INCONCLUSIVE, "INCONCLUSIVE")])
def test_recommendation_is_readable_in_html_and_pdf(rec, shown, tmp_path):
    html = render_html(_report(rec))
    assert f'<span class="pill">{shown}</span>' in html
    assert "Recommendation." not in html
    render_pdf(_report(rec), tmp_path / "r.pdf")
    text = _pdf_text(tmp_path / "r.pdf")
    assert f"QA Lead recommendation: {shown} Summary." in text and not LEAK.search(text)


def test_statuses_are_readable_and_keep_their_css_class():
    html = render_html(_report())
    assert not LEAK.search(html)
    assert '<td class="MET">MET</td>' in html                    # the class must match the .MET / .NOT_MET / .UNKNOWN colour rules
    assert '<td class="NOT_MET">NOT MET</td>' in html
    assert '<td class="UNKNOWN">UNKNOWN</td>' in html
    assert "<td>NOT ELIGIBLE</td>" in html


def test_no_export_contains_an_enum_class_name(make):
    from openpyxl import load_workbook
    ctx, orch, _ = make()
    execute_all(ctx, orch)
    approve(orch, Gate.PHASE_3)
    ref = orch.advance().report
    # the happy path needs no repair: store a version that has one, so the repair rows of every format are covered too
    report = ctx.store.load(ref).model_copy(update={"repair_history": _report().repair_history})
    ctx.store.load = lambda r, _load=ctx.store.load: report if r == ref else _load(r)
    files = export_all(ctx.store, ctx.settings, ref)

    book = load_workbook(files["xlsx"])
    text = {k: p.read_text(encoding="utf-8") for k, p in files.items() if p.suffix in (".html", ".json", ".csv")}
    text["pdf"] = _pdf_text(files["pdf"])
    text["xlsx"] = "\n".join(str(v) for sh in book for row in sh.iter_rows(values_only=True) for v in row)
    assert {"html", "pdf", "json", "xlsx", "csv_test_cases", "csv_coverage", "csv_results"} <= set(text)
    assert {k: LEAK.findall(v) for k, v in text.items() if LEAK.search(v)} == {}

    # data exports keep the raw values, so they stay filterable and match the database
    data = json.loads(text["json"])
    assert data["narrative"]["recommendation"] == "GO" and data["repair_history"][0]["status"] == "NOT_ELIGIBLE"
    assert [r[3] for r in book["Repair history"].iter_rows(min_row=2, values_only=True)] == ["NOT_ELIGIBLE"]
    with files["csv_results"].open(encoding="utf-8", newline="") as fh:
        assert {(r["Outcome"], r["Execution health"]) for r in csv.DictReader(fh)} == {("PASSED", "OK")}
