"""Requirement files as people really write them. Every case holds the same kind of content in another layout; the expected result is what a
person would read in it: [(title, [acceptance criteria])]."""
from __future__ import annotations

import io
import json

import pytest

from stlc.domain.enums import Priority
from stlc.services.ingestion.parsers import parse_file

LOGIN = ("Login", ["Valid login opens the dashboard", "A wrong password shows an error"])
LOGOUT = ("Logout", ["The session ends"])
BOTH = [LOGIN, LOGOUT]


def got(name: str, data: str | bytes) -> list[tuple[str, list[str]]]:
    return [(i.title, i.acceptance_criteria) for i in parse_file(name, data.encode() if isinstance(data, str) else data).items]


TEXT = {
    "template": ("a.md", """## REQ: Login
Priority: High
Acceptance Criteria:
- Valid login opens the dashboard
- A wrong password shows an error

## REQ: Logout
Acceptance Criteria:
- The session ends
""", BOTH),
    "bold everywhere (Notion export)": ("a.md", """# Test requirements

### **REQ: Login**

**Priority:** High

**Acceptance Criteria:**

- Valid login opens the dashboard

A wrong password shows an error

### **REQ: Logout**

**Acceptance Criteria**

- The session ends
""", BOTH),
    "criteria under a sub-heading": ("a.md", """# Requirements
## Login
### Description
The user logs in.
### Acceptance Criteria
1. Valid login opens the dashboard
2. A wrong password shows an error
## Logout
### Acceptance criteria
1. The session ends
""", BOTH),
    "no bullets at all": ("a.md", """## Login
Acceptance Criteria:
Valid login opens the dashboard
A wrong password shows an error

## Logout
Acceptance Criteria:
The session ends
""", BOTH),
    "criteria on the same line": ("a.md", """## Login
Acceptance criteria: Valid login opens the dashboard; A wrong password shows an error
## Logout
Acceptance criteria: The session ends
""", BOTH),
    "numbered on the same line": ("a.md", """## Login
The user logs in. Acceptance criteria: 1) Valid login opens the dashboard 2) A wrong password shows an error
## Logout
AC: The session ends
""", BOTH),
    "bullets without a criteria label": ("a.md", """## Login
As a user I want to log in.
- Valid login opens the dashboard
- A wrong password shows an error
## Logout
- The session ends
""", BOTH),
    "checkboxes": ("a.md", """## Login
**AC**
- [ ] Valid login opens the dashboard
- [x] A wrong password shows an error
## Logout
**AC**
* [ ] The session ends
""", BOTH),
    "AC-numbered lines": ("a.md", """## Login
AC1: Valid login opens the dashboard
AC2 - A wrong password shows an error
## Logout
**AC-1.1** The session ends
""", BOTH),
    "other names for criteria": ("a.md", """## Login
#### Conditions of satisfaction
• Valid login opens the dashboard
• A wrong password shows an error
## Logout
*Expected behaviour:*
→ The session ends
""", BOTH),
    "letters, roman numerals and odd bullets": ("a.md", """## Login
Acceptance Criteria
a) Valid login opens the dashboard
b) A wrong password shows an error
## Logout
Acceptance Criteria
(i) The session ends
""", BOTH),
    "priority after the criteria": ("a.md", """## Login
Acceptance Criteria:
- Valid login opens the dashboard
- A wrong password shows an error
Priority: High
## Logout
Acceptance Criteria:
- The session ends
**Priority**: Low
""", BOTH),
    "field labels as bullets": ("a.md", """## Login
- **Priority:** High
- **Description:** The user logs in
- **Acceptance Criteria:**
  - Valid login opens the dashboard
  - A wrong password shows an error
## Logout
- **Priority:** Low
- **Acceptance Criteria:**
  - The session ends
""", BOTH),
    "epics and stories": ("a.md", """# Epic: Accounts
Everything about accounts.
## Story: Login
### Acceptance Criteria
- Valid login opens the dashboard
- A wrong password shows an error
## Story: Logout
### Acceptance Criteria
- The session ends
""", BOTH),
    "document with other chapters": ("a.md", """# Product requirements
## Introduction
This document describes the product.
## Functional requirements
### Login
Acceptance Criteria:
- Valid login opens the dashboard
- A wrong password shows an error
### Logout
Acceptance Criteria:
- The session ends
""", BOTH),
    "underlined headings": ("a.txt", """Login
=====
Acceptance Criteria:
- Valid login opens the dashboard
- A wrong password shows an error

Logout
======
Acceptance Criteria:
- The session ends
""", BOTH),
    "plain titles between blank lines": ("a.txt", """Login

The user logs in with a user name and a password.

Acceptance Criteria

- Valid login opens the dashboard
- A wrong password shows an error

Logout

Acceptance Criteria

- The session ends
""", BOTH),
    "plain titles, no bullets, no blank lines": ("a.txt", """Login
Acceptance Criteria:
Valid login opens the dashboard.
A wrong password shows an error.

Logout
Acceptance Criteria:
The session ends.
""", [("Login", ["Valid login opens the dashboard.", "A wrong password shows an error."]), ("Logout", ["The session ends."])]),
    "numbered chapters": ("a.txt", """1. Login
Acceptance Criteria:
- Valid login opens the dashboard
- A wrong password shows an error

2. Logout
Acceptance Criteria:
- The session ends
""", BOTH),
    "multi-level numbers": ("a.txt", """3 Functional requirements
3.1 Login
Acceptance criteria:
3.1.1 Valid login opens the dashboard
3.1.2 A wrong password shows an error
3.2 Logout
Acceptance criteria:
3.2.1 The session ends
""", BOTH),
    "ID headings": ("a.txt", """REQ-001 Login
Acceptance Criteria:
- Valid login opens the dashboard
- A wrong password shows an error
REQ-002 Logout
Acceptance Criteria:
- The session ends
""", BOTH),
    "record with labels": ("a.txt", """ID: REQ-1
Title: Login
Priority: High
Acceptance Criteria:
- Valid login opens the dashboard
- A wrong password shows an error

ID: REQ-2
Title: Logout
Acceptance Criteria:
- The session ends
""", BOTH),
    "bold titles": ("a.md", """**Login**
Acceptance Criteria:
- Valid login opens the dashboard
- A wrong password shows an error

**Logout**
Acceptance Criteria:
- The session ends
""", BOTH),
    "Jira wiki markup": ("a.txt", """h2. Login
*Acceptance Criteria*
# Valid login opens the dashboard
# A wrong password shows an error
h2. Logout
*Acceptance Criteria*
# The session ends
""", BOTH),
    "Markdown table": ("a.md", """# Requirements

| ID | Requirement | Priority | Acceptance Criteria |
|----|-------------|----------|---------------------|
| R1 | Login | High | Valid login opens the dashboard<br>A wrong password shows an error |
| R2 | Logout | Low | The session ends |
""", BOTH),
    "one field table per requirement": ("a.md", """| Field | Value |
|---|---|
| ID | R1 |
| Title | Login |
| Acceptance Criteria | - Valid login opens the dashboard<br>- A wrong password shows an error |

| Field | Value |
|---|---|
| ID | R2 |
| Title | Logout |
| Acceptance Criteria | The session ends |
""", BOTH),
    "Gherkin feature file": ("login.feature", """@smoke
Feature: Login
  As a user I want to log in

  Background:
    Given the user is registered

  # the usual case
  Scenario: Valid login
    Given the login page is open
    When the user submits valid credentials
    Then the dashboard is shown
    And the user name is shown

  Scenario: Wrong password
    When the user submits a wrong password
    Then an error is shown
""", [("Login", ["Valid login: Given the login page is open, When the user submits valid credentials, Then the dashboard is shown, And the user name is shown",
                 "Wrong password: When the user submits a wrong password, Then an error is shown"])]),
    "Given/When/Then on separate bullets": ("a.md", """## Login
Acceptance Criteria:
- Given the login page is open
- When the user submits valid credentials
- Then the dashboard is shown

- Given the login page is open
- When the user submits a wrong password
- Then an error is shown
""", [("Login", ["Given the login page is open, When the user submits valid credentials, Then the dashboard is shown",
                 "Given the login page is open, When the user submits a wrong password, Then an error is shown"])]),
    "Given/When/Then without a label": ("a.md", """## Login
As a user I want to log in.

Scenario 1: Valid login
Given the login page is open
When the user submits valid credentials
Then the dashboard is shown

Scenario 2: Wrong password
Given the login page is open
When the user submits a wrong password
Then an error is shown
""", [("Login", ["Valid login: Given the login page is open, When the user submits valid credentials, Then the dashboard is shown",
                 "Wrong password: Given the login page is open, When the user submits a wrong password, Then an error is shown"])]),
    "user stories without titles": ("a.txt", """As a user, I want to log in so that I can see my tasks.
Acceptance Criteria:
- Valid login opens the dashboard
- A wrong password shows an error

As a user, I want to log out so that nobody else sees my tasks.
Acceptance Criteria:
- The session ends
""", [("Log in", LOGIN[1]), ("Log out", LOGOUT[1])]),
    "shall statements": ("a.txt", """The system shall let a registered user log in.
The system shall lock the account after 5 failed logins.
The system shall end the session after 30 minutes.
""", [("The system shall let a registered user log in.", []), ("The system shall lock the account after 5 failed logins.", []),
      ("The system shall end the session after 30 minutes.", [])]),
    "sub-points": ("a.md", """## Password
Acceptance Criteria:
- The password must have:
  - at least 8 characters
  - at least one digit
- The field hides the typed characters
""", [("Password", ["The password must have: at least 8 characters", "The password must have: at least one digit", "The field hides the typed characters"])]),
    "web page": ("a.html", """<html><head><title>x</title><style>h2{color:red}</style></head><body><h1>Requirements</h1>
<h2>Login</h2><p><strong>Acceptance&nbsp;Criteria</strong></p><ul><li>Valid login opens <b>the dashboard</b></li><li><p>A wrong password shows an error</p></li></ul>
<h2>Logout</h2><table><tr><th>Acceptance Criteria</th></tr><tr><td>The session ends</td></tr></table></body></html>""", BOTH),
    # ------------------------------------------------------------------ tables as files
    "header is not the first row": ("a.csv", """Product requirements,,,
Version 3,,,
No.,Requirement Name,Prio.,Acceptance Criteria (AC)
1,Login,High,"Valid login opens the dashboard
A wrong password shows an error"
2,Logout,Low,The session ends
""", BOTH),
    "semicolons between columns": ("a.csv", """ID;Title;Acceptance criteria
1;Login;"1. Valid login opens the dashboard
2. A wrong password shows an error"
2;Logout;The session ends
""", BOTH),
    "one row per criterion, merged cells": ("a.csv", """ID,Title,Acceptance criteria
1,Login,Valid login opens the dashboard
,,A wrong password shows an error
2,Logout,The session ends
""", BOTH),
    "one column per criterion": ("a.csv", """Title,AC1,AC2
Login,Valid login opens the dashboard,A wrong password shows an error
Logout,The session ends,
""", BOTH),
    "Given, When and Then columns": ("a.tsv", "Story\tGiven\tWhen\tThen\nLogin\tthe login page is open\tvalid credentials are sent\tthe dashboard is shown\n",
                                     [("Login", ["Given the login page is open, When valid credentials are sent, Then the dashboard is shown"])]),
    # ------------------------------------------------------------------ data files
    "camelCase JSON": ("a.json", json.dumps({"userStories": [{"title": "Login", "acceptanceCriteria": LOGIN[1]}, {"title": "Logout", "acceptanceCriteria": "The session ends"}]}), BOTH),
    "Jira export": ("a.json", json.dumps({"issues": [
        {"key": "T-1", "fields": {"summary": "Login", "priority": {"name": "High"}, "description": "As a user I log in.\n\nAcceptance Criteria:\n* Valid login opens the dashboard\n* A wrong password shows an error"}},
        {"key": "T-2", "fields": {"summary": "Logout", "description": "Acceptance Criteria:\n* The session ends"}}]}), BOTH),
    "nested epics in YAML": ("a.yaml", """epics:
  - name: Accounts
    stories:
      - name: Login
        acceptance-criteria:
          - Valid login opens the dashboard
          - A wrong password shows an error
      - name: Logout
        acceptance-criteria: The session ends
""", BOTH),
    "requirements by ID": ("a.yaml", """REQ-1:
  title: Login
  ac: [Valid login opens the dashboard, A wrong password shows an error]
REQ-2:
  title: Logout
  ac: [The session ends]
""", BOTH),
}


