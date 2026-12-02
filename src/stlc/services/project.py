"""Single local project configuration (targets + authorisation). Holds env-var NAMES only, never secret values."""
from __future__ import annotations

from urllib.parse import urlparse

from ..config.settings import ALLOWED_ENV_LABELS, Settings
from ..database.store import Store
from ..domain import models as m

KEY = "project_config"


def _valid_url(url: str) -> bool:
    p = urlparse(url)
    return p.scheme in ("http", "https") and bool(p.hostname)


class ProjectService:
    def __init__(self, store: Store, settings: Settings):
        self.store, self.settings = store, settings

    def get(self) -> m.ProjectConfig:
        raw = self.store.get_json(KEY)
        if raw:
            return m.ProjectConfig.model_validate(raw)
        return m.ProjectConfig(web_base_url=self.settings.web_base_url, api_base_url=self.settings.api_base_url, env_label=self.settings.env_label,
                               auth_env_var_names=list(self.settings.auth_env_vars))

    def problems(self, cfg: m.ProjectConfig) -> list[str]:
        out = []
        if not (cfg.web_base_url or cfg.api_base_url):
            out.append("Configure at least one target base URL (web and/or API).")
        for label, url in (("Web", cfg.web_base_url), ("API", cfg.api_base_url)):
            if url and not _valid_url(url):
                out.append(f"{label} base URL must start with http:// or https:// and include a host.")
        if cfg.env_label.upper() not in ALLOWED_ENV_LABELS:
            out.append(f"Environment label must be one of {', '.join(ALLOWED_ENV_LABELS)}. Production execution is not supported.")
        if not cfg.authorized_to_test:
            out.append("Confirm that you own or are authorised to test the target.")
        if not cfg.non_production_confirmed:
            out.append("Confirm that the target is a development/test/staging environment.")
        return out

    def save(self, cfg: m.ProjectConfig) -> list[str]:
        """Always saves (so the user can fix it later); returns the list of remaining problems."""
        cfg = cfg.model_copy(update={"env_label": cfg.env_label.strip().upper(), "web_base_url": cfg.web_base_url.strip().rstrip("/"),
                                     "api_base_url": cfg.api_base_url.strip().rstrip("/")})
        self.store.set_json(KEY, cfg.model_dump(mode="json"))
        self.store.audit("PROJECT_CONFIG_SAVED", details={"env_label": cfg.env_label, "web": cfg.web_base_url, "api": cfg.api_base_url,
                                                         "authorised": cfg.authorized_to_test, "non_production": cfg.non_production_confirmed})
        return self.problems(cfg)
