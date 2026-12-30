"""Runtime logging setup, applied only by the service entry point."""

import json
import logging.config
import os
import re
from contextvars import ContextVar
from contextlib import contextmanager
from pathlib import Path

from backend.settings import PROJECT_ROOT

TRACE_ID: ContextVar[str] = ContextVar("trace_id", default="-")
_ASSIGNMENT = re.compile(r'''(?<![\w.-])["']?(?P<key>[A-Za-z_][\w.-]*)["']?\s*[=:]\s*''')
_QUOTED = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*' ''', re.X)

TEXT_FORMAT = "%(asctime)s %(levelname)-7s %(name)s [%(trace_id)s] %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_RESERVED = frozenset(set(vars(logging.LogRecord("", 0, "", 0, "", (), None)))
                       | {"message", "asctime", "trace_id", "taskName"})
_PAYLOAD_KEYS = ("event", "fields")


def max_bytes():
    return int(os.getenv("LOG_MAX_BYTES", 5 * 1024 * 1024))


def backup_count():
    return int(os.getenv("LOG_BACKUP_COUNT", 14))


def log_dir():
    directory = Path(os.getenv("LOG_DIR", "runtime/logs"))
    return directory if directory.is_absolute() else PROJECT_ROOT / directory


def trace_id():
    """Correlation id of the current request or background job."""
    return TRACE_ID.get()


@contextmanager
def trace(value):
    """Bind a correlation id for the duration of a request or a background run."""
    token = TRACE_ID.set(value or "-")
    try:
        yield value
    finally:
        TRACE_ID.reset(token)


def _render(value):
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (int, float, bool)) or value is None:
        return json.dumps(value, ensure_ascii=False)
    return json.dumps(value, ensure_ascii=False, default=str)


def event(logger, event_name, level=logging.INFO, **fields):
    """Emit one structured event.

    Text output stays greppable (`name key=value ...`), JSON output promotes every
    field to a top level key so Loki/ELK can filter without regex.
    """
    fields = _scrub({key: value for key, value in fields.items() if value is not None})
    pairs = " ".join(f"{key}={_render(value)}" for key, value in fields.items())
    logger.log(level, "%s %s", event_name, pairs, extra={"event": event_name, "fields": fields})


class TraceFilter(logging.Filter):
    """Attach the ambient trace id so every handler can print it."""

    def filter(self, record):
        record.trace_id = TRACE_ID.get()
        return True


def _sensitive(key):
    key = re.sub(r"[^a-z0-9]", "", str(key).lower())
    return (any(word in key for word in ("password", "passwd", "secret", "cookie", "authorization", "apikey"))
            or key.endswith("token")
            or (key.startswith("token") and key not in ("tokens", "tokenusage", "tokencount")))


def _censor_text(text):
    """Scrub assignments and headers, including quoted values and Bearer tokens."""
    pieces, cursor, position = [], 0, 0
    while match := _ASSIGNMENT.search(text, position):
        position = match.end()
        if not _sensitive(match["key"]):
            continue
        quoted = _QUOTED.match(text, position)
        if quoted:
            end = quoted.end()
            replacement = quoted[0][0] + "***" + quoted[0][0]
        else:
            end = text.find("\n", position)
            if end < 0:
                end = len(text)
            # Whitespace and '=' may both belong to a credential (Bearer,
            # padded base64, multiple cookies). For ambiguous unquoted values,
            # hide the rest of this line. Structured event fields stay intact.
            replacement = "***"
        pieces.extend((text[cursor:position], replacement))
        cursor = position = end
    return "".join(pieces) + text[cursor:]


def _scrub(value):
    """Copy and clean structured data before encoding it; never edit the caller's data."""
    if isinstance(value, dict):
        return {key: "***" if _sensitive(key) else _scrub(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(item) for item in value]
    if isinstance(value, str):
        return _censor_text(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _censor_text(str(value))


def censor(text):
    """Also protect old log files on read, without corrupting valid JSON lines."""
    if text.lstrip().startswith(("{", "[")):
        try:
            return json.dumps(_scrub(json.loads(text)), ensure_ascii=False)
        except ValueError:
            pass
    return _censor_text(text)


class TextFormatter(logging.Formatter):
    """Human readable line, scrubbed of credentials."""

    def format(self, record):
        if not hasattr(record, "trace_id"):
            record.trace_id = TRACE_ID.get()
        return censor(super().format(record))


class JsonFormatter(logging.Formatter):
    """One JSON object per line, ready for Loki, ELK or a file shipper."""

    def format(self, record):
        if not hasattr(record, "trace_id"):
            record.trace_id = TRACE_ID.get()
        payload = {
            "ts": self.formatTime(record, DATE_FORMAT),
            "level": record.levelname,
            "logger": record.name,
            "trace_id": record.trace_id,
            "msg": record.getMessage(),
        }
        name = getattr(record, "event", None)
        if name:
            payload["event"] = name
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            # Event fields win over LogRecord built-ins: `filename` (uploaded file) and
            # `name` (Agent stage) are real business values here and must survive.
            payload.update({key: value for key, value in fields.items()
                            if key not in _PAYLOAD_KEYS})
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        payload.update({key: value for key, value in record.__dict__.items()
                        if key not in _RESERVED and not key.startswith("_")
                        and key not in _PAYLOAD_KEYS})
        return json.dumps(_scrub(payload), ensure_ascii=False, default=str)


def json_logs():
    return os.getenv("LOG_FORMAT", "text").strip().lower() == "json"


def configure_logging():
    """Send procurement, uvicorn and root records to the console and a rotating file."""
    directory = log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    formatter = "json" if json_logs() else "text"
    handlers = ["console", "file"]
    logging.config.dictConfig({
        "version": 1,
        "disable_existing_loggers": False,
        "filters": {"trace": {"()": TraceFilter}},
        "formatters": {
            "text": {"()": TextFormatter, "format": TEXT_FORMAT, "datefmt": DATE_FORMAT},
            "json": {"()": JsonFormatter, "datefmt": DATE_FORMAT},
        },
        "handlers": {
            "console": {"class": "logging.StreamHandler", "formatter": formatter, "filters": ["trace"],
                        "stream": "ext://sys.stderr"},
            "file": {"class": "logging.handlers.RotatingFileHandler", "formatter": formatter, "filters": ["trace"],
                     "filename": str(directory / "app.log"), "maxBytes": max_bytes(),
                     "backupCount": backup_count(), "encoding": "utf-8"},
        },
        "loggers": {
            "procurement": {"level": os.getenv("LOG_LEVEL", "INFO"), "handlers": handlers, "propagate": False},
            "uvicorn": {"level": "INFO", "handlers": handlers, "propagate": False},
            "uvicorn.error": {"level": "INFO", "handlers": handlers, "propagate": False},
            "uvicorn.access": {"level": "INFO", "handlers": handlers, "propagate": False},
        },
        "root": {"level": "WARNING", "handlers": handlers},
    })
    return directory