# Layouts the reader was not written for: they were collected afterwards to test it.
TEXT |= {
    "product document with background chapters": ('prd.md', """# PRD: Team Calendar
**Author:** J. Smith | **Status:** Draft | **Last updated:** 2026-10-01

## 1. Problem
Teams miss meetings because calendars are not shared.

## 2. Goals
- Fewer missed meetings
- Less e-mail

## 3. Requirements

### 3.1 Shared calendar (P0)
Members can see each other's events.

**Must have**
- Members see events of their own team only
- Private events show as "Busy"

### 3.2 Event reminders (P1)
> As a member, I want a reminder so that I don't miss a meeting.

Acceptance:
1. A reminder is sent 10 minutes before the event.
2. Reminders can be switched off per event.

## 4. Out of scope
- Room booking

## 5. Open questions
- Do we need SMS?
""", [('Shared calendar', ['Members see events of their own team only', 'Private events show as "Busy"']), ('Event reminders', ['A reminder is sent 10 minutes before the event.', 'Reminders can be switched off per event.'])]),
    "specification with numbered chapters and shall sentences": ('srs.txt', """SOFTWARE REQUIREMENTS SPECIFICATION

1. INTRODUCTION
1.1 Purpose
This document specifies the requirements of the shop.
1.2 Scope
Web shop only.

2. FUNCTIONAL REQUIREMENTS
2.1 Shopping cart
FR-2.1.1 The system shall allow customers to add products to the cart.
FR-2.1.2 The system shall update the total when a quantity changes.
2.2 Checkout
FR-2.2.1 The system shall refuse an expired credit card.

3. NON-FUNCTIONAL REQUIREMENTS
NFR-1 The start page shall load in under 2 seconds.
""", [('The system shall allow customers to add products to the cart.', []), ('The system shall update the total when a quantity changes.', []), ('The system shall refuse an expired credit card.', []), ('The start page shall load in under 2 seconds.', [])]),
    "Given/When/Then table inside a story": ('azure.md', """## User Story 1234: Export report
**As a** manager
**I want** to export the report as PDF
**So that** I can send it to my boss

**Acceptance Criteria**
| # | Given | When | Then |
|---|---|---|---|
| 1 | a report is open | I click Export | a PDF is downloaded |
| 2 | no report is open | the page loads | Export is disabled |

**Notes**
Use the company logo.
""", [('Export report', ['Given a report is open, When I click Export, Then a PDF is downloaded', 'Given no report is open, When the page loads, Then Export is disabled'])]),
    "cards with checklists": ('trello.txt', """Card: Forgot password
Description
User can request a reset link.

Checklist
[ ] Link expires after 1 hour
[ ] Unknown e-mail shows the same message

Card: Change e-mail
Checklist
[ ] New address must be confirmed
""", [('Forgot password', ['Link expires after 1 hour', 'Unknown e-mail shows the same message']), ('Change e-mail', ['New address must be confirmed'])]),
    "capital headings": ('caps.txt', """PASSWORD RESET
The user can reset a forgotten password by e-mail.
ACCEPTANCE CRITERIA
- The link works once
- The link expires after 1 hour

PROFILE PICTURE
The user can upload a picture.
ACCEPTANCE CRITERIA
- Only JPG and PNG are accepted
- Files over 2 MB are refused
""", [('PASSWORD RESET', ['The link works once', 'The link expires after 1 hour']), ('PROFILE PICTURE', ['Only JPG and PNG are accepted', 'Files over 2 MB are refused'])]),
    "numbered criteria with steps below": ('gwt.txt', """User Story: Search
As a visitor I want to search products.

AC 1
GIVEN I am on the home page
WHEN I search for "shoes"
THEN I see all products with "shoes" in the name

AC 2
GIVEN I am on the home page
WHEN I search for "xyz"
THEN I see "No results"
""", [('Search', ['GIVEN I am on the home page, WHEN I search for "shoes", THEN I see all products with "shoes" in the name', 'GIVEN I am on the home page, WHEN I search for "xyz", THEN I see "No results"'])]),
    "data table and a requirement called Notes": ('data.md', """## Create task
As a user I want to create a task.

| Field | Type | Required |
|---|---|---|
| Title | text | yes |
| Due date | date | no |

### Acceptance criteria
- Title is mandatory
- Due date is optional

## Notes
As a user I want to add notes to a task.
### Acceptance criteria
- A note can hold 500 characters
""", [('Create task', ['Title is mandatory', 'Due date is optional']), ('Notes', ['A note can hold 500 characters'])]),
    "numbers for titles, letters for criteria": ('numbered.txt', """1) User registration
   a. The e-mail address must be valid
   b. The password has at least 8 characters
2) User login
   a. Wrong credentials show an error
   b. After 5 attempts the account is locked
""", [('User registration', ['The e-mail address must be valid', 'The password has at least 8 characters']), ('User login', ['Wrong credentials show an error', 'After 5 attempts the account is locked'])]),
    "Jira export with a custom field": ('jira.csv', """Issue Type,Issue key,Summary,Priority,Status,Description,Custom field (Acceptance Criteria)
Story,SHOP-1,Pay by card,Highest,To Do,"As a customer I want to pay by card","* Visa and Mastercard are accepted
* Expired cards are refused"
Story,SHOP-2,Pay by invoice,Low,To Do,"As a customer I want to pay by invoice",Only for registered customers
""", [('Pay by card', ['Visa and Mastercard are accepted', 'Expired cards are refused']), ('Pay by invoice', ['Only for registered customers'])]),
    "Azure DevOps export with HTML in cells": ('ado.csv', """ID;Work Item Type;Title;State;Acceptance Criteria
1;User Story;Login;New;<div>Given a user</div><div>When he logs in</div><div>Then he sees the dashboard</div>
""", [('Login', ['Given a user, When he logs in, Then he sees the dashboard'])]),
    "groups of records in JSON": ('dict.json', """{"project":"Shop","version":"1.0","requirements":{"functional":[{"id":"F1","text":"The user can log in","acceptance":["valid login works","invalid login fails"]}],"non_functional":[{"id":"N1","text":"Pages load in 2 s"}]}}""", [('The user can log in', ['valid login works', 'invalid login fails']), ('Pages load in 2 s', [])]),
    "emoji everywhere": ('bold_label.md', """### 📌 Login
**Priority:** 🔴 High
**Story:** As a user I want to log in

✅ **Acceptance Criteria:**
✔️ Valid login opens dashboard
✔️ Wrong password shows an error

### 📌 Logout
✅ **Acceptance Criteria:**
✔️ Session ends
""", [('Login', ['Valid login opens dashboard', 'Wrong password shows an error']), ('Logout', ['Session ends'])]),
    "Confluence page": ('confluence.html', """<h1>Checkout</h1><h2>User Stories</h2><table><tbody><tr><th>#</th><th>Title</th><th>User Story</th><th>Importance</th><th>Notes</th></tr><tr><td>1</td><td>Guest checkout</td><td>As a guest I want to buy without an account</td><td>Must have</td><td><ul><li>No password is asked</li><li>E-mail is mandatory</li></ul></td></tr></tbody></table><h2>Questions</h2><p>None</p>""", [('Guest checkout', [])]),
    "success criteria and wrapped bullets": ('sections_prose.txt', """Feature 1: Upload avatar

Description: Users can upload a profile picture.
Priority - Should have

Success criteria
* PNG and JPG only
* Max 2 MB
  Larger files are refused with a message
* The old picture is replaced

Feature 2: Delete account

Description: Users can delete their account.

Success criteria
* A confirmation is asked
* All personal data is removed within 30 days
""", [('Upload avatar', ['PNG and JPG only', 'Max 2 MB Larger files are refused with a message', 'The old picture is replaced']), ('Delete account', ['A confirmation is asked', 'All personal data is removed within 30 days'])]),
    "use cases with a numbered flow": ('uc.txt', """Use Case UC-01: Withdraw cash
Actor: Customer
Precondition: The card is valid
Main flow:
1. Customer inserts the card
2. Customer enters the PIN
3. ATM gives the money
Postconditions: The balance is reduced
Acceptance Criteria:
1. The amount is a multiple of 10
2. The balance never goes below zero

Use Case UC-02: Print receipt
Actor: Customer
Acceptance Criteria:
1. The receipt shows date and amount
""", [('Withdraw cash', ['The amount is a multiple of 10', 'The balance never goes below zero']), ('Print receipt', ['The receipt shows date and amount'])]),
    "epics, stories and criteria headings": ('nested.md', """# Shop

## Epic 1 - Cart

### US-1 Add to cart (High)

As a customer, I want to add a product to the cart, so that I can buy it later.

#### Acceptance Criteria

##### AC1 - Add once
- **Given** a product page
- **When** I click "Add"
- **Then** the cart shows 1 item

##### AC2 - Add twice
- **Given** a product already in the cart
- **When** I click "Add"
- **Then** the quantity is 2

#### Notes
Stock is checked later.

### US-2 Remove from cart (Low)

As a customer, I want to remove a product.

#### Acceptance Criteria
- The product disappears
- The total is updated

## Epic 2 - Payment
### US-3 Pay
AC:
Visa works
Mastercard works
""", [('Add to cart', ['Add once: Given a product page, When I click "Add", Then the cart shows 1 item', 'Add twice: Given a product already in the cart, When I click "Add", Then the quantity is 2']), ('Remove from cart', ['The product disappears', 'The total is updated']), ('Pay', ['Visa works', 'Mastercard works'])]),
    "title lines with bullets": ('simple_lines.txt', """Login page
- username field
- password field
- error on wrong password

Dashboard
- shows my tasks
- shows the date
""", [('Login page', ['username field', 'password field', 'error on wrong password']), ('Dashboard', ['shows my tasks', 'shows the date'])]),
    "test sheet with expected results": ('qa_table.csv', """Module,Requirement ID,Requirement Description,Expected Result,Priority (H/M/L)
Login,R-1,User logs in with valid data,Dashboard is shown,H
Login,R-2,User logs in with a wrong password,Error is shown,M
""", [('User logs in with valid data', ['Dashboard is shown']), ('User logs in with a wrong password', ['Error is shown'])]),
    "criteria as sub-bullets with a label each": ('semi_struct.md', """- **REQ-1**: User can log in
  - AC: valid login opens dashboard
  - AC: wrong password shows error
- **REQ-2**: User can log out
  - AC: session ends
""", [('User can log in', ['valid login opens dashboard', 'wrong password shows error']), ('User can log out', ['session ends'])]),
    "only a list of requirements": ('bullets_only.md', """# Requirements
- The user can log in
- The user can log out
- The user can reset the password
""", [('The user can log in', []), ('The user can log out', []), ('The user can reset the password', [])]),
    "lines wrapped at 80 characters": ('wrapped.txt', """REQ-1: Login

Acceptance Criteria:
- When the user submits the correct user name and
  password, the dashboard is
  shown.
- Wrong data
  shows an error.
""", [('Login', ['When the user submits the correct user name and password, the dashboard is shown.', 'Wrong data shows an error.'])]),
    "German label": ('german.md', """## Anmeldung
Akzeptanzkriterien:
- Gültige Anmeldung öffnet das Dashboard
- Falsches Passwort zeigt einen Fehler
""", [('Anmeldung', ['Gültige Anmeldung öffnet das Dashboard', 'Falsches Passwort zeigt einen Fehler'])]),
    "grouped by priority": ('moscow.md', """## Must have
- The user can log in
- The user can log out
## Could have
- The user can change the theme
""", [('The user can log in', []), ('The user can log out', []), ('The user can change the theme', [])]),
    "Jira API answer with a rich-text document": ('adf.json', """{"issues":[{"key":"A-1","fields":{"summary":"Login","description":{"type":"doc","version":1,"content":[{"type":"paragraph","content":[{"type":"text","text":"As a user I log in"}]},{"type":"heading","attrs":{"level":3},"content":[{"type":"text","text":"Acceptance Criteria"}]},{"type":"bulletList","content":[{"type":"listItem","content":[{"type":"paragraph","content":[{"type":"text","text":"Valid login works"}]}]},{"type":"listItem","content":[{"type":"paragraph","content":[{"type":"text","text":"Invalid login fails"}]}]}]}]}}}]}""", [('Login', ['Valid login works', 'Invalid login fails'])]),
    "scenarios as data": ('steps.yaml', """features:
  - feature: Login
    priority: high
    scenarios:
      - name: Valid login
        given: a registered user
        when: he logs in
        then: [the dashboard is shown, his name is shown]
""", [('Login', ['Valid login: Given a registered user, When he logs in, Then the dashboard is shown, and his name is shown'])]),
}


