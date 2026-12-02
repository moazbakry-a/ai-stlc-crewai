# Vikunja Local — Sample Requirements for STLC Demo

## Document information

- **Project:** Vikunja Local QA Demonstration
- **Document version:** 1.0
- **Baseline status:** Submitted for stakeholder review and approval
- **Target environment:** LOCAL / development instance
- **Application type:** Web application
- **Target URL:** `http://127.0.0.1:3456/`
- **Test scope:** Basic task management through the web user interface
- **Out of scope:** API testing, performance testing, security testing, mobile testing, administration, user management, and integrations

## 1. Purpose

This document defines a small set of functional requirements to demonstrate the AI-powered Software Testing Life Cycle (STLC) workflow against a locally hosted Vikunja instance.

The objective is to verify that an authenticated user can create, update, complete, and reopen tasks in an accessible project or task list.

## 2. Preconditions and assumptions

1. The Vikunja instance is running and reachable at the configured target URL.
2. A valid, non-administrator test account is available, and its credentials are configured securely in the local STLC environment. Credentials must not be included in this document.
3. The test account can access at least one existing project/list in which test tasks may be created.
4. Tests must use a dedicated project/list or clearly identifiable test data. Do not modify real user tasks.
5. The application is a local development/test instance, not a production system.
6. Test data should use a unique title prefix such as `STLC-DEMO-` to make created records easy to identify and clean up manually.
7. The requirements describe expected user-visible behavior. The test-design and automation agents must use the actual controls and terminology exposed by the installed Vikunja version; they must not invent UI elements or application behavior.

## 3. Functional requirements

### US-01 — Create a task

**As an** authenticated Vikunja user,  
**I want** to create a task in a project/list I can access,  
**so that** I can record work that needs to be completed.

#### Acceptance criteria

- **AC-01.1 — Successful task creation**  
  Given the user is authenticated and has opened an accessible project/list, when the user enters a non-empty task title and saves the task, then the task is created and is visible in that project/list.

- **AC-01.2 — Task title is retained**  
  Given a task has been created successfully, when the task is viewed again or the page is refreshed, then its title is still displayed correctly.

- **AC-01.3 — Empty title is rejected**  
  Given the user is creating a task, when the user submits a title that is empty or contains only whitespace, then the application must prevent creation and provide visible validation feedback. No task with an empty title is created.

- **AC-01.4 — Task can be identified**  
  Given a task has been created, when it appears in the project/list, then its title can be used to distinguish it from the other test tasks created for this demonstration.

### US-02 — Update an existing task

**As an** authenticated Vikunja user,  
**I want** to update the title and description of a task I can access,  
**so that** task information remains accurate as work changes.

#### Acceptance criteria

- **AC-02.1 — Update task title**  
  Given an existing task is available to the user, when the user changes its title and saves the change, then the updated title is displayed.

- **AC-02.2 — Update task description**  
  Given an existing task is available and the installed Vikunja interface exposes a description field, when the user changes the description and saves the change, then the updated description is displayed when the task is opened again.

- **AC-02.3 — Changes persist**  
  Given a task has been updated successfully, when the user refreshes the page and opens the same task, then the saved title and description remain unchanged.

- **AC-02.4 — Unchanged task remains accessible**  
  Given the user updates one task, when the user returns to the project/list, then the task remains present and accessible.

### US-03 — Complete and reopen a task

**As an** authenticated Vikunja user,  
**I want** to mark a task as completed and reopen it when necessary,  
**so that** the task's completion state reflects its current status.

#### Acceptance criteria

- **AC-03.1 — Mark task as completed**  
  Given an existing task is not completed, when the user marks it as completed using the available interface control, then the application visibly represents the task as completed.

- **AC-03.2 — Completion state persists**  
  Given a task has been marked as completed, when the user refreshes the page and views the task, then it remains completed.

- **AC-03.3 — Reopen a completed task**  
  Given a task is completed, when the user changes its state back to not completed using the available interface control, then the application visibly represents it as open/not completed.

- **AC-03.4 — Reopened state persists**  
  Given a completed task has been reopened, when the user refreshes the page and views the task, then it remains not completed.

## 4. General quality and testability constraints

1. Each acceptance criterion must be independently testable and traceable to at least one test case.
2. Tests must verify observable behavior and persisted results, not merely that a button was clicked.
3. Tests must not depend on fixed task names. Use unique test data for each run.
4. Tests must not assume a specific locator, CSS selector, or page layout in advance. The automation engineer must inspect the actual application and use stable, user-facing locators where possible.
5. A failed business assertion must be reported as a test failure/potential application defect. It must not be hidden by changing the expected result.
6. Automation self-healing may address automation-script problems such as invalid locators, synchronization issues, and flaky interactions, but must not change these requirements or their expected outcomes.
7. If a requirement cannot be exercised because the installed Vikunja version does not expose the described capability, report the limitation for human review rather than inventing behavior.

## 5. Suggested test data

Use unique values for every execution. Examples:

- Task title: `STLC-DEMO-Create-task-<unique-suffix>`
- Updated title: `STLC-DEMO-Updated-task-<unique-suffix>`
- Description: `Created and updated by the AI-STLC demonstration test run.`

Do not put passwords, API tokens, session cookies, or other secrets in test data, prompts, screenshots, or reports.

## 6. Approval note

This is a sample requirements baseline for a local portfolio demonstration. A human stakeholder must review and approve it in the STLC application before the workflow proceeds. Any change to the expected behavior must be made in a new reviewed version of this document.
