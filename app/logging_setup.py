"""Structured key=value logging with secret redaction.

Every log line looks like:
    09:30:01 INFO  crm.workflow workflow=ab12cd action=save status=completed duration_ms=812

Callers pass fields through ``extra={"fields": {...}}`` or use ``log_event``.
"""

from __future__ import annotations

import logging
import re
import time
from contextlib import contextmanager
from typing import Any, Iterator

_KEY_VALUE_SECRET = re.compile(r"(?i)\b(api[_-]?key|secret|token|password)=\S+")
_RAW_SECRETS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),  # OpenAI / Anthropic style keys
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]+"),  # JWTs
]


def redact(text: str) -> str:
    text = _KEY_VALUE_SECRET.sub(r"\1=***", text)
    for pattern in _RAW_SECRETS:
        text = pattern.sub("***", text)
    return text


def mask_email(email: str | None) -> str:
    """Keep logs useful without writing full personal data: j***@example.com."""
    if not email or "@" not in email:
        return str(email)
    local, domain = email.split("@", 1)
    return f"{local[:1]}***@{domain}"


class KeyValueFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        fields: dict[str, Any] = getattr(record, "fields", {}) or {}
        parts = [self.formatTime(record, "%H:%M:%S"), f"{record.levelname:<5}", record.name]
        message = record.getMessage()
        if message:
            parts.append(message)
        parts += [f"{k}={_fmt(v)}" for k, v in fields.items()]
        line = " ".join(parts)
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return redact(line)


def _fmt(value: Any) -> str:
    text = str(value)
    return f'"{text}"' if " " in text else text


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(KeyValueFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # Third-party libraries are noisy at INFO.
    for noisy in ("httpx", "httpcore", "openai", "anthropic", "asyncio", "aiohttp.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def log_event(logger: logging.Logger, level: int = logging.INFO, msg: str = "", **fields: Any) -> None:
    logger.log(level, msg, extra={"fields": fields})


@contextmanager
def timed(logger: logging.Logger, action: str, **fields: Any) -> Iterator[dict[str, Any]]:
    """Log `action status=started` / `status=completed duration_ms=N` (or failed)."""
    started = time.perf_counter()
    log_event(logger, action=action, status="started", **fields)
    extra: dict[str, Any] = {}
    try:
        yield extra
    except BaseException as exc:
        log_event(
            logger,
            logging.WARNING,
            action=action,
            status="failed",
            error=type(exc).__name__,
            duration_ms=int((time.perf_counter() - started) * 1000),
            **fields,
        )
        raise
    log_event(
        logger,
        action=action,
        status="completed",
        duration_ms=int((time.perf_counter() - started) * 1000),
        **fields,
        **extra,
    )