@pytest.mark.parametrize("name", TEXT)
def test_layout_is_understood(name):
    file, text, expected = TEXT[name]
    assert got(file, text) == expected


def docx(build) -> bytes:
    from docx import Document
    d, buf = Document(), io.BytesIO()
    build(d)
    d.save(buf)
    return buf.getvalue()


def test_word_file_with_sub_headings_and_plain_paragraphs():
    def build(d):
        d.add_heading("Product requirements", 0)
        for title, acs in BOTH:
            d.add_heading(title, 2)
            d.add_heading("Acceptance criteria", 3)
            for a in acs:
                d.add_paragraph(a)
    assert got("a.docx", docx(build)) == BOTH


def test_word_file_with_bold_titles_and_real_lists():
    def build(d):
        for title, acs in BOTH:
            d.add_paragraph().add_run(title).bold = True
            d.add_paragraph("The user does it.")
            d.add_paragraph().add_run("Acceptance Criteria:").bold = True
            for a in acs:
                d.add_paragraph(a, style="List Number")
    assert got("a.docx", docx(build)) == BOTH


def test_word_tables_stay_with_their_heading():
    def build(d):
        for title, acs in BOTH:
            d.add_heading(title, 1)
            t = d.add_table(rows=2, cols=2)
            for (r, c), text in {(0, 0): "Priority", (0, 1): "High", (1, 0): "Acceptance Criteria", (1, 1): "\n".join(acs)}.items():
                t.cell(r, c).text = text
    data = docx(build)
    assert got("a.docx", data) == BOTH and parse_file("a.docx", data).items[1].priority == Priority.HIGH


def test_excel_sheet_with_a_title_row_and_merged_cells():
    from openpyxl import Workbook
    wb, buf = Workbook(), io.BytesIO()
    ws = wb.active
    for row in (["Requirements of the product"], [], ["Req. ID", "Requirement", "User Story", "Acceptance Criteria"],
                ["R1", "Login", "As a user I log in", LOGIN[1][0]], [None, None, None, LOGIN[1][1]], ["R2", "Logout", "As a user I log out", LOGOUT[1][0]]):
        ws.append(row)
    wb.save(buf)
    data = buf.getvalue()
    assert got("a.xlsx", data) == BOTH and parse_file("a.xlsx", data).items[0].description == "As a user I log in"


def test_pdf_with_sub_headings_and_bullets_on_their_own_line():
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for i, line in enumerate(["REQ-1 Login", "Acceptance Criteria", "•", "Valid login opens the dashboard", "•", "A wrong password shows an error", "REQ-2 Logout",
                              "Acceptance Criteria", "•", "The session ends"]):
        c.drawString(50, 800 - 18 * i, line)
    c.save()
    assert got("a.pdf", buf.getvalue()) == BOTH
