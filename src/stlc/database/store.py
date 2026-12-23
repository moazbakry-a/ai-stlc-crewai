"""SQLite source of truth: immutable versioned artifacts, approvals bound to version+hash, links, audit, jobs.

Uses the standard-library sqlite3 module (justified lightweight alternative to SQLAlchemy: zero extra dependency,
explicit SQL, easy to audit). Every state change runs inside a transaction (BEGIN IMMEDIATE).
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from pydantic import BaseModel

from ..domain import models as m
from ..domain.enums import PREFIX, ArtifactType, Decision, Gate

SCHEMA_VERSION = 1
BOOT_TOKEN = uuid.uuid4().hex   # identifies this Python process (used to detect jobs killed by a restart)

MODEL_BY_TYPE: dict[ArtifactType, type[BaseModel]] = {
    ArtifactType.REQUIREMENTS_BASELINE: m.RequirementsBaseline,
    ArtifactType.READINESS_REPORT: m.RequirementsReadinessReport,
    ArtifactType.TEST_PLAN: m.TestPlan,
    ArtifactType.TEST_DESIGN: m.TestDesignPackage,
    ArtifactType.AUTOMATION_PACKAGE: m.AutomationPackage,
    ArtifactType.EXECUTION_RUN: m.ExecutionRunReport,
    ArtifactType.EXECUTION_OUTCOME: m.ExecutionOutcome,
    ArtifactType.CLOSURE_REPORT: m.TestClosureReport,
    ArtifactType.QA_ASSESSMENT: m.QAPhaseAssessment,
    ArtifactType.REGRESSION_REPORT: m.RegressionReport,
}
ID_FIELD = {ArtifactType.EXECUTION_RUN: "run_id", ArtifactType.CLOSURE_REPORT: "report_id", ArtifactType.REGRESSION_REPORT: "regression_id"}


class StaleApprovalError(Exception):
    """Approval attempted against an artifact version/hash that is not the stored one."""


class StoreError(Exception):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


JOB_STALE_SECONDS = 180            # a job whose process has not sent a heartbeat for this long is considered dead


def _iso_ago(seconds: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(timespec="seconds")


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def id_key(display_id: str) -> tuple:
    """Sort key for display IDs: RUN-999 comes before RUN-1000 (plain text order puts it after)."""
    prefix, _, number = display_id.rpartition("-")
    return (prefix, int(number)) if number.isdigit() else (display_id, 0)


def content_hash(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


@dataclass
class ArtifactRecord:
    uid: str
    display_id: str
    type: ArtifactType
    version: int
    content: dict
    content_hash: str
    created_at: str
    created_by: str

    @property
    def ref(self) -> m.ArtifactRef:
        return m.ArtifactRef(artifact_id=self.display_id, version=self.version, content_hash=self.content_hash)

    def model(self):
        return MODEL_BY_TYPE[self.type].model_validate(self.content)


_DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS counters (prefix TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS workflow (id INTEGER PRIMARY KEY CHECK (id = 1), status TEXT NOT NULL, state_json TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS artifacts (
  uid TEXT PRIMARY KEY, display_id TEXT NOT NULL, type TEXT NOT NULL, version INTEGER NOT NULL,
  content_json TEXT NOT NULL, content_hash TEXT NOT NULL, created_at TEXT NOT NULL, created_by TEXT NOT NULL,
  UNIQUE (display_id, version));
CREATE TABLE IF NOT EXISTS approvals (
  uid TEXT PRIMARY KEY, display_id TEXT NOT NULL UNIQUE, gate TEXT NOT NULL, artifact_id TEXT NOT NULL,
  artifact_version INTEGER NOT NULL, artifact_hash TEXT NOT NULL, decision TEXT NOT NULL, reviewer TEXT NOT NULL,
  comments TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE (gate, artifact_id, artifact_version));
CREATE TABLE IF NOT EXISTS links (
  id INTEGER PRIMARY KEY AUTOINCREMENT, src_id TEXT NOT NULL, src_type TEXT NOT NULL, tgt_id TEXT NOT NULL,
  tgt_type TEXT NOT NULL, link_type TEXT NOT NULL, src_version INTEGER, tgt_version INTEGER,
  UNIQUE (src_id, tgt_id, link_type, src_version, tgt_version));
CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, event_type TEXT NOT NULL,
  actor TEXT NOT NULL, gate TEXT NOT NULL, details_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS clarifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT, baseline_id TEXT NOT NULL, baseline_version INTEGER NOT NULL,
  review_number INTEGER NOT NULL, request_text TEXT NOT NULL, response_text TEXT, status TEXT NOT NULL,
  created_at TEXT NOT NULL, answered_at TEXT);
CREATE TABLE IF NOT EXISTS test_results (
  run_id TEXT NOT NULL, test_case_id TEXT NOT NULL, script_id TEXT, status TEXT NOT NULL, health TEXT NOT NULL,
  duration REAL, attempt INTEGER, error_summary TEXT, evidence_json TEXT, started_at TEXT, finished_at TEXT,
  PRIMARY KEY (run_id, test_case_id));
CREATE TABLE IF NOT EXISTS repairs (
  display_id TEXT PRIMARY KEY, test_case_id TEXT NOT NULL, attempt INTEGER NOT NULL, status TEXT NOT NULL,
  request_json TEXT NOT NULL, result_json TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, status TEXT NOT NULL,
  owner TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT, error TEXT, heartbeat TEXT);
CREATE TABLE IF NOT EXISTS sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, started_at TEXT NOT NULL,
  started_by TEXT NOT NULL, ended_at TEXT, ended_by TEXT, end_status TEXT, summary_json TEXT);
CREATE TABLE IF NOT EXISTS activity (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, session_id INTEGER NOT NULL,
  agent TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, details_json TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS artifacts_no_update BEFORE UPDATE ON artifacts BEGIN SELECT RAISE(ABORT, 'artifacts are immutable'); END;
CREATE TRIGGER IF NOT EXISTS artifacts_no_delete BEFORE DELETE ON artifacts BEGIN SELECT RAISE(ABORT, 'artifacts are immutable'); END;
CREATE TRIGGER IF NOT EXISTS approvals_no_update BEFORE UPDATE ON approvals BEGIN SELECT RAISE(ABORT, 'approvals are immutable'); END;
CREATE TRIGGER IF NOT EXISTS approvals_no_delete BEFORE DELETE ON approvals BEGIN SELECT RAISE(ABORT, 'approvals are immutable'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._local = threading.local()

    # ------------------------------------------------------------------ connections / transactions
    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, isolation_level=None, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        outer = getattr(self._local, "conn", None)
        if outer is not None:           # nested: join the outer transaction
            yield outer
            return
        conn = self._open()
        conn.execute("BEGIN IMMEDIATE")
        self._local.conn = conn
        try:
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            self._local.conn = None
            conn.close()

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        outer = getattr(self._local, "conn", None)
        if outer is not None:
            yield outer
            return
        conn = self._open()
        try:
            yield conn
        finally:
            conn.close()

    def init(self) -> None:
        with self.tx() as c:
            for stmt in _DDL.split(";\n"):
                if stmt.strip():
                    c.execute(stmt)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(jobs)").fetchall()}
            if "heartbeat" not in cols:                 # migration for databases created before the job heartbeat existed
                c.execute("ALTER TABLE jobs ADD COLUMN heartbeat TEXT")
            c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
            state = m.WorkflowState()
            c.execute("INSERT OR IGNORE INTO workflow(id, status, state_json, updated_at) VALUES (1, ?, ?, ?)",
                      (state.status.value, state.model_dump_json(), now_iso()))
            if not c.execute("SELECT 1 FROM sessions WHERE ended_at IS NULL").fetchone():
                n = c.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"]
                c.execute("INSERT INTO sessions(name, started_at, started_by) VALUES (?, ?, 'system')", (f"Session {n + 1}", now_iso()))

    def schema_version(self) -> int:
        with self._read() as c:
            row = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        return int(row["value"]) if row else 0

    # ------------------------------------------------------------------ ids
    def next_id(self, prefix: str) -> str:
        with self.tx() as c:
            c.execute("INSERT OR IGNORE INTO counters(prefix, value) VALUES (?, 0)", (prefix,))
            c.execute("UPDATE counters SET value = value + 1 WHERE prefix = ?", (prefix,))
            value = c.execute("SELECT value FROM counters WHERE prefix = ?", (prefix,)).fetchone()["value"]
        return f"{prefix}-{value:03d}"

    # ------------------------------------------------------------------ key/value (project config, requirement draft)
    def get_json(self, key: str, default: Any = None) -> Any:
        with self._read() as c:
            row = c.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_json(self, key: str, value: Any) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO kv(key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET "
                      "value = excluded.value, updated_at = excluded.updated_at", (key, json.dumps(value), now_iso()))

    # ------------------------------------------------------------------ artifacts
    def save_artifact(self, atype: ArtifactType, model: BaseModel, *, display_id: str | None = None,
                      created_by: str = "system") -> m.ArtifactRef:
        """Create the next immutable version of an artifact (new lineage if display_id is None)."""
        with self.tx() as c:
            did = display_id
            if did is None:
                did = self.next_id(PREFIX[atype])
                version = 1
            else:
                row = c.execute("SELECT MAX(version) AS v, type FROM artifacts WHERE display_id = ?", (did,)).fetchone()
                if row["v"] is None:
                    version = 1
                else:
                    if row["type"] != atype.value:
                        raise StoreError(f"{did} is a {row['type']}, not {atype.value}")
                    version = row["v"] + 1
            update: dict[str, Any] = {}
            names = set(type(model).model_fields) if hasattr(type(model), "model_fields") else set(model.model_dump())
            idf = ID_FIELD.get(atype, "artifact_id")
            if idf in names:
                update[idf] = did
            if "version" in names:
                update["version"] = version
            payload = model.model_copy(update=update) if update else model
            content = payload.model_dump(mode="json")
            digest = content_hash(content)
            c.execute("INSERT INTO artifacts(uid, display_id, type, version, content_json, content_hash, created_at, created_by) "
                      "VALUES (?,?,?,?,?,?,?,?)",
                      (uuid.uuid4().hex, did, atype.value, version, canonical_json(content), digest, now_iso(), created_by))
        self.activity("ARTIFACT", created_by, f"{did} v{version} saved", type=atype.value, id=did, version=version)
        return m.ArtifactRef(artifact_id=did, version=version, content_hash=digest)

    def _record(self, row: sqlite3.Row) -> ArtifactRecord:
        return ArtifactRecord(row["uid"], row["display_id"], ArtifactType(row["type"]), row["version"],
                              json.loads(row["content_json"]), row["content_hash"], row["created_at"], row["created_by"])

    def get_artifact(self, display_id: str, version: int | None = None) -> ArtifactRecord | None:
        with self._read() as c:
            if version is None:
                row = c.execute("SELECT * FROM artifacts WHERE display_id = ? ORDER BY version DESC LIMIT 1", (display_id,)).fetchone()
            else:
                row = c.execute("SELECT * FROM artifacts WHERE display_id = ? AND version = ?", (display_id, version)).fetchone()
        return self._record(row) if row else None

    def load(self, ref: m.ArtifactRef):
        rec = self.get_artifact(ref.artifact_id, ref.version)
        if rec is None:
            raise StoreError(f"artifact {ref.artifact_id} v{ref.version} not found")
        return rec.model()

    def list_artifacts(self, atype: ArtifactType | None = None) -> list[ArtifactRecord]:
        with self._read() as c:
            if atype:
                rows = c.execute("SELECT * FROM artifacts WHERE type = ? ORDER BY length(display_id), display_id, version", (atype.value,)).fetchall()
            else:
                rows = c.execute("SELECT * FROM artifacts ORDER BY created_at, length(display_id), display_id, version").fetchall()
        return [self._record(r) for r in rows]

    def artifact_versions(self, display_id: str) -> list[int]:
        """Version numbers only, newest first: the dashboard asks for them on every refresh, so no content is loaded."""
        with self._read() as c:
            return [r["version"] for r in c.execute("SELECT version FROM artifacts WHERE display_id = ? ORDER BY version DESC", (display_id,)).fetchall()]

    def verify_artifact_hash(self, display_id: str, version: int) -> bool:
        rec = self.get_artifact(display_id, version)
        return bool(rec) and content_hash(rec.content) == rec.content_hash

    # ------------------------------------------------------------------ approvals
    def record_approval(self, gate: Gate, ref: m.ArtifactRef, decision: Decision, reviewer: str,
                        comments: str = "") -> tuple[m.ApprovalRecord, bool]:
        """Idempotent: a second click for the same (gate, artifact, version) returns the stored record, created=False."""
        with self.tx() as c:
            rec = self.get_artifact(ref.artifact_id, ref.version)
            if rec is None or rec.content_hash != ref.content_hash or content_hash(rec.content) != rec.content_hash:
                raise StaleApprovalError(f"{ref.artifact_id} v{ref.version} does not match the stored version/hash")
            existing = c.execute("SELECT * FROM approvals WHERE gate = ? AND artifact_id = ? AND artifact_version = ?",
                                 (gate.value, ref.artifact_id, ref.version)).fetchone()
            if existing:
                return self._approval(existing), False
            display = self.next_id("APR")
            c.execute("INSERT INTO approvals(uid, display_id, gate, artifact_id, artifact_version, artifact_hash, decision, "
                      "reviewer, comments, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (uuid.uuid4().hex, display, gate.value, ref.artifact_id, ref.version, ref.content_hash,
                       decision.value, reviewer, comments, now_iso()))
            row = c.execute("SELECT * FROM approvals WHERE display_id = ?", (display,)).fetchone()
        return self._approval(row), True

    @staticmethod
    def _approval(row: sqlite3.Row) -> m.ApprovalRecord:
        return m.ApprovalRecord(approval_id=row["display_id"], gate=Gate(row["gate"]), artifact_id=row["artifact_id"],
                                artifact_version=row["artifact_version"], artifact_hash=row["artifact_hash"],
                                decision=Decision(row["decision"]), reviewer=row["reviewer"], comments=row["comments"],
                                timestamp=row["created_at"])

    def get_approval(self, gate: Gate, artifact_id: str, version: int) -> m.ApprovalRecord | None:
        with self._read() as c:
            row = c.execute("SELECT * FROM approvals WHERE gate = ? AND artifact_id = ? AND artifact_version = ?",
                            (gate.value, artifact_id, version)).fetchone()
        return self._approval(row) if row else None

    def list_approvals(self) -> list[m.ApprovalRecord]:
        with self._read() as c:
            rows = c.execute("SELECT * FROM approvals ORDER BY created_at, length(display_id), display_id").fetchall()
        return [self._approval(r) for r in rows]

    def is_approved(self, gate: Gate, ref: m.ArtifactRef) -> bool:
        a = self.get_approval(gate, ref.artifact_id, ref.version)
        return bool(a and a.decision == Decision.APPROVED and a.artifact_hash == ref.content_hash)

    # ------------------------------------------------------------------ traceability links
    def add_links(self, links: list[m.TraceabilityLink]) -> None:
        with self.tx() as c:
            for l in links:
                c.execute("INSERT OR IGNORE INTO links(src_id, src_type, tgt_id, tgt_type, link_type, src_version, tgt_version) "
                          "VALUES (?,?,?,?,?,?,?)", (l.source_artifact_id, l.source_artifact_type, l.target_artifact_id,
                                                     l.target_artifact_type, l.link_type.value, l.source_version or 0, l.target_version or 0))

    def list_links(self, source_id: str | None = None, target_id: str | None = None, link_type: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM links WHERE 1=1", []
        for col, val in (("src_id", source_id), ("tgt_id", target_id), ("link_type", link_type)):
            if val:
                q += f" AND {col} = ?"
                args.append(val)
        with self._read() as c:
            return [dict(r) for r in c.execute(q + " ORDER BY id", args).fetchall()]

    # ------------------------------------------------------------------ audit
    def audit(self, event_type: str, *, actor: str = "system", gate: str = "", details: dict | None = None) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO audit(ts, event_type, actor, gate, details_json) VALUES (?,?,?,?,?)",
                      (now_iso(), event_type, actor, gate, json.dumps(details or {}, default=str)))

    def audit_events(self, limit: int = 200) -> list[dict]:
        """Newest first. limit=-1 returns the complete log."""
        with self._read() as c:
            rows = c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{"id": r["id"], "ts": r["ts"], "event": r["event_type"], "actor": r["actor"], "gate": r["gate"],
                 "details": json.loads(r["details_json"])} for r in rows]

    # ------------------------------------------------------------------ live activity (drives the dashboard studio)
    def activity(self, kind: str, agent: str = "", text: str = "", **details: Any) -> None:
        """Record what an agent/desk is doing right now ("who is doing what"), for the live studio on the dashboard.
        Unlike the audit log this is presentation data: best effort, so a failure here never breaks the workflow."""
        try:
            with self.tx() as c:
                row = c.execute("SELECT id FROM sessions WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()
                c.execute("INSERT INTO activity(ts, session_id, agent, kind, text, details_json) VALUES (?,?,?,?,?,?)",
                          (now_iso(), row["id"] if row else 0, agent, kind, text[:300], json.dumps(details, default=str)[:4000]))
        except sqlite3.Error:
            pass

    def activity_events(self, limit: int = 60, session_id: int | None = None) -> list[dict]:
        """The latest `limit` activity events of a session (default: the open one), oldest first."""
        with self._read() as c:
            if session_id is None:
                row = c.execute("SELECT id FROM sessions WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()
                session_id = row["id"] if row else 0
            rows = c.execute("SELECT * FROM activity WHERE session_id = ? ORDER BY id DESC LIMIT ?", (session_id, limit)).fetchall()
        return [{"id": r["id"], "ts": r["ts"], "agent": r["agent"], "kind": r["kind"], "text": r["text"],
                 "details": json.loads(r["details_json"])} for r in reversed(rows)]

    # ------------------------------------------------------------------ workflow
    def get_workflow(self) -> m.WorkflowState:
        with self._read() as c:
            row = c.execute("SELECT state_json FROM workflow WHERE id = 1").fetchone()
        return m.WorkflowState.model_validate(json.loads(row["state_json"])) if row else m.WorkflowState()

    def set_workflow(self, state: m.WorkflowState) -> m.WorkflowState:
        state = state.model_copy(update={"updated_at": now_iso()})
        with self.tx() as c:
            c.execute("UPDATE workflow SET status = ?, state_json = ?, updated_at = ? WHERE id = 1",
                      (state.status.value, state.model_dump_json(), state.updated_at))
        return state

    # ------------------------------------------------------------------ clarifications
    def add_clarification(self, baseline: m.ArtifactRef, review_number: int, request_text: str) -> int:
        with self.tx() as c:
            cur = c.execute("INSERT INTO clarifications(baseline_id, baseline_version, review_number, request_text, status, created_at) "
                            "VALUES (?,?,?,?, 'OPEN', ?)", (baseline.artifact_id, baseline.version, review_number, request_text, now_iso()))
            return int(cur.lastrowid)

    def answer_clarification(self, clar_id: int, response_text: str) -> bool:
        with self.tx() as c:
            cur = c.execute("UPDATE clarifications SET response_text = ?, status = 'ANSWERED', answered_at = ? "
                            "WHERE id = ? AND status = 'OPEN'", (response_text, now_iso(), clar_id))
            return cur.rowcount == 1

    def list_clarifications(self, baseline_id: str | None = None) -> list[dict]:
        with self._read() as c:
            if baseline_id:
                rows = c.execute("SELECT * FROM clarifications WHERE baseline_id = ? ORDER BY id", (baseline_id,)).fetchall()
            else:
                rows = c.execute("SELECT * FROM clarifications ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ test results / repairs
    def save_results(self, run_id: str, results: list[m.TestExecutionResult]) -> None:
        with self.tx() as c:
            for r in results:
                c.execute("INSERT OR REPLACE INTO test_results(run_id, test_case_id, script_id, status, health, duration, attempt, "
                          "error_summary, evidence_json, started_at, finished_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                          (run_id, r.test_case_id, r.automation_script_id, r.status.value, r.execution_health.value, r.duration,
                           r.attempt, r.error_summary, json.dumps(r.evidence_paths), r.started_at, r.finished_at))

    def results_for_test_case(self, test_case_id: str) -> list[dict]:
        with self._read() as c:
            rows = c.execute("SELECT * FROM test_results WHERE test_case_id = ? ORDER BY length(run_id), run_id", (test_case_id,)).fetchall()
        return [dict(r) for r in rows]

    def save_repair(self, request: m.RepairRequest, result: m.AutomationRepairResult | None = None) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO repairs(display_id, test_case_id, attempt, status, request_json, result_json, created_at) "
                      "VALUES (?,?,?,?,?,?,?) ON CONFLICT(display_id) DO UPDATE SET status = excluded.status, "
                      "result_json = excluded.result_json",
                      (request.repair_request_id, request.test_case_id, request.attempt_number,
                       result.status.value if result else "OPEN", request.model_dump_json(),
                       result.model_dump_json() if result else None, now_iso()))

    def list_repairs(self, test_case_id: str | None = None) -> list[dict]:
        with self._read() as c:
            if test_case_id:
                rows = c.execute("SELECT * FROM repairs WHERE test_case_id = ? ORDER BY length(display_id), display_id", (test_case_id,)).fetchall()
            else:
                rows = c.execute("SELECT * FROM repairs ORDER BY length(display_id), display_id").fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ background jobs (long operations)
    def start_job(self, kind: str) -> int | None:
        """Returns a job id, or None if a job is still running in THIS or ANOTHER live process (CLI + Streamlit share the DB).
        A job of another process is only treated as dead when its heartbeat is stale (that process was killed/restarted)."""
        with self.tx() as c:
            c.execute("UPDATE jobs SET status='FAILED', error='interrupted (its process stopped)', finished_at=? "
                      "WHERE status='RUNNING' AND owner <> ? AND (heartbeat IS NULL OR heartbeat < ?)",
                      (now_iso(), BOOT_TOKEN, _iso_ago(JOB_STALE_SECONDS)))
            if c.execute("SELECT 1 FROM jobs WHERE status='RUNNING'").fetchone():
                return None
            cur = c.execute("INSERT INTO jobs(kind, status, owner, started_at, heartbeat) VALUES (?, 'RUNNING', ?, ?, ?)",
                            (kind, BOOT_TOKEN, now_iso(), now_iso()))
            return int(cur.lastrowid)

    def heartbeat_job(self, job_id: int) -> None:
        with self.tx() as c:
            c.execute("UPDATE jobs SET heartbeat = ? WHERE id = ? AND status = 'RUNNING'", (now_iso(), job_id))

    def finish_job(self, job_id: int, status: str, error: str = "") -> None:
        with self.tx() as c:
            c.execute("UPDATE jobs SET status = ?, error = ?, finished_at = ? WHERE id = ?", (status, error[:2000], now_iso(), job_id))

    def running_job(self) -> dict | None:
        """A RUNNING job of this process, or of another process whose heartbeat is fresh."""
        with self._read() as c:
            row = c.execute("SELECT * FROM jobs WHERE status='RUNNING' AND (owner = ? OR heartbeat >= ?) ORDER BY id DESC LIMIT 1",
                            (BOOT_TOKEN, _iso_ago(JOB_STALE_SECONDS))).fetchone()
        return dict(row) if row else None

    def last_job(self) -> dict | None:
        with self._read() as c:
            row = c.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    # ------------------------------------------------------------------ testing sessions
    def current_session(self) -> dict:
        with self._read() as c:
            row = c.execute("SELECT * FROM sessions WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else {"id": 0, "name": "Session", "started_at": "", "started_by": ""}

    def list_sessions(self) -> list[dict]:
        with self._read() as c:
            rows = c.execute("SELECT * FROM sessions ORDER BY id DESC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["summary"] = json.loads(d.pop("summary_json") or "{}")
            out.append(d)
        return out

    def end_session_and_start_new(self, actor: str, name: str = "", summary: dict | None = None) -> dict:
        """Close the open session (recording how it ended) and open a new one with a fresh workflow. Artifacts, approvals and the
        audit log are immutable and stay stored; only the *active* workflow pointer is reset."""
        with self.tx() as c:
            old = self.current_session()
            st = self.get_workflow()
            if old.get("id"):
                c.execute("UPDATE sessions SET ended_at = ?, ended_by = ?, end_status = ?, summary_json = ? WHERE id = ?",
                          (now_iso(), actor, st.status.value, json.dumps(summary or {}, default=str), old["id"]))
            n = c.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"]
            c.execute("INSERT INTO sessions(name, started_at, started_by) VALUES (?, ?, ?)", (name.strip() or f"Session {n + 1}", now_iso(), actor))
            fresh = m.WorkflowState(message="New testing session: add requirements and confirm a baseline.")
            self.set_workflow(fresh)
            return self.current_session()

    def wipe(self) -> None:
        """Delete the whole database (including the immutable tables) and create an empty one. Caller ensures nothing is running."""
        if getattr(self._local, "conn", None) is not None:
            raise StoreError("cannot wipe the database inside a transaction")
        for suffix in ("", "-wal", "-shm", "-journal"):
            f = Path(str(self.path) + suffix)
            if f.exists():
                f.unlink()
        self.init()

    # ------------------------------------------------------------------ backup / export
    def backup(self, dest: str | Path) -> Path:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        src = self._open()
        try:
            dst = sqlite3.connect(dest)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        return dest

    def export_json(self) -> dict:
        out: dict[str, Any] = {"schema_version": self.schema_version(), "artifacts": [], "approvals": [], "audit": [],
                               "links": self.list_links(), "clarifications": self.list_clarifications(),
                               "repairs": self.list_repairs(), "sessions": self.list_sessions(),
                               "workflow": self.get_workflow().model_dump(mode="json")}
        for a in self.list_artifacts():
            out["artifacts"].append({"id": a.display_id, "type": a.type.value, "version": a.version, "hash": a.content_hash,
                                     "created_at": a.created_at, "content": a.content})
        out["approvals"] = [a.model_dump(mode="json") for a in self.list_approvals()]
        out["audit"] = self.audit_events(-1)
        return out
