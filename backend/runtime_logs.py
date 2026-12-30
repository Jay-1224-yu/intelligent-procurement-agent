"""Read-only tail of the rotating runtime log, for the admin log viewer.

The log file is process wide: it holds every organization and every background
run. Reading it is therefore an administrator capability, and the reader only
ever returns what the writer already put on disk, re-scrubbed on the way out.
"""

import json
import re
from pathlib import Path

from backend.logging_setup import backup_count, censor, json_logs, log_dir

SCAN_BYTES = 2 * 1024 * 1024
SCAN_LINES = 20000
DEFAULT_LIMIT = 400
MAX_LIMIT = 1000
DOMAINS = ("auth", "http", "agent", "kb", "other")

_META = frozenset({"ts", "level", "logger", "trace_id", "msg", "event"})
_TEXT_LINE = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+(?P<level>[A-Z]+)\s+"
                        r"(?P<logger>[\w.]+)\s+\[(?P<trace>[^\]]*)\]\s?(?P<rest>.*)$")
_KEY = re.compile(r"(?:^|\s)([A-Za-z_][\w.-]*)=")
_EVENT = re.compile(r"[a-z]+(?:\.[a-z_]+)+")
_LOGGER_DOMAIN = {"api": "http", "db": "auth", "model": "kb", "knowledge": "kb",
                  "agent": "agent", "worker": "agent"}


def _domain(event_name, logger):
    if event_name:
        head = event_name.split(".", 1)[0]
        if head in DOMAINS:
            return head
    return _LOGGER_DOMAIN.get(logger.rsplit(".", 1)[-1], "other")


def _pairs(rest):
    """Recover `key=value` fields from a rendered text line."""
    fields = {}
    decoder = json.JSONDecoder()
    token = re.compile(r"[^\s,\"]+")
    position = 0
    while True:
        match = _KEY.search(rest, position)
        if not match:
            return fields
        try:
            value, position = decoder.raw_decode(rest, match.end())
        except ValueError:
            bare = token.match(rest, match.end())
            if not bare:
                position = match.end()
                continue
            value, position = bare.group(0), bare.end()
        fields[match.group(1)] = value


def _record(line, source):
    """Parse one log line; return None when the line continues the previous one."""
    if line.startswith("{"):
        try:
            payload = json.loads(line)
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            event_name = str(payload.get("event") or "")
            logger = str(payload.get("logger") or "")
            return {"ts": str(payload.get("ts") or ""), "level": str(payload.get("level") or "").upper(),
                    "logger": logger, "trace_id": str(payload.get("trace_id") or ""),
                    "event": event_name, "domain": _domain(event_name, logger),
                    "msg": str(payload.get("msg") or ""),
                    "fields": {key: value for key, value in payload.items() if key not in _META},
                    "detail": [], "source": source, "raw": line}
    match = _TEXT_LINE.match(line)
    if not match:
        return None
    rest = match.group("rest")
    head = rest.split(" ", 1)[0] if rest else ""
    event_name = head if _EVENT.fullmatch(head) else ""
    logger = match.group("logger")
    return {"ts": match.group("ts"), "level": match.group("level"), "logger": logger,
            "trace_id": match.group("trace"), "event": event_name,
            "domain": _domain(event_name, logger), "msg": rest, "fields": _pairs(rest),
            "detail": [], "source": source, "raw": line}


def _tail(path, budget):
    try:
        with path.open("rb") as handle:
            size = handle.seek(0, 2)
            handle.seek(max(0, size - budget))
            data = handle.read()
    except OSError:
        return []
    lines = data.decode("utf-8", "replace").replace("\r\n", "\n").split("\n")
    if size > budget and lines:
        lines = lines[1:]
    return [censor(line) for line in lines if line.strip()]


def log_files(directory=None):
    base = Path(directory) if directory else log_dir()
    files = []
    for index in range(max(0, backup_count()) + 1):
        path = base / ("app.log" if index == 0 else f"app.log.{index}")
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size:
            files.append({"name": path.name, "path": path, "bytes": size})
    return files


def _keep(record, level, domain, needle, trace):
    if level != "ALL" and record["level"] != level:
        return False
    if domain != "all" and record["domain"] != domain:
        return False
    if trace and record["trace_id"] != trace:
        return False
    if not needle:
        return True
    haystack = " ".join([record["ts"], record["level"], record["logger"], record["event"],
                         record["msg"], record["trace_id"], " ".join(record["detail"])]
                        + [f"{key}={value}" for key, value in record["fields"].items()])
    return needle in haystack.lower()


def read_logs(*, level="all", domain="all", query="", trace="", limit=DEFAULT_LIMIT, directory=None):
    """Newest first window of parsed log lines, capped by lines and by bytes read."""
    level = (level or "all").upper()
    domain = (domain or "all").lower()
    needle = (query or "").strip().lower()
    trace = (trace or "").strip()
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = DEFAULT_LIMIT
    limit = max(1, min(limit, MAX_LIMIT))
    files = log_files(directory)
    matched, used, scanned, budget, truncated = [], [], 0, SCAN_BYTES, False
    for entry in files:
        if len(matched) >= limit or scanned >= SCAN_LINES or budget <= 0:
            truncated = True
            break
        lines = _tail(entry["path"], budget)
        budget -= min(entry["bytes"], budget)
        records = []
        for line in lines:
            scanned += 1
            record = _record(line, entry["name"])
            if record is None:
                if records:
                    records[-1]["detail"].append(line)
                else:
                    records.append({"ts": "", "level": "", "logger": "", "trace_id": "", "event": "",
                                    "domain": "other", "msg": line, "fields": {}, "detail": [],
                                    "source": entry["name"], "raw": line})
                continue
            records.append(record)
        used.append({"name": entry["name"], "bytes": entry["bytes"], "lines": len(lines)})
        for record in reversed(records):
            if not _keep(record, level, domain, needle, trace):
                continue
            matched.append(record)
            if len(matched) >= limit:
                truncated = True
                break
    return {"lines": matched, "matched": len(matched), "scanned": scanned, "truncated": truncated,
            "limit": limit, "format": "json" if json_logs() else "text", "files": used,
            "available": [entry["name"] for entry in files]}
