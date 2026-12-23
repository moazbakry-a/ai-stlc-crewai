"""Defects found by reading the code closely in December 2026, each reproduced before it was fixed."""
from __future__ import annotations

import io
import zipfile

import pytest
from conftest import approve, execute_all

from stlc.domain import models as m
from stlc.domain.enums import ArtifactType, Decision, Gate, WorkflowStatus as S
from stlc.services.compare import compare_content
from stlc.services.ingestion.parsers import UnsupportedInput, parse_file


# ---------------------------------------------------------------------------------------------- acceptance criteria keep their meaning
def edit(ctx, lines, start=("login works", "logout works", "reset password works")):
    rid = ctx.requirements.add_manual("Session", "", "HIGH", "", list(start))
    ids = {a.text: a.id for a in ctx.requirements.get_draft().requirements[-1].acceptance_criteria}
    ctx.requirements.update_from_text(rid, "Session", "", "HIGH", "", lines)
    return ids, {a.text: a.id for a in ctx.requirements.get_draft().requirements[-1].acceptance_criteria}


def test_an_ac_id_follows_its_text_when_lines_are_removed_inserted_or_moved(make):
    ctx, _, _ = make()
    old, new = edit(ctx, ["logout works", "reset password works"])
    assert new == {"logout works": old["logout works"], "reset password works": old["reset password works"]}       # was: every ID moved up by one
    old, new = edit(ctx, ["login works", "an account is locked after 5 attempts", "logout works", "reset password works"])
    assert {k: new[k] for k in old} == old and new["an account is locked after 5 attempts"] not in old.values()
    old, new = edit(ctx, ["reset password works", "login works", "logout works"])
    assert new == old


def test_a_reworded_ac_keeps_its_id_and_its_testable_flag(make):
    ctx, _, _ = make()
    old, new = edit(ctx, ["logout works within 2 seconds", "reset password works"])
    assert new["logout works within 2 seconds"] == old["logout works"]
    d = ctx.requirements.get_draft()
    d.requirements[-1].acceptance_criteria[0].testable = False
    ctx.requirements.save_draft(d)
    ctx.requirements.update_from_text(d.requirements[-1].id, "Session", "", "HIGH", "", ["reset password works", "logout works within 3 seconds"])
    assert [a.testable for a in ctx.requirements.get_draft().requirements[-1].acceptance_criteria] == [True, False]


def test_a_file_can_be_imported_again_after_its_requirements_were_removed(make):
    ctx, _, _ = make()
    parsed = parse_file("r.md", b"## Login\nAcceptance Criteria:\n- works\n\n## Logout\nAcceptance Criteria:\n- works\n")
    ids = ctx.requirements.add_parsed(parsed)
    ctx.requirements.remove(ids[0])
    assert ctx.requirements.add_parsed(parsed) == []                 # part of it is still there: no duplicates
    ctx.requirements.remove(ids[1])
    assert len(ctx.requirements.add_parsed(parsed)) == 2             # was refused for ever as "already imported"


# ---------------------------------------------------------------------------------------------- files that are not what they claim
@pytest.mark.parametrize("name", ["a.docx", "a.pdf", "a.xlsx"])
def test_a_damaged_file_gives_a_readable_error(name):
    with pytest.raises(UnsupportedInput, match="damaged or not a real"):
        parse_file(name, b"not really a file \x00\x01")


def test_an_archive_that_unpacks_to_gigabytes_is_not_opened():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"0" * 101_000_000)
    with pytest.raises(UnsupportedInput, match="unpacks to more than"):
        parse_file("bomb.docx", buf.getvalue())


def test_empty_yaml_fields_stay_empty():
    item = parse_file("a.yaml", b"requirements:\n  - title: x\n    description:\n    notes:\n    acceptance_criteria:\n").items[0]
    assert (item.description, item.notes, item.acceptance_criteria) == ("", "", [])           # was: the word "None"


def pdf(*pages: list[str]) -> bytes:
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for lines in pages:
        for i, line in enumerate(lines):
            c.drawString(50, 800 - 16 * i, line)
        c.showPage()
    c.save()
    return buf.getvalue()


def test_a_requirement_that_continues_on_the_next_pdf_page_is_complete():
    data = pdf(["ACME spec v2", "REQ-1: Login", "As a user I log in", "Acceptance Criteria:", "- valid login opens home", "Page 1 of 2"],
               ["ACME spec v2", "- wrong password shows an error", "REQ-2: Logout", "Acceptance Criteria:", "- session ends", "Page 2 of 2"])
    items = parse_file("p.pdf", data).items
    assert [(i.title, i.acceptance_criteria, i.location) for i in items] == [
        ("Login", ["valid login opens home", "wrong password shows an error"], "pdf page 1"), ("Logout", ["session ends"], "pdf page 2")]


