"""From a requirements file to the draft: nothing is lost silently, AI cannot add anything of its own, and the person sees the result first."""
from __future__ import annotations

from pathlib import Path

import pytest

from stlc.cli import main as cli
from stlc.domain import models as m
from stlc.domain.enums import Priority
from stlc.flows.orchestrator import WorkflowError
from stlc.services.ingestion.ai_reader import Source, to_result, unsupported
from stlc.services.ingestion.layout import own_statements
from stlc.services.ingestion.parsers import MAX_ITEMS, parse_file

MAIL = """Hi all, as discussed on Monday people must be able to change their password on the profile page. They have to type the old one first,
and a new password shorter than 12 characters is not accepted. After the change we send an e-mail. The old sessions must end within 5 minutes.
Bob will book the room for the demo and bring the cake.
"""


def extraction(*acs: str, **kw) -> m.RequirementsExtraction:
    return m.RequirementsExtraction(requirements=[m.ExtractedRequirement(title="Change password", acceptance_criteria=list(acs), **kw)])


# ---------------------------------------------------------------------------------------------- nothing is lost
def test_text_that_is_no_requirement_is_listed_not_dropped():
    r = parse_file("a.md", b"# Shop\n\n## 1. Purpose\nWe sell shoes.\n\n## 2. Requirements\n### Pay\nAcceptance Criteria:\n- Visa works\n\n## 3. Open questions\n- Who pays the fee?\n")
    assert [i.title for i in r.items] == ["Pay"]
    left_out = " ".join(r.skipped)
    assert "We sell shoes." in left_out and "Who pays the fee?" in left_out


def test_encodings():
    text = "## Zahlung\nAcceptance Criteria:\n- Gültige Karte wird akzeptiert\n"
    for enc in ("utf-8", "utf-8-sig", "utf-16", "cp1252"):
        assert parse_file("a.md", text.encode(enc)).items[0].acceptance_criteria == ["Gültige Karte wird akzeptiert"], enc


def test_a_huge_file_says_what_it_left_out():
    r = parse_file("a.md", b"## Login\nAcceptance Criteria:\n- works\n\n" * (MAX_ITEMS + 3))
    assert len(r.items) == MAX_ITEMS and any(str(MAX_ITEMS) in w for w in r.warnings)


def test_story_becomes_a_readable_title():
    r = parse_file("a.txt", b"As a member, I want a reminder so that I don't miss a meeting.\nAcceptance criteria:\n- sent 10 minutes before\n")
    assert (r.items[0].title, r.skipped) == ("A reminder", [])
    r = parse_file("a.md", b"## Calendar\nShared by the team.\n\n**Must have**\n- Private events show as busy\n")
    assert (r.items[0].description, r.items[0].priority, r.items[0].acceptance_criteria) == ("Shared by the team.", Priority.HIGH, ["Private events show as busy"])


def test_own_sentences_can_serve_as_criteria():
    assert own_statements("The system shall refuse an expired card.", "") == ["The system shall refuse an expired card."]
    assert own_statements("Login", "The user must log in. It is nice. If the password is wrong, an error is shown.") == [
        "The user must log in.", "If the password is wrong, an error is shown."]
    assert own_statements("Login", "As a user, I want to log in so that I can work.") == []


# ---------------------------------------------------------------------------------------------- the AI is checked against the file
@pytest.mark.parametrize("criterion", [
    "people must be able to change their password on the profile page",
    "They have to type the old one first",
    "a new password shorter than 12 characters is not accepted",
    "Given a new password shorter than 12 characters, then it is not accepted",
    "The old sessions must end within 5 minutes.",
])
def test_what_the_file_says_is_kept(criterion):
    assert Source(MAIL).supports(criterion)


@pytest.mark.parametrize("criterion", [
    "The password must contain a special character",                       # invented
    "a new password shorter than 8 characters is not accepted",            # other number
    "a new password shorter than 5 characters is not accepted",            # a number from another sentence
    "a new password shorter than 12 characters is accepted",               # the 'not' is gone
    "The old sessions must not end within 5 minutes.",                     # a 'not' was added
    "The old sessions must end within 12 minutes.",
    "",
])
def test_what_the_file_does_not_say_is_refused(criterion):
    assert not Source(MAIL).supports(criterion)


