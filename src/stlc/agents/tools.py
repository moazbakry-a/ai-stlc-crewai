"""Least-privilege CrewAI tools. Read-only, path-scoped, secret-redacted. No shell, no network, no script editing."""
from __future__ import annotations

from pathlib import Path

from ..config.settings import Settings
from ..database.store import Store
from ..services.automation.static_checks import run_static_checks
from ..services.automation.workspace import Workspace, WorkspaceError
from ..services.redaction import redact


def build_tools(store: Store, settings: Settings, workspace_getter=None, hosts_getter=None) -> dict[str, list]:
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
        path: str = Field(description="Relative path inside the current automation workspace")

    class WorkspaceReadTool(BaseTool):
        name: str = "read_workspace_file"
        description: str = "Read a generated test file from the CURRENT automation workspace (read-only, path-scoped)."
        args_schema: type[BaseModel] = _PathArgs

        def _run(self, path: str) -> str:
            ws: Workspace | None = workspace_getter() if workspace_getter else None
            if ws is None:
                return "no workspace is active"
            try:
                return redact(ws.read(path)[:8000], settings.secret_values())
            except (WorkspaceError, OSError) as e:
                return f"cannot read: {e}"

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

    return {"qa_lead": [ArtifactLookupTool()], "test_design": [], "automation_engineer": [WorkspaceReadTool(), StaticCheckTool()],
            "execution": [EvidenceReaderTool()]}
