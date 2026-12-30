"""Admin API, browser telemetry, and best-effort durable inbox delivery."""
import asyncio
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import time
from typing import Literal
from urllib.parse import urlsplit

from fastapi import Request
from pydantic import BaseModel, Field

from backend.infrastructure.database import Issue
from backend.logging_setup import censor, event
from backend.monitoring.runner import wait_stop
from backend.monitoring.code_jobs import LOADED, refresh_logs
from backend.monitoring.recovery import restore_workers
from backend.monitoring.settings import flag
from backend.monitoring.storage import MonitorStore

log = logging.getLogger("procurement.api")


class ClientError(BaseModel):
    kind: Literal["javascript", "unhandledrejection", "resource", "request"]
    message: str = Field(default="", max_length=1000)
    stack: str = Field(default="", max_length=4000)
    source: str = Field(default="", max_length=1000)
    path: str = Field(default="/", max_length=1000)
    line: int = Field(default=0, ge=0, le=10000000)
    column: int = Field(default=0, ge=0, le=10000000)
    status: int = Field(default=0, ge=0, le=599)


class IncidentAction(BaseModel):
    action: Literal["acknowledge", "resolve", "diagnose"]


def safe_path(value):
    try:
        return urlsplit(value).path[:250]
    except ValueError:
        return ""


def install_routes(app, signed_in, directory):
    browser_limits = {}

    @app.post("/api/monitoring/client-errors", status_code=202)
    async def client_errors(request: Request, payload: ClientError):
        user = signed_in(request)
        at = time.monotonic()
        window, count = browser_limits.get(user["id"], (at, 0))
        if at - window >= 60:
            window, count = at, 0
        if count >= 10:
            raise Issue(429, "异常上报过于频繁，稍后会自动恢复。", "TELEMETRY_RATE_LIMIT")
        if len(browser_limits) >= 2000:
            for key in list(browser_limits):
                if at - browser_limits[key][0] >= 60:
                    del browser_limits[key]
        browser_limits[user["id"]] = window, count + 1
        data = payload.model_dump()
        data["source"], data["path"] = safe_path(data["source"]), safe_path(data["path"])
        # Query parameters and fragments can contain credentials. Drop them even
        # inside stack traces and messages, before the normal credential scrubber.
        import re
        for key in ("message", "stack"):
            data[key] = censor(re.sub(r"(https?://[^\s?#)]+)[?#][^\s)]*", r"\1", data[key]))
        event(log, "frontend.error", logging.ERROR, **data, account=user["id"], org=user["org"])
        return {"accepted": True}

    @app.get("/api/monitoring")
    async def monitoring(request: Request, state: Literal["active", "all", "open", "acknowledged", "resolved"] = "active"):
        signed_in(request, ("admin",))
        with MonitorStore(directory) as store:
            return {**store.snapshot(), "incidents": store.listing(state)}

    @app.get("/api/monitoring/incidents/{identifier}")
    async def incident_detail(request: Request, identifier: str):
        signed_in(request, ("admin",))
        with MonitorStore(directory) as store:
            result = store.incident(identifier)
        if not result:
            raise Issue(404, "找不到异常记录，请刷新列表。", "NOT_FOUND")
        return result

    @app.post("/api/monitoring/incidents/{identifier}/actions")
    async def incident_action(request: Request, identifier: str, payload: IncidentAction):
        user = signed_in(request, ("admin",))
        with MonitorStore(directory) as store:
            with store.transaction():
                if not store.action(identifier, payload.action, user["id"]):
                    raise Issue(404, "找不到异常记录，请刷新列表。", "NOT_FOUND")
            return store.incident(identifier)


def deliver_inbox(monitor_store, business_store):
    for notification in monitor_store.pending("inbox", limit=20):
        try:
            admins = business_store.many("SELECT id,org FROM accounts WHERE role='admin' AND active=1")
            if not admins:
                monitor_store.delivery(notification["id"], False, "NO_ACTIVE_ADMIN")
                continue
            payload = notification["payload"]
            recovered = payload["kind"] == "recovered"
            at = datetime.fromtimestamp(payload["at"], timezone.utc).isoformat()
            with business_store.transaction():
                for admin in admins:
                    identifier = "monitor:" + notification["id"] + ":" + admin["id"]
                    business_store.execute("INSERT OR IGNORE INTO outbox(id,recipient,org,data) VALUES(?,?,?,?)",
                        identifier, admin["id"], admin["org"], business_store.seal({
                            "type": "system_recovered" if recovered else "system_alert", "taskId": payload["incident_id"],
                            "n": 0, "name": payload["title"], "at": at,
                            "note": ("已恢复：" if recovered else "需要关注：") + payload["component"] + " · " + payload["code"]}))
            # Idempotent outbox IDs make a crash between these commits safe.
            business_store.outbox()
            monitor_store.delivery(notification["id"], True)
        except Exception as error:
            monitor_store.delivery(notification["id"], False, type(error).__name__)


async def bridge(core, directory, stop, workers):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    while not stop.is_set():
        try:
            heartbeat = {"at": time.time(), "pid": os.getpid(), "expected_workers": len(workers), "code_versions": LOADED,
                         "exited_workers": sum(worker.done() for worker in workers),
                         "workers": [core.worker_heartbeats[id(worker)] for worker in workers
                                     if not worker.done() and id(worker) in core.worker_heartbeats]}
            temporary = directory / ("backend-heartbeat." + str(os.getpid()) + ".tmp")
            temporary.write_text(json.dumps(heartbeat), encoding="utf-8")
            os.replace(temporary, directory / "backend-heartbeat.json")
            with MonitorStore(directory) as store:
                if workers:
                    restore_workers(store, core, workers, stop, flag("MONITOR_REPAIR_ENABLED", True)
                                    and flag("MONITOR_AI_ENABLED", True), time.time())
                deliver_inbox(store, core.store)
                if workers:
                    refresh_logs(store)
        except Exception:
            # The independent monitor sees a stale backend heartbeat. Do not
            # generate a stream of recursive application errors on disk failure.
            pass
        await wait_stop(stop, 5)
