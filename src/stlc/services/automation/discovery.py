"""Optional UI discovery: real ARIA snapshots of the user's own target so the Automation Engineer copies real labels instead of guessing.

Opt-in (Settings checkbox). Runs our own trusted worker (discovery_worker.py, the single browser host also used by the interactive
browser tools) in a subprocess with a minimal environment; output is redacted and saved.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

from ...config.settings import Settings
from ...domain import models as m
from ..redaction import redact

WORKER = str(Path(__file__).with_name("discovery_worker.py"))   # run by path: needs only the standard library + Playwright
MAX_CHARS = 14000
_BASE_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "PLAYWRIGHT_BROWSERS_PATH", "SYSTEMROOT", "TEMP", "TMP")


def discovery_allowed(cfg: m.ProjectConfig) -> bool:
    """Browser access to the target needs the opt-in AND both authorisation confirmations AND a web URL."""
    return bool(cfg.allow_ui_discovery and cfg.web_base_url and cfg.authorized_to_test and cfg.non_production_confirmed)


def worker_env(settings: Settings) -> dict[str, str]:
    """Minimal environment for the browser worker: no LLM key, no other secrets; only the test account it logs in with."""
    env = {k: os.environ[k] for k in _BASE_ENV if k in os.environ}
    env["STLC_DISC_USER"] = settings.credential("STLC_TEST_USERNAME")
    env["STLC_DISC_PASS"] = settings.credential("STLC_TEST_PASSWORD")
    return env


def target_hosts(cfg: m.ProjectConfig) -> list[str]:
    return sorted({h for h in (urlparse(cfg.web_base_url).hostname, urlparse(cfg.api_base_url).hostname) if h})


def run_discovery(cfg: m.ProjectConfig, settings: Settings, command: list[str] | None = None, timeout: int = 120) -> tuple[str, str]:
    """-> (text for the prompt, error message). Returns ('', '') when discovery is switched off or not authorised."""
    if not discovery_allowed(cfg):
        return "", ""
    env = worker_env(settings)
    secrets = settings.secret_values() + [env["STLC_DISC_USER"], env["STLC_DISC_PASS"]]
    try:
        proc = subprocess.run(command or [sys.executable, WORKER],
                              input=json.dumps({"base_url": cfg.web_base_url, "hosts": target_hosts(cfg), "max_pages": 6}),
                              capture_output=True, text=True, timeout=timeout, env=env, shell=False, check=False)
        data = json.loads((proc.stdout.strip().splitlines() or ["{}"])[-1])
    except subprocess.TimeoutExpired:
        return "", "UI discovery timed out."
    except (OSError, ValueError) as e:
        return "", f"UI discovery failed: {e}"
    if not isinstance(data, dict):
        return "", "UI discovery returned unexpected output."
    pages = [p for p in data.get("pages", []) if isinstance(p, dict)]
    text = "\n\n".join(f"### {p.get('label', 'page')} - {p.get('url', '')} (title: {p.get('title', '')})\n{p.get('snapshot', '')}" for p in pages)
    text = redact(text, secrets)[:MAX_CHARS]
    if text:
        folder = settings.artifacts_dir / "automation" / "discovery"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (time.strftime("%Y%m%dT%H%M%S") + ".txt")).write_text(text, encoding="utf-8")
    return text, redact(str(data.get("error", "") or ""), secrets)
