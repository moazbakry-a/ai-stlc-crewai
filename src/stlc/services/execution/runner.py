"""Restricted pytest runner. Fixed, allow-listed command; no shell; timeout; minimal environment; redacted output.

NOT a hardened sandbox: generated code is untrusted and runs as your user in a subprocess (see docs/architecture.md, 'Safety model and known limitations').
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from ...config.settings import ALLOWED_ENV_LABELS, Settings
from ...domain import models as m
from ..automation.workspace import Workspace
from ..redaction import redact

NODE_RE = re.compile(r"^tests/[A-Za-z0-9_\-/]*test_[A-Za-z0-9_\-]+\.py::test_[A-Za-z0-9_]+$")


class RunnerError(Exception):
    pass


@dataclass
class RawResult:
    file: str
    function: str
    outcome: str                   # passed | failed | error | skipped
    duration: float = 0.0
    err_type: str = ""
    message: str = ""
    trace: str = ""
    system_out: str = ""
    started_at: str = ""


@dataclass
class RunnerResult:
    exit_code: int | None
    timed_out: bool
    stdout: str
    stderr: str
    run_dir: Path
    junit_path: Path
    results: list[RawResult] = field(default_factory=list)
    started_at: str = ""
    finished_at: str = ""
    command_summary: str = ""
    evidence_files: list[str] = field(default_factory=list)


def parse_junit(path: Path) -> list[RawResult]:
    if not path.is_file():
        return []
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return []
    out: list[RawResult] = []
    for tc in root.iter("testcase"):
        classname, name = tc.get("classname", ""), re.sub(r"\[.*\]$", "", tc.get("name", ""))
        file = classname.replace(".", "/") + ".py" if classname else ""
        res = RawResult(file=file, function=name, outcome="passed", duration=float(tc.get("time", "0") or 0))
        # First match wins, in this order: a call-phase <failure> (assertion) is the primary verdict; a teardown <error>
        # recorded on the same test is appended as context and must not turn a real assertion failure into a "script error".
        found = [(outcome, el) for tag, outcome in (("failure", "failed"), ("error", "error"), ("skipped", "skipped"))
                 if (el := tc.find(tag)) is not None]
        if found:
            outcome, el = found[0]
            res.outcome, res.err_type = outcome, el.get("type", "") or ""
            res.message, res.trace = el.get("message", "") or "", (el.text or "")
            for _, extra in found[1:]:
                if extra.tag == "error":
                    res.trace += "\n\n[additional error during setup/teardown] " + (extra.get("message", "") or "")
        so = tc.find("system-out")
        res.system_out = (so.text or "") if so is not None else ""
        out.append(res)
    return out


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill pytest AND the browsers it started. POSIX: the whole process group. Windows: taskkill /T (no killpg/SIGKILL there)."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    if proc.poll() is None:
        proc.kill()


class RestrictedRunner:
    def __init__(self, settings: Settings, command_prefix: list[str] | None = None):
        self.settings = settings
        self.command_prefix = command_prefix or [sys.executable, "-m", "pytest"]   # tests may inject a fake; the LLM cannot

    # -------------------------------------------------------------- guards
    def check_authorised(self, cfg: m.ProjectConfig) -> None:
        if not (cfg.authorized_to_test and cfg.non_production_confirmed):
            raise RunnerError("Execution refused: the user has not confirmed authorisation and a non-production target.")
        if cfg.env_label.upper() not in ALLOWED_ENV_LABELS:
            raise RunnerError(f"Execution refused: environment label '{cfg.env_label}' is not an allowed non-production label.")
        if not (cfg.web_base_url or cfg.api_base_url):
            raise RunnerError("Execution refused: no target base URL is configured.")

    def build_env(self, cfg: m.ProjectConfig, pkg: m.AutomationPackage, run_dir: Path | None = None) -> dict[str, str]:
        env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "PLAYWRIGHT_BROWSERS_PATH", "SYSTEMROOT", "TEMP", "TMP")
               if k in os.environ}
        env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1", "STLC_ENV_LABEL": cfg.env_label,
                    "STLC_WEB_BASE_URL": cfg.web_base_url, "STLC_API_BASE_URL": cfg.api_base_url,
                    "STLC_ALLOWED_HOSTS": ",".join(h for h in (urlparse(cfg.web_base_url).hostname, urlparse(cfg.api_base_url).hostname) if h),
                    "STLC_BLOCK_EXTERNAL": os.environ.get("STLC_BLOCK_EXTERNAL", "0"),
                    "STLC_ACTION_TIMEOUT_MS": os.environ.get("STLC_ACTION_TIMEOUT_MS", "10000")})
        if self.settings.credential("STLC_LOGIN_PATH"):
            env["STLC_LOGIN_PATH"] = self.settings.credential("STLC_LOGIN_PATH")
        if run_dir is not None:
            env["STLC_EVIDENCE_DIR"] = str(Path(run_dir).resolve() / "evidence")
        # the test account used by the app-owned `logged_in_page` fixture is always passed (same names the browser inspection uses)
        for name in sorted(set(self.settings.auth_env_vars) | set(cfg.auth_env_var_names) | {"STLC_TEST_USERNAME", "STLC_TEST_PASSWORD"}):   # only the configured credential NAMES are passed through
            value = self.settings.credential(name)                                            # real environment first, then .env
            if value:
                env[name] = value
        return env

    def build_command(self, run_dir: Path, node_ids: list[str], cfg: m.ProjectConfig, use_playwright: bool) -> list[str]:
        for n in node_ids:
            if not NODE_RE.match(n):
                raise RunnerError(f"Refusing to run non-allow-listed test id: {n!r}")
        cmd = [*self.command_prefix, "-p", "no:cacheprovider", "-c", "pytest.ini", f"--junitxml={run_dir / 'junit.xml'}",
               "-o", "junit_family=xunit2", "-rA", "--tb=short", "--color=no"]
        if use_playwright:
            if cfg.web_base_url:
                cmd.append(f"--base-url={cfg.web_base_url}")
            cmd += ["--screenshot=only-on-failure", "--tracing=retain-on-failure", f"--output={run_dir / 'evidence'}"]
        return [*cmd, *node_ids]

    # -------------------------------------------------------------- run
    def run(self, pkg_ws: Workspace, pkg: m.AutomationPackage, node_ids: list[str], run_dir: Path, cfg: m.ProjectConfig) -> RunnerResult:
        self.check_authorised(cfg)
        run_dir = Path(run_dir).resolve()      # the subprocess runs in another folder: every path handed to it must be absolute
        known = {f"{r.file_path}::{fn.test_function}" for r in pkg.records for fn in r.functions}
        unknown = [n for n in node_ids if n not in known]
        if unknown:
            raise RunnerError(f"Refusing to run tests that are not part of the approved package: {unknown}")
        run_dir.mkdir(parents=True, exist_ok=False)
        work = pkg_ws.copy_to(run_dir / "workspace")        # run from a private copy; the approved package stays pristine
        use_pw = any(r.framework.value == "PLAYWRIGHT" for r in pkg.records)
        cmd = self.build_command(run_dir, node_ids, cfg, use_pw)
        secrets = self.settings.secret_values() + [self.settings.credential(n) for n in cfg.auth_env_var_names]
        started = time.time()
        started_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(started))
        timed_out = False
        popen_kw: dict = {"start_new_session": True} if os.name != "nt" else {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
        proc = subprocess.Popen(cmd, cwd=work.root, env=self.build_env(cfg, pkg, run_dir), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, shell=False, **popen_kw)   # fixed argv list, never shell=True
        try:
            out, err = proc.communicate(timeout=self.settings.runner_timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(proc)
            out, err = proc.communicate()
        finished_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
        out, err = redact(out or "", secrets), redact(err or "", secrets)
        (run_dir / "stdout.log").write_text(out, encoding="utf-8")
        (run_dir / "stderr.log").write_text(err, encoding="utf-8")
        junit = run_dir / "junit.xml"
        if junit.is_file():
            junit.write_text(redact(junit.read_text(encoding="utf-8", errors="replace"), secrets), encoding="utf-8")
        evidence = sorted(str(p) for p in (run_dir / "evidence").rglob("*") if p.is_file()) if (run_dir / "evidence").exists() else []
        return RunnerResult(exit_code=None if timed_out else proc.returncode, timed_out=timed_out, stdout=out, stderr=err, run_dir=run_dir,
                            junit_path=junit, results=parse_junit(junit), started_at=started_iso, finished_at=finished_iso,
                            command_summary=" ".join(self.command_prefix[-2:]) + f" <{len(node_ids)} allow-listed test ids>",
                            evidence_files=evidence)