@pytest.mark.parametrize("text,criterion,ok", [
    ("The app must not show the password.", "show the password", False),
    ("Only admins can delete a project.", "admins can delete a project", False),
    ("Guests can log in under no circumstances.", "Guests can log in", False),
    ("Cash is not accepted. Cards can be used in the shop.", "Cards can be used in the shop", True),      # the 'not' belongs to the sentence before
    ("Cards are accepted, not cash.", "Cards are accepted", True),
    ("The user can't delete it.", "The user cannot delete it", True),
    ("Das Passwort wird nicht angezeigt.", "Das Passwort wird angezeigt", False),
    ("لا يمكن للمستخدم حذف المشروع", "يمكن للمستخدم حذف المشروع", False),
    ("يجب أن يتمكن المستخدم من تسجيل الدخول", "يتمكن المستخدم من تسجيل الدخول", True),
])
def test_a_dropped_not_changes_the_requirement(text, criterion, ok):
    assert Source(text).supports(criterion) is ok


def test_ai_result_without_the_invented_parts():
    parsed = parse_file("mail.txt", MAIL.encode())
    found = extraction("They have to type the old one first", "The account is locked after 3 attempts", description="Customers love secure rockets and pink balloons",
                       notes="After the change we send an e-mail.", priority=Priority.HIGH)
    out = to_result(found, parsed)
    item = out.items[0]
    assert (item.acceptance_criteria, item.description, item.notes, item.priority) == (
        ["They have to type the old one first"], "", "After the change we send an e-mail.", Priority.HIGH)
    assert any("locked after 3 attempts" in w for w in out.warnings)
    assert any("bring the cake" in t for t in out.skipped)                 # what the AI did not use is shown
    assert out.source == parsed.source


def test_gateway_sends_an_invention_back_once_then_leaves_it_to_the_app(settings, monkeypatch, make):
    from stlc.agents.gateway import CrewAIGateway
    ctx, _, _ = make()
    gw, seen = CrewAIGateway(settings, ctx.store), []
    bad = extraction("The account is locked after 3 attempts")

    def run(name, payload, check, extra_tools=None, calls=None):
        for _ in range(2):                                                 # what the guardrail does: one draft, one retry
            calls["n"] += 1
            seen.append(check(bad))
        return bad
    monkeypatch.setattr(gw, "_run", run)
    assert gw.extract_requirements(MAIL) is bad
    assert "locked after 3 attempts" in seen[0][0] and seen[1] == []
    assert unsupported(bad, Source(MAIL))


def test_reading_with_ai_needs_a_model_and_stores_nothing(make):
    ctx, orch, gw = make()
    parsed = parse_file("mail.txt", MAIL.encode())
    orch.ai_ready = lambda: False
    with pytest.raises(WorkflowError):
        orch.read_with_ai(parsed)
    orch.ai_ready = lambda: True
    assert "AI found no requirement in this file." in orch.read_with_ai(parsed).warnings
    gw.extraction = extraction("They have to type the old one first")
    assert orch.read_with_ai(parsed).items[0].title == "Change password"
    assert ctx.requirements.get_draft().requirements == []
    assert any(e["event"] == "REQUIREMENTS_READ_WITH_AI" for e in ctx.store.audit_events(-1))


