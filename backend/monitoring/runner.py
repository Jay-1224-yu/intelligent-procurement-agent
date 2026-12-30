import asyncio
from contextlib import contextmanager
import errno
import hashlib
import hmac
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import time
from urllib.parse import urlsplit

import httpx

from backend.logging_setup import TextFormatter, TEXT_FORMAT, DATE_FORMAT
from backend.monitoring.agent import DiagnosticAgent
from backend.monitoring.code_jobs import code_loop, release_loop
from backend.monitoring.collector import LogCollector, ProbeCollector
from backend.monitoring.recovery import execute_repair, verify_repairs
from backend.monitoring.rules import coalesce_errors, event_time, inspect_runs, log_incident, probe_result
from backend.monitoring.settings import MonitorSettings, monitor_dir
from backend.monitoring.storage import MonitorStore

log = logging.getLogger("procurement.monitor")


class MonitorAlreadyRunning(RuntimeError):
    pass


@contextmanager
def single_monitor(directory):
    """OS lock is released even on process termination; no stale PID lock."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "monitor.lock").open("a+b") as handle:
        if os.fstat(handle.fileno()).st_size == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            raise MonitorAlreadyRunning("A monitor is already running for this directory") from error
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


class Monitor:
    def __init__(self, directory=None, settings=None, *, collector=None, probes=None):
        self.directory = Path(directory) if directory is not None else monitor_dir()
        self.settings = settings or MonitorSettings.from_env()
        self.collector = collector or LogCollector()
        self.probes = probes or ProbeCollector(self.settings, self.directory)

    async def close(self):
        await self.probes.close()

    async def cycle(self):
        results, rows = await self.probes.collect()
        at = time.time()
        with MonitorStore(self.directory) as store:
            records, checkpoints, gap, initialized = self.collector.read(store)
            with store.transaction():
                for record in coalesce_errors(records):
                    # Initial replay is limited to the most recent ten minutes.
                    if not initialized and event_time(record) < at - 600:
                        continue
                    try:
                        log_incident(store, record, self.settings, at)
                    except (ValueError, TypeError, OverflowError):
                        store.record("collector", "LOG_RECORD_INVALID", "发现无法解析的日志字段", {"source": record.get("source", "")},
                                     severity="warning", at=at, cooldown=self.settings.cooldown)
                store.put("log_cursors", checkpoints)
                store.put("log_initialized", True)
                if gap:
                    store.record("collector", "LOG_GAP", "日志发生截断或超长行，部分证据可能缺失", {}, at=at, cooldown=self.settings.cooldown, severity="warning")
                for name, ok, detail in results:
                    probe_result(store, name, ok, detail, self.settings, at, severity="warning" if name == "disk" else "error")
                if rows is not None:
                    inspect_runs(store, rows, self.settings, at)
                store.put("heartbeat", {"at": at, "pid": os.getpid(), "last_cycle_error": None})
                store.put("cycle_error", None)
                store.put("interval", self.settings.interval)
                ai_available = self.settings.ai_enabled and bool(os.getenv("DEEPSEEK_API_KEY", "").strip())
                store.put("ai_enabled", ai_available)
                store.put("repair_enabled", ai_available and self.settings.repair_enabled)
                store.put("code_repair_enabled", ai_available and self.settings.repair_enabled and self.settings.code_repair_enabled)
                verify_repairs(store, self.settings, at)
                store.resolve_scope("monitor", "COLLECTION_FAILED", at=at)
                store.prune(self.settings.retention_days, at)
            return store.snapshot(at)

    async def diagnostic_loop(self, stop):
        agent = DiagnosticAgent(self.directory, self.settings)
        while not stop.is_set():
            try:
                with MonitorStore(self.directory) as store:
                    row = store.db.execute("SELECT id FROM incidents WHERE diagnosis_state='pending' ORDER BY last_seen DESC LIMIT 1").fetchone()
                    incident = store.incident(row["id"]) if row else None
                if incident:
                    state, result = await agent.diagnose(incident)
                    with MonitorStore(self.directory) as store:
                        # A recurrence creates a fresh generation and must get a fresh diagnosis.
                        with store.transaction():
                            current = store.incident(incident["id"])
                            if not current or current["generation"] != incident["generation"]:
                                continue
                            store.diagnose_result(incident["id"], state, result)
                    if state == "complete" and result.get("repair_requested"):
                        await execute_repair(self.directory, incident, self.settings)
            except Exception:
                log.exception("诊断循环失败，规则采集继续运行。")
            await wait_stop(stop, 3)

    async def webhook_loop(self, stop):
        async with httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False) as client:
            while not stop.is_set():
                url = os.getenv("MONITOR_WEBHOOK_URL", "")
                parsed = urlsplit(url)
                if url and parsed.scheme in ("http", "https"):
                    with MonitorStore(self.directory) as store:
                        notifications = store.pending("webhook", limit=10)
                    for notification in notifications:
                        body = json.dumps(notification["payload"], ensure_ascii=False, sort_keys=True).encode()
                        headers = {"Content-Type": "application/json", "X-Monitor-Delivery-Id": notification["id"]}
                        if os.getenv("MONITOR_WEBHOOK_SECRET"):
                            headers["X-Monitor-Signature"] = hmac.new(os.environ["MONITOR_WEBHOOK_SECRET"].encode(), body, hashlib.sha256).hexdigest()
                        success, error = False, ""
                        try:
                            response = await client.post(url, content=body, headers=headers)
                            response.raise_for_status()
                            success = True
                        except httpx.HTTPError as failure:
                            error = type(failure).__name__
                        with MonitorStore(self.directory) as store:
                            store.delivery(notification["id"], success, error)
                await wait_stop(stop, 5)

    async def run(self, *, once=False):
        with single_monitor(self.directory):
            if once:
                return await self.cycle()
            stop = asyncio.Event()
            tasks = [asyncio.create_task(self.diagnostic_loop(stop)), asyncio.create_task(self.webhook_loop(stop)),
                     asyncio.create_task(code_loop(self.directory, self.settings, stop)),
                     asyncio.create_task(release_loop(self.directory, stop))]
            try:
                while True:
                    try:
                        await self.cycle()
                    except Exception as error:
                        log.exception("监控采集失败，将在下一轮重试。")
                        try:
                            with MonitorStore(self.directory) as store:
                                with store.transaction():
                                    store.record("monitor", "COLLECTION_FAILED", "监控采集出现异常", {"error": type(error).__name__}, cooldown=self.settings.cooldown)
                                    store.put("cycle_error", {"at": time.time(), "error": type(error).__name__})
                        except Exception:
                            log.exception("无法持久化监控错误。")
                    await wait_stop(stop, self.settings.interval)
            finally:
                stop.set()
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)


async def wait_stop(stop, seconds):
    try:
        await asyncio.wait_for(stop.wait(), seconds)
    except TimeoutError:
        pass


def configure_monitor_logging(directory):
    # Never share RotatingFileHandler with the API process.
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(directory / "monitor.log", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(TextFormatter(TEXT_FORMAT, DATE_FORMAT))
    root = logging.getLogger()
    root.setLevel(logging.WARNING)
    root.addHandler(handler)
    log.setLevel(logging.INFO)
