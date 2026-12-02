"""Create/repair immutable automation package versions on disk + database, with static validation and traceability."""
from __future__ import annotations

import shutil
from pathlib import Path

from ...config.settings import Settings
from ...database.store import Store
from ...domain import models as m
from ...domain.enums import ArtifactType, LinkType, ValidationLevel as L
from .. import traceability as tr
from ..validation.validators import validate_automation_mapping
from .merge import merge_function_edits
from .static_checks import diff_guard, extract_function_map, normalize_testcase_markers, run_static_checks, unified_diff
from .workspace import Workspace, WorkspaceError, scaffold_files, sha256_text
from urllib.parse import urlparse


def allowed_hosts(cfg: m.ProjectConfig) -> set[str]:
    return {h for h in (urlparse(cfg.web_base_url).hostname, urlparse(cfg.api_base_url).hostname) if h}


class AutomationService:
    def __init__(self, store: Store, settings: Settings):
        self.store, self.settings = store, settings

    def package_dir(self, display_id: str, version: int) -> Path:
        return self.settings.artifacts_dir / "automation" / display_id / f"v{version}"

    def workspace_of(self, pkg: m.AutomationPackage) -> Workspace:
        return Workspace(self.package_dir(pkg.artifact_id, pkg.version))

    def files_of(self, pkg: m.AutomationPackage) -> dict[str, str]:
        ws = self.workspace_of(pkg)
        return {r.file_path: ws.read(r.file_path) for r in pkg.records}

    def _next_version(self, display_id: str) -> int:
        latest = self.store.get_artifact(display_id)
        return 1 if latest is None else latest.version + 1

    def _fresh_dir(self, display_id: str, version: int) -> Path:
        """Create the folder for a NOT-yet-stored version. A leftover folder from a crashed attempt (no DB record) is discarded,
        so 'Resume' works; a folder that belongs to a stored version is never touched."""
        root = self.package_dir(display_id, version)
        if root.exists():
            if self.store.get_artifact(display_id, version) is not None:
                raise WorkspaceError(f"{root} belongs to a stored package version (versions are immutable)")
            shutil.rmtree(root)
        root.mkdir(parents=True)
        return root

    # ------------------------------------------------------------------ create (first version, from the agent's draft)
    def create_package(self, draft: m.AutomationDraft, design_ref: m.ArtifactRef, design: m.TestDesignPackage,
                       cfg: m.ProjectConfig, *, lineage: str | None = None) -> tuple[m.ArtifactRef, m.AutomationPackage]:
        did = lineage or self.store.next_id("AUT")
        version = 1 if lineage is None else self._next_version(lineage)
        root = self._fresh_dir(did, version)
        ws = Workspace(root)
        support = scaffold_files()
        for rel, text in support.items():
            ws.write(rel, text)
        files: dict[str, str] = {}
        validation = m.ValidationResult()
        candidates = {t.id: t.title for t in design.test_cases if tr.is_automation_candidate(t)}
        fix_notes: list[str] = []
        for f in draft.files:
            f.content, notes = normalize_testcase_markers(f.content, candidates)
            fix_notes += notes
        draft.generation_notes = list(draft.generation_notes) + fix_notes
        for f in draft.files:
            try:
                ws.write(f.path, f.content)
                files[f.path] = f.content
            except WorkspaceError as e:
                validation.add(L.BLOCKER, "CODE_PATH", str(e), f.path)
        records: list[m.AutomationScriptRecord] = []
        for i, f in enumerate(draft.files, 1):
            if f.path not in files:
                continue
            try:
                maps, _ = extract_function_map(f.content)          # authoritative: read from decorators, not from the LLM's claim
            except SyntaxError:
                maps = f.functions
            records.append(m.AutomationScriptRecord(script_id=f"{did}-S{i:02d}", version=version, file_path=f.path, framework=f.framework,
                                                    functions=maps, file_hash=sha256_text(f.content)))
        pkg = m.AutomationPackage(
            artifact_id=did, version=version, design_id=design_ref.artifact_id, design_version=design_ref.version, records=records,
            support_files={k: sha256_text(v) for k, v in support.items()},
            env_var_names=sorted(set(draft.env_var_names) | {"STLC_WEB_BASE_URL", "STLC_API_BASE_URL"}),
            dependencies=draft.dependencies or ["pytest", "pytest-playwright", "playwright", "httpx"],
            generation_notes=draft.generation_notes, known_limitations=draft.known_limitations, workspace_dir=str(root),
            static_validation=validation)
        pkg = self._validate(pkg, files, design, cfg)
        ref = self.store.save_artifact(ArtifactType.AUTOMATION_PACKAGE, pkg, display_id=did, created_by="senior_automation_engineer")
        saved: m.AutomationPackage = self.store.load(ref)
        self.store.add_links(tr.automation_links(saved))
        self.store.audit("AUTOMATION_PACKAGE_CREATED", details=ref.model_dump())
        return ref, saved

    def _validate(self, pkg: m.AutomationPackage, files: dict[str, str], design: m.TestDesignPackage,
                  cfg: m.ProjectConfig) -> m.AutomationPackage:
        v = pkg.static_validation
        for f in run_static_checks(files, allowed_hosts(cfg)).findings + validate_automation_mapping(pkg, design, cfg).findings:
            v.findings.append(f)
        if not v.findings:
            v.add(L.PASS, "STATIC_OK", "All static checks passed.")
        return pkg.model_copy(update={"static_validation": v})

    # ------------------------------------------------------------------ repair (new immutable version, original preserved)
    def apply_repair(self, parent: m.AutomationPackage, changed: list[m.DraftFile], request: m.RepairRequest,
                     design: m.TestDesignPackage, cfg: m.ProjectConfig) -> tuple[m.ArtifactRef | None, m.ValidationResult, str]:
        old_files = self.files_of(parent)
        new_files = dict(old_files)
        guard = m.ValidationResult()
        for f in changed:
            if f.path not in old_files:
                guard.add(L.BLOCKER, "REPAIR_NEW_FILE", f"{f.path}: a repair may only change existing generated test files.", f.path)
            else:
                new_files[f.path] = merge_function_edits(old_files[f.path], f.content)   # a function-only answer is spliced, not taken as the whole file
        only_changed = {p: new_files[p] for p in new_files if new_files[p] != old_files[p]}
        if not only_changed and not guard.has_blocker:
            guard.add(L.BLOCKER, "REPAIR_NO_CHANGE", "The repair did not change any file.")
        guard.findings += diff_guard({p: old_files[p] for p in only_changed if p in old_files}, only_changed).findings
        guard.findings += run_static_checks(only_changed, allowed_hosts(cfg)).findings
        # The failing test's mapping must stay the same and no code outside the allowed scope is touched
        if guard.has_blocker:
            return None, guard, ""
        diff = unified_diff(old_files, new_files)
        # Number from the LATEST stored version of the lineage, not parent+1: a re-run of an older approved version
        # (e.g. 'Retry this phase') must not collide with repair versions created by an earlier run.
        version = self._next_version(parent.artifact_id)
        dest = self._fresh_dir(parent.artifact_id, version)
        dest.rmdir()                                          # copy_to creates it
        ws = Workspace(self.package_dir(parent.artifact_id, parent.version)).copy_to(dest)
        for p, text in only_changed.items():
            ws.write(p, text)
        diff_rel = f"diffs/{request.repair_request_id}.diff"
        ws.write(diff_rel, diff)
        records = [r.model_copy(update={"version": version, "file_hash": sha256_text(new_files[r.file_path]),
                                        "functions": extract_function_map(new_files[r.file_path])[0]}) for r in parent.records]
        pkg = parent.model_copy(update={"version": version, "parent_version": parent.version, "records": records,
                                        "static_validation": m.ValidationResult(), "workspace_dir": str(ws.root),
                                        "change_note": f"{request.repair_request_id}: {request.summary[:200]}"})
        pkg = self._validate(pkg, new_files, design, cfg)
        ref = self.store.save_artifact(ArtifactType.AUTOMATION_PACKAGE, pkg, display_id=parent.artifact_id, created_by="senior_automation_engineer")
        self.store.add_links([m.TraceabilityLink(source_artifact_id=request.repair_request_id, source_artifact_type="REPAIR",
                                                  target_artifact_id=parent.artifact_id, target_artifact_type="AUTOMATION_PACKAGE",
                                                  link_type=LinkType.REPAIRS, source_version=None, target_version=version)])
        return ref, pkg.static_validation, str(ws.root / diff_rel)

    def verify_integrity(self, pkg: m.AutomationPackage) -> list[str]:
        """Executed code must be byte-identical to what was validated/approved."""
        ws, bad = self.workspace_of(pkg), []
        for r in pkg.records:
            if not ws.exists(r.file_path) or ws.hash(r.file_path) != r.file_hash:
                bad.append(r.file_path)
        for rel, h in pkg.support_files.items():
            if not ws.exists(rel) or ws.hash(rel) != h:
                bad.append(rel)
        return bad