# ---------------------------------------------------------------------------------------------- command line and dashboard
def test_cli_preview_stores_nothing(settings, monkeypatch, tmp_path, capsys):
    f = tmp_path / "r.md"
    f.write_text("# Doc\n## Purpose\nWe sell shoes here.\n## Requirements\n### Pay\nAcceptance Criteria\nVisa works\nAmex works\n")
    monkeypatch.setenv("STLC_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("STLC_DB_PATH", str(settings.db_path))
    monkeypatch.setenv("LLM_PROVIDER", "")
    assert cli.main(["import-requirements", str(f), "--preview"]) == 0
    out = capsys.readouterr().out
    assert "Pay  [MEDIUM]" in out and "- Amex works" in out and "We sell shoes here." in out and "Nothing was stored" in out
    assert cli.main(["import-requirements", str(f)]) == 0
    assert "Added 1 requirement(s) to the draft: REQ-001" in capsys.readouterr().out        # REQ-001 is still free: the preview used no ID


@pytest.fixture
def dashboard(settings, monkeypatch):
    pytest.importorskip("streamlit")
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    monkeypatch.setenv("STLC_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("STLC_DB_PATH", str(settings.db_path))
    monkeypatch.setenv("LLM_PROVIDER", "")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(settings.data_dir.parent)
    st.cache_resource.clear()
    at = AppTest.from_file(str(Path(__file__).parent.parent / "app.py"), default_timeout=60).run()
    at.sidebar.radio[0].set_value("Requirements").run()
    at.session_state["import_how"] = "Paste text"
    at.run()
    assert not at.exception, at.exception
    yield at
    st.cache_resource.clear()


def paste(at, text: str):
    next(t for t in at.text_area if (t.key or "").startswith("paste_")).set_value(text).run()
    assert not at.exception, at.exception


def click(at, label: str):
    next(b for b in at.button if b.label.startswith(label)).click().run()
    assert not at.exception, at.exception


def test_dashboard_shows_the_result_before_it_adds_the_ticked_ones(dashboard, make):
    at, (ctx, _, _) = dashboard, make()
    paste(at, "## Login\nAcceptance Criteria\nValid login works\nWrong password fails\n\n## Contents page\nAcceptance Criteria\nnothing\n")
    assert any("Found 2 requirement(s) with 3 acceptance criteria" in x.value for x in at.markdown)
    assert ctx.requirements.get_draft().requirements == []                 # only shown so far
    next(c for c in at.checkbox if "Contents page" in c.label).uncheck().run()
    click(at, "Add 1 requirement(s)")
    draft = ctx.requirements.get_draft()
    assert [(r.title, [a.text for a in r.acceptance_criteria]) for r in draft.requirements] == [("Login", ["Valid login works", "Wrong password fails"])]
    assert draft.sources[0].filename.startswith("pasted text ")
    assert next(t for t in at.text_area if (t.key or "").startswith("paste_")).value == ""          # ready for the next one


def test_dashboard_offers_the_own_sentences_as_criteria(dashboard, make):
    at, (ctx, _, _) = dashboard, make()
    paste(at, "FR-1 The system shall refuse an expired card.\nFR-2 The system shall send a receipt.\n")
    assert any("2 requirement(s) have no acceptance criteria" in w.value for w in at.warning)
    assert not any(b.label == "Read it with AI" for b in at.button)        # no model is configured
    next(c for c in at.checkbox if c.label.startswith("Use the requirement's own sentences")).check().run()
    click(at, "Add 2 requirement(s)")
    assert [r.acceptance_criteria[0].text for r in ctx.requirements.get_draft().requirements] == [
        "The system shall refuse an expired card.", "The system shall send a receipt."]


def test_dashboard_reads_free_text_with_ai_and_can_undo_it(dashboard, make, monkeypatch):
    from stlc.agents.gateway import CrewAIGateway
    from stlc.flows.orchestrator import Orchestrator
    monkeypatch.setattr(Orchestrator, "ai_ready", lambda self: True)
    monkeypatch.setattr(CrewAIGateway, "extract_requirements", lambda self, text: extraction("They have to type the old one first", "The account is locked after 3 attempts"))
    at, (ctx, _, _) = dashboard, make()
    paste(at, MAIL)
    click(at, "Read it with AI")
    assert any("Found 1 requirement(s) with 1 acceptance criteria" in x.value for x in at.markdown)
    assert any("locked after 3 attempts" in w.value for w in at.warning)   # invented: named, not added
    click(at, "Undo the AI reading")
    assert any(b.label == "Read it with AI" for b in at.button)
    click(at, "Read it with AI")
    click(at, "Add 1 requirement(s)")
    draft = ctx.requirements.get_draft().requirements
    assert [(r.title, [a.text for a in r.acceptance_criteria], r.source.location) for r in draft] == [
        ("Change password", ["They have to type the old one first"], "read by AI")]
