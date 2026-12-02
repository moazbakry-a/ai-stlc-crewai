"""File logging for the 'stlc' logger: data/logs/stlc.log (rotating). Tracebacks of unexpected step failures land here."""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler

from .settings import Settings

_MARK = "_stlc_file_handler"


def configure_logging(settings: Settings) -> None:
    """Idempotent. Re-run after the logs folder was deleted (clear data) to attach a fresh file."""
    log = logging.getLogger("stlc")
    log.setLevel(logging.INFO)
    release_log_file()
    try:
        settings.logs_dir.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(settings.logs_dir / "stlc.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    except OSError:
        return                                    # logging must never stop the application
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s %(name)s: %(message)s"))
    setattr(handler, _MARK, True)
    log.addHandler(handler)


def release_log_file() -> None:
    """Close the log file (Windows cannot delete an open file)."""
    log = logging.getLogger("stlc")
    for h in [h for h in log.handlers if getattr(h, _MARK, False)]:
        log.removeHandler(h)
        h.close()
