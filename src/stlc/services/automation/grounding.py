"""Facts the Automation Engineer may rely on instead of guessing: the API specification (methods, paths, body fields)."""
from __future__ import annotations

from ...config.settings import Settings  # noqa: F401  (kept for symmetry with discovery)
from ...database.store import Store
from ...domain import models as m


def filter_api_context(text: str, keywords, cap: int = 12000) -> str:
    """Keep the header, then the operations that mention the test cases' keywords first, then the rest, up to `cap` characters."""
    if len(text) <= cap:
        return text
    lines = text.split("\n")
    head = [l for l in lines if not l.startswith("- ")]
    ops = [l for l in lines if l.startswith("- ")]
    kw = {k.lower() for k in keywords if len(k) >= 4}
    hit = [l for l in ops if any(k in l.lower() for k in kw)]
    rest = [l for l in ops if l not in hit]
    out, size = list(head), sum(len(l) + 1 for l in head)
    for line in hit + rest:
        if size + len(line) + 1 > cap:
            break
        out.append(line)
        size += len(line) + 1
    return "\n".join(out)


def api_context_text(store: Store, cfg: m.ProjectConfig, baseline_id: str, baseline_version: int, keywords=(), cap: int = 12000) -> str:
    parts: list[str] = []
    if cfg.api_context:
        parts.append(cfg.api_context)
    rec = store.get_artifact(baseline_id, baseline_version) if baseline_id else None
    if rec is not None:
        summary = rec.model().openapi_summary
        if summary and summary not in parts:
            parts.append(summary)
    return filter_api_context("\n\n".join(parts), keywords, cap)
