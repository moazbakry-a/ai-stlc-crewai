"""Least-privilege CrewAI tools. Read-only, path-scoped, secret-redacted. No shell, no script editing.

The only network access is the browser tools, which drive the isolated, read-only, same-domain session in discovery_worker --serve."""
from __future__ import annotations

from pathlib import Path

from ..config.settings import Settings
from ..database.store import Store
from ..services.automation.static_checks import run_static_checks
from ..services.redaction import redact


def build_tools(store: Store, settings: Settings, hosts_getter=None) -> dict[str, list]:
    """Returns {"qa_lead": [...], "automation_engineer": [...], "execution": [...], "test_design": []}."""
    from crewai.tools import BaseTool          # lazy import
    from pydantic import BaseModel, Field

    class _ArtifactArgs(BaseModel):
        artifact_id: str = Field(description="Display ID, e.g. TP-001 or TD-001")
        version: int | None = Field(default=None, description="Optional version; latest when omitted")

    class ArtifactLookupTool(BaseTool):
        name: str = "lookup_artifact"
        description: str = "Read-only lookup of a persisted STLC artifact (plan, design, outcome...) as truncated JSON."
        args_schema: type[BaseModel] = _ArtifactArgs

        def _run(self, artifact_id: str, version: int | None = None) -> str:
            rec = store.get_artifact(artifact_id, version)
            return redact(str(rec.content)[:6000], settings.secret_values()) if rec else "not found"

    class _PathArgs(BaseModel):
        path: str = Field(description="Path of a recorded execution log/junit file")

    class _CodeArgs(BaseModel):
        path: str = Field(description="Intended path, e.g. tests/test_login.py")
        code: str = Field(description="Python source to check")

    class StaticCheckTool(BaseTool):
        name: str = "static_check_code"
        description: str = "Run the application's static checks (syntax, imports allow-list, credentials, skips) on a code snippet. Does not execute it."
        args_schema: type[BaseModel] = _CodeArgs

        def _run(self, path: str, code: str) -> str:
            res = run_static_checks({path: code}, hosts_getter() if hosts_getter else set(), check_installed=False)
            return "\n".join(f"{f.level.value} {f.code}: {f.message}" for f in res.findings) or "PASS"

    class EvidenceReaderTool(BaseTool):
        name: str = "read_execution_evidence"
        description: str = "Read a redacted log/junit file produced by a recorded run (read-only, limited to the execution artifacts folder)."
        args_schema: type[BaseModel] = _PathArgs

        def _run(self, path: str) -> str:
            root = (settings.artifacts_dir / "execution").resolve()
            p = Path(path).resolve()
            if root not in p.parents or p.suffix not in (".log", ".xml", ".txt"):
                return "refused: only .log/.xml/.txt files under the execution artifacts folder can be read"
            return redact(p.read_text(encoding="utf-8", errors="replace")[:8000], settings.secret_values())

    return {"qa_lead": [ArtifactLookupTool()], "test_design": [], "automation_engineer": [StaticCheckTool()],
            "execution": [EvidenceReaderTool()]}


def build_browser_tools(session) -> list:
    """Tools over one live BrowserSession (services/automation/browser_session.py). Created per generation, never cached."""
    from crewai.tools import BaseTool          # lazy import
    from pydantic import BaseModel, Field

    def run(cmd: str, **args) -> str:
        return session.as_tool_text(session.call(cmd, **{k: v for k, v in args.items() if v not in (None, "")}))

    kinds = "role | label | placeholder | text | test_id | css"

    class _NavArgs(BaseModel):
        path: str = Field(description="Path inside the application, e.g. /projects or /tasks/5 (other domains are refused)")

    class NavigateTool(BaseTool):
        name: str = "browser_navigate"
        description: str = "Open a page of the application under test (read-only session, already logged in with the test account). Returns URL, title and the ARIA snapshot."
        args_schema: type[BaseModel] = _NavArgs

        def _run(self, path: str) -> str:
            return run("navigate", path=path)

    class _SnapArgs(BaseModel):
        by: str = Field(default="", description=f"Optional: limit the snapshot to one element found by {kinds}")
        value: str = Field(default="", description="Role, label text, placeholder, text, test id or css selector")
        name: str = Field(default="", description="Accessible name (only with by=role)")

    class SnapshotTool(BaseTool):
        name: str = "browser_snapshot"
        description: str = "ARIA accessibility snapshot of the current page, or of one region/element of it. Use it to read roles and accessible names."
        args_schema: type[BaseModel] = _SnapArgs

        def _run(self, by: str = "", value: str = "", name: str = "") -> str:
            return run("snapshot", by=by, value=value, name=name)

    class _FindArgs(BaseModel):
        by: str = Field(description=f"Locator kind: {kinds}. Prefer role, label and placeholder.")
        value: str = Field(description="e.g. 'button' for role, 'Username' for label")
        name: str = Field(default="", description="Accessible name when by=role, e.g. 'Login'")
        exact: bool = Field(default=False, description="Exact name/text match")

    class FindTool(BaseTool):
        name: str = "browser_find_elements"
        description: str = ("Check a locator on the current page BEFORE using it in a script: how many elements match, whether it is unique, and each match's "
                            "tag, role, accessible attributes (aria-label, placeholder, name, type, data-testid, href) and visibility. Never returns input values.")
        args_schema: type[BaseModel] = _FindArgs

        def _run(self, by: str, value: str, name: str = "", exact: bool = False) -> str:
            return run("find", by=by, value=value, name=name, exact=exact)

    class _NoArgs(BaseModel):
        pass

    class NavigationTool(BaseTool):
        name: str = "browser_navigation_elements"
        description: str = "List the current page's navigation regions, tab lists, menus, menu/disclosure toggles and same-domain links, to discover further pages and UI states."
        args_schema: type[BaseModel] = _NoArgs

        def _run(self) -> str:
            return run("navigation")

    class _OpenArgs(BaseModel):
        role: str = Field(description="tab | menuitem | link | treeitem | option | button (buttons only when they are menu/disclosure toggles)")
        name: str = Field(description="Accessible name of the element")
        exact: bool = Field(default=False, description="Exact name match")

    class OpenTool(BaseTool):
        name: str = "browser_open"
        description: str = ("Reveal another UI state by activating ONE tab, menu item, menu toggle or same-domain link, then return the new snapshot. "
                            "Anything that could change data (delete, save, submit, logout ...) is refused, and the session blocks all non-GET requests anyway.")
        args_schema: type[BaseModel] = _OpenArgs

        def _run(self, role: str, name: str, exact: bool = False) -> str:
            return run("open", role=role, name=name, exact=exact)

    class _ShotArgs(BaseModel):
        label: str = Field(default="page", description="Short label for the file name")

    class ScreenshotTool(BaseTool):
        name: str = "browser_screenshot"
        description: str = "Save a screenshot of the current page (password fields masked) for the human reviewer. Returns only the saved file path, not the image."
        args_schema: type[BaseModel] = _ShotArgs

        def _run(self, label: str = "page") -> str:
            return run("screenshot", label=label)

    return [NavigateTool(), SnapshotTool(), FindTool(), NavigationTool(), OpenTool(), ScreenshotTool()]
