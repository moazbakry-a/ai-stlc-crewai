# Requirements template (Markdown)

This is one possible layout, not a rule: the import also reads other headings, numbered chapters, tables, user stories,
Given/When/Then and plain lines, and shows what it recognised before anything is added.
Here each `##` heading is one requirement, with its criteria under `Acceptance Criteria:`.
Optional lines: `Priority: High|Medium|Low`, `Story:`, `Notes:`.
(The same fields work as columns in CSV/XLSX: `id, title, description, priority, notes, acceptance criteria`,
or as `requirements:` / `acceptance_criteria:` lists in JSON/YAML.)

## REQ: User can log in
Priority: High
Story: As a registered user I want to log in so that I can see my tasks.
Notes: Passwords are never shown on screen.
Acceptance Criteria:
- Given valid credentials, when the user submits the login form, then the dashboard is shown.
- Given an invalid password, when the user submits the form, then an error message is shown and no session is created.
- The password field masks the typed characters.

## REQ: User can create a task
Priority: Medium
Story: As a logged-in user I want to create a task with a title so that I can track my work.
Acceptance Criteria:
- A task title of 1 to 250 characters is accepted and the task appears in the list.
- An empty title is rejected with a validation message.
