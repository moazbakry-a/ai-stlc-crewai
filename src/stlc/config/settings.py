"""Plain environment/.env configuration layer (no extra dependency). Secrets are never persisted or logged."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

SPEC_MAX_REPAIR_CYCLES = 2
SPEC_MAX_FLAKY_RERUNS = 2
SPEC_MAX_REFINEMENTS = 1           # one AI refinement cycle after a rejection
SPEC_MAX_CLARIFICATION_CYCLES = 1  # one human clarification cycle per baseline
ALLOWED_ENV_LABELS = ("DEV", "TEST", "STAGING", "QA", "LOCAL")


def parse_dotenv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            val = val[1:-1]                          # quoted: keep everything inside (passwords may contain ' #')
        else:
            val = val.split(" #")[0].strip()         # unquoted: strip a trailing inline comment
        out[key.strip().removeprefix("export ").strip()] = val
    return out


def _int(env: dict[str, str], key: str, default: int, lo: int = 0, hi: int | None = None) -> int:
    try:
        v = int(env.get(key, default))
    except (TypeError, ValueError):
        v = default
    v = max(lo, v)
    return min(v, hi) if hi is not None else v


@dataclass
class Settings:
    llm_provider: str = ""
    llm_model: str = ""
    llm_api_key: str = field(default="", repr=False)
    llm_base_url: str = ""
    llm_temperature: float = 0.2
    llm_max_rpm: int = 10
    llm_timeout_seconds: int = 120
    data_dir: Path = Path("./data")
    db_path: Path = Path("./data/stlc.sqlite3")
    web_base_url: str = ""
    api_base_url: str = ""
    env_label: str = "STAGING"
    auth_env_vars: list[str] = field(default_factory=list)
    runner_timeout_seconds: int = 900
    max_repair_cycles: int = SPEC_MAX_REPAIR_CYCLES
    flaky_verification_reruns: int = SPEC_MAX_FLAKY_RERUNS
    dotenv: dict[str, str] = field(default_factory=dict, repr=False)   # raw .env entries (credential VALUES stay in memory only)

    @property
    def artifacts_dir(self) -> Path:
        return self.data_dir / "artifacts"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @classmethod
    def load(cls, env_file: str | Path | None = ".env", environ: dict[str, str] | None = None) -> "Settings":
        env: dict[str, str] = {}
        if env_file:
            env.update(parse_dotenv(Path(env_file)))
        env.update(environ if environ is not None else os.environ)   # real env wins over .env
        dotenv = parse_dotenv(Path(env_file)) if env_file else {}
        data_dir = Path(env.get("STLC_DATA_DIR", "./data")).resolve()   # absolute: subprocesses run in other folders
        try:
            temp = float(env.get("LLM_TEMPERATURE", "0.2"))
        except ValueError:
            temp = 0.2
        names = [n.strip() for n in env.get("STLC_AUTH_ENV_VARS", "").split(",") if n.strip()]
        return cls(
            llm_provider=env.get("LLM_PROVIDER", "").strip(),
            llm_model=env.get("LLM_MODEL", "").strip(),
            llm_api_key=env.get("LLM_API_KEY", "").strip(),
            llm_base_url=env.get("LLM_BASE_URL", "").strip(),
            llm_temperature=temp,
            llm_max_rpm=_int(env, "LLM_MAX_RPM", 10, 1),
            llm_timeout_seconds=_int(env, "LLM_TIMEOUT_SECONDS", 120, 10),
            data_dir=data_dir,
            db_path=Path(env.get("STLC_DB_PATH", str(data_dir / "stlc.sqlite3"))).resolve(),
            web_base_url=env.get("STLC_WEB_BASE_URL", "").strip(),
            api_base_url=env.get("STLC_API_BASE_URL", "").strip(),
            env_label=env.get("STLC_ENV_LABEL", "STAGING").strip().upper() or "STAGING",
            auth_env_vars=names,
            runner_timeout_seconds=_int(env, "STLC_RUNNER_TIMEOUT_SECONDS", 900, 30),
            max_repair_cycles=_int(env, "STLC_MAX_REPAIR_CYCLES", SPEC_MAX_REPAIR_CYCLES, 0, SPEC_MAX_REPAIR_CYCLES),
            flaky_verification_reruns=_int(env, "STLC_FLAKY_VERIFICATION_RERUNS", SPEC_MAX_FLAKY_RERUNS, 0, SPEC_MAX_FLAKY_RERUNS),
            dotenv=dotenv,
        )

    def credential(self, name: str) -> str:
        """Value of a credential variable: the real environment wins, then the .env file (so .env works without `export`)."""
        return os.environ.get(name) or self.dotenv.get(name, "")

    def secret_values(self) -> list[str]:
        """Values that must never appear in logs/reports/prompts (used by the redactor)."""
        vals = [self.llm_api_key] + [self.credential(n) for n in (*self.auth_env_vars, "STLC_TEST_USERNAME", "STLC_TEST_PASSWORD")]
        return [v for v in vals if v and len(v) >= 4]

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.uploads_dir, self.logs_dir, self.artifacts_dir):
            d.mkdir(parents=True, exist_ok=True)
        for sub in ("requirements", "test_plans", "test_design", "automation", "execution", "reports"):
            (self.artifacts_dir / sub).mkdir(parents=True, exist_ok=True)
