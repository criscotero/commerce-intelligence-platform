"""JSON log records with automatic request correlation.

Two things make AI logs different from ordinary application logs, and both are
handled here.

First, correlation. One user question fans out into retrieval, one or two model
calls, a guardrail decision and a SQL execution. Reconstructing that from
timestamps is guesswork, so a request id is bound to a ``ContextVar`` at the
edge and stamped onto every record emitted underneath it - no threading it
through call signatures.

Second, content. Model prompts contain user questions and customer review text.
Those are the two fields most likely to carry something that should not sit in a
log aggregator indefinitely, so the formatter drops any field named in
``configs/app.yml -> security.redact_log_fields`` rather than trusting every
call site to remember.
"""

from __future__ import annotations

import contextvars
import datetime as dt
import json
import logging
from typing import Any

# Bound at the API/CLI edge, read by the formatter. A ContextVar rather than a
# thread-local because the API path is async: several requests share a thread.
request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "commerce_request_id", default=None
)

# Attributes the stdlib puts on every record. Anything outside this set was
# added by a caller via `extra=` and is therefore structured payload.
_STDLIB_ATTRS = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)


class JsonFormatter(logging.Formatter):
    """Render records as one JSON object per line."""

    def __init__(self, redact: frozenset[str] | None = None) -> None:
        super().__init__()
        self._redact = redact or frozenset()

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": dt.datetime.fromtimestamp(record.created, tz=dt.UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        request_id = request_id_var.get()
        if request_id:
            payload["request_id"] = request_id

        for key, value in record.__dict__.items():
            if key in _STDLIB_ATTRS or key.startswith("_"):
                continue
            if key in self._redact:
                # Length is kept because it is diagnostically useful (an empty
                # question and a 400-character one fail differently) and carries
                # no content.
                payload[f"{key}_len"] = len(value) if isinstance(value, str | bytes) else None
                continue
            payload[key] = value if _is_jsonable(value) else repr(value)

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, default=str, ensure_ascii=False)


def _is_jsonable(value: Any) -> bool:
    return isinstance(value, str | int | float | bool | type(None) | list | dict)


def configure_logging(level: str = "INFO", *, json_output: bool = True) -> None:
    """Install the root handler.

    ``json_output=False`` gives human-readable lines for local work; the
    container and CI both leave it on. Idempotent - calling it twice replaces
    the handler rather than stacking a second one, which is the usual cause of
    duplicated log lines in a reloading dev server.
    """
    from commerce_intelligence.ai.config import get_app_config

    redact = frozenset(get_app_config().security.redact_log_fields)
    handler = logging.StreamHandler()
    handler.setFormatter(
        JsonFormatter(redact)
        if json_output
        else logging.Formatter("%(levelname)-8s %(name)s: %(message)s")
    )

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level.upper())

    # The SDK logs full request bodies at DEBUG, which would defeat the
    # redaction above. Pinned to WARNING regardless of our level.
    logging.getLogger("anthropic").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
