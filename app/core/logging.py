"""Structured logging configuration with ContextVar job correlation."""
import contextvars
import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.core.config import settings

_log_context: contextvars.ContextVar[Dict[str, Any]] = contextvars.ContextVar(
    "ci_medic_log_context", default={}
)

_STANDARD_RECORD_ATTRS = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys()) | {
    "message",
    "asctime",
}


def bind_log_context(**fields: Any) -> contextvars.Token[Dict[str, Any]]:
    """Attach correlation fields (e.g. repo, sha, run_id) to logs in the current context."""
    current = dict(_log_context.get())
    current.update({k: v for k, v in fields.items() if v is not None})
    return _log_context.set(current)


def clear_log_context(token: Optional[contextvars.Token[Dict[str, Any]]] = None) -> None:
    """Reset correlation fields back to prior state (or empty dict)."""
    if token is not None:
        _log_context.reset(token)
    else:
        _log_context.set({})


def _collect_extra_fields(record: logging.LogRecord) -> Dict[str, Any]:
    fields: Dict[str, Any] = dict(_log_context.get())
    for key, val in record.__dict__.items():
        if key not in _STANDARD_RECORD_ATTRS and not key.startswith("_"):
            fields[key] = val
    return fields


class JsonFormatter(logging.Formatter):
    """Render log records as single-line JSON for Docker/production log aggregation."""

    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        payload.update(_collect_extra_fields(record))
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


class ReadableFormatter(logging.Formatter):
    """Render concise key=value logs for local CLI development."""

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
        base = f"{ts} [{record.levelname}] {record.name}: {record.getMessage()}"
        extra = _collect_extra_fields(record)
        if extra:
            kv = " ".join(f"{k}={v}" for k, v in extra.items())
            base = f"{base} | {kv}"
        if record.exc_info:
            base = f"{base}\n{self.formatException(record.exc_info)}"
        return base


def setup_logging(
    level: Optional[str] = None,
    json_logs: Optional[bool] = None,
) -> None:
    """Configure root 'ci_medic' logger idempotently."""
    target_level = (level or settings.LOG_LEVEL or "INFO").upper()
    if json_logs is None:
        fmt = settings.LOG_FORMAT.strip().lower()
        if fmt == "json":
            json_logs = True
        elif fmt == "text":
            json_logs = False
        else:
            json_logs = settings.ENV.strip().lower() != "development"

    logger = logging.getLogger("ci_medic")
    logger.setLevel(target_level)
    logger.propagate = False

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if json_logs else ReadableFormatter())

    logger.handlers.clear()
    logger.addHandler(handler)


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under the 'ci_medic' namespace."""
    if not name.startswith("ci_medic"):
        name = f"ci_medic.{name}"
    return logging.getLogger(name)