def test_numbered_titles_in_plain_text_are_requirements():
    text = b"US-1: Login\nAcceptance Criteria:\n- works\n\nUS-2: Logout\nPriority: Low\nAcceptance Criteria:\n- ends the session\n"
    assert [(i.title, i.priority.value, i.acceptance_criteria) for i in parse_file("a.txt", text).items] == [
        ("Login", "MEDIUM", ["works"]), ("Logout", "LOW", ["ends the session"])]


# ---------------------------------------------------------------------------------------------- IDs, storage, reports
def test_ids_sort_by_number_not_as_text(make):
    ctx, _, _ = make()
    with ctx.store.tx() as c:
        c.execute("INSERT INTO counters(prefix, value) VALUES ('RUN', 998)")
    for _ in range(3):
        ctx.store.save_artifact(ArtifactType.EXECUTION_RUN, m.ExecutionRunReport())
    assert [a.display_id for a in ctx.store.list_artifacts(ArtifactType.EXECUTION_RUN)] == ["RUN-999", "RUN-1000", "RUN-1001"]


def test_the_json_export_holds_the_whole_audit_log(make):
    ctx, _, _ = make()
    with ctx.store.tx() as c:
        c.executemany("INSERT INTO audit(ts, event_type, actor, gate, details_json) VALUES ('t', ?, 'a', '', '{}')", [(f"E{i}",) for i in range(10_050)])
    assert {f"E{i}" for i in range(10_050)} <= {e["event"] for e in ctx.store.export_json()["audit"]}        # was cut at 10,000 without a word


def test_two_test_cases_with_the_same_ai_id_become_two_cases(make):
    from stlc.services.design import normalize_design
    ctx, orch, gw = make()
    execute_all(ctx, orch)
    st = orch.state()
    base, plan = ctx.store.load(st.baseline), ctx.store.load(st.plan)
    raw = gw.design_tests(base, plan, None)
    raw.test_cases[1].id = raw.test_cases[0].id
    raw.scenarios[1].id = raw.scenarios[0].id
    out = normalize_design(raw, None, ctx.store, base, st.plan)
    assert len({t.id for t in out.test_cases}) == 4 and len({s.id for s in out.scenarios}) == 2


def test_an_approval_stands_even_when_the_report_files_cannot_be_written(make, monkeypatch):
    ctx, orch, _ = make()
    execute_all(ctx, orch)
    approve(orch, Gate.PHASE_3)
    orch.advance()

    def full_disk(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr("stlc.flows.orchestrator.export_all", full_disk)
    assert approve(orch, Gate.PHASE_4).status == S.COMPLETED                      # was: the reviewer saw an error for a recorded approval
    assert "REPORT_EXPORT_FAILED" in {e["event"] for e in ctx.store.audit_events()}
    monkeypatch.undo()
    assert orch.export_reports(reuse=True)["pdf"].is_file()                       # the next visit writes them


def test_an_export_is_reused_until_something_in_it_changes(make):
    ctx, orch, _ = make()
    execute_all(ctx, orch)
    approve(orch, Gate.PHASE_3)
    st = orch.advance()
    early = orch.export_reports()
    assert "PENDING" in early["json"].read_text()
    approve(orch, Gate.PHASE_4)
    files = orch.export_reports(reuse=True)
    assert "APPROVED by rev" in files["json"].read_text() and "APPROVED by rev" in files["html"].read_text()
    stamp = files["pdf"].stat().st_mtime_ns
    assert orch.export_reports(reuse=True)["pdf"].stat().st_mtime_ns == stamp
    files["pdf"].unlink()
    assert orch.export_reports(reuse=True)["pdf"].is_file()
    assert ctx.store.get_approval(Gate.PHASE_4, st.report.artifact_id, st.report.version).decision == Decision.APPROVED


def test_doctor_looks_for_browsers_where_playwright_puts_them(tmp_path, monkeypatch):
    from stlc.cli.main import browsers_dir
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "pw"))
    assert browsers_dir() == tmp_path / "pw"
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH")
    monkeypatch.setattr("sys.platform", "darwin")
    assert browsers_dir().parts[-3:] == ("Library", "Caches", "ms-playwright")


# ---------------------------------------------------------------------------------------------- comparing versions
def test_comparison_matches_items_by_id():
    old = {"version": 1, "objective": "a", "test_cases": [{"id": "TC-1", "title": "Login"}, {"id": "TC-2", "title": "Logout", "steps": [{"number": 1, "action": "x"}]}], "risks": ["r1"]}
    new = {"version": 2, "objective": "b", "test_cases": [{"id": "TC-3", "title": "Reset"}, {"id": "TC-2", "title": "Logout", "steps": [{"number": 1, "action": "y"}]}], "risks": ["r1", "r2"]}
    rows = {(r["Where"], r["Change"], r["Before"], r["After"]) for r in compare_content(old, new)}
    assert rows == {("objective", "Changed", "a", "b"), ("test cases › TC-1", "Removed", "Login", ""), ("test cases › TC-3", "Added", "", "Reset"),
                    ("test cases › TC-2 › steps › 1 › action", "Changed", "x", "y"), ("risks", "Added", "", "r2")}
    assert compare_content(old, {**old, "version": 9}) == []
