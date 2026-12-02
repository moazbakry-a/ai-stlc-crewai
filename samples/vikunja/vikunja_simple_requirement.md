# Vikunja - Minimal Requirement for STLC Smoke Test

## REQ: User can create a task
Priority: Medium
Story: As a logged-in Vikunja user, I want to create a task with a title so that I can track a piece of work.
Notes: Use an existing test project or list. This requirement covers only basic task creation.
Acceptance Criteria:
- Given the user is logged in and has access to a project or list, when the user creates a task with a non-empty title, then the task is saved and appears in that project or list.
- Given the user is creating a task, when the title is empty, then the task is not created and a validation message is displayed.
