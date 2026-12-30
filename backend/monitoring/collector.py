"""Incremental rotation-aware log reader and bounded, read-only probes."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time

import httpx
import pymysql

from backend.infrastructure.mysql_backend import mysql_options
from backend.logging_setup import censor, log_dir
from backend.monitoring.settings import monitor_dir
from backend import runtime_logs
from backend.settings import PROJECT_ROOT


class LogCollector:
    def __init__(self, directory=None, budget=2 * 1024 * 1024):
        self.directory = Path(directory) if directory is not None else log_dir()
        self.budget = budget

    def read(self, store):
        records, checkpoints, remaining = [], {}, self.budget
        previous = store.get("log_cursors", {})
        files = sorted(self.directory.glob("app.log.*"), key=lambda p: int(p.suffix[1:]) if p.suffix[1:].isdigit() else -1, reverse=True)
        files = [path for path in files if path.suffix[1:].isdigit()] + [self.directory / "app.log"]
        initialized = store.get("log_initialized", False)
        gap = False
        current_ids = set()
        for path in files:
            try:
                with path.open("rb") as handle:
                    stat = os.fstat(handle.fileno())
                    identity = str(stat.st_dev) + ":" + str(stat.st_ino)
                    current_ids.add(identity)
                    prefix = handle.read(min(64, stat.st_size))
                    known = previous.get(identity)
                    offset = known["offset"] if known else 0
                    # Compare only bytes that existed when the checkpoint was made.
                    if known and (offset > stat.st_size or hashlib.sha256(prefix[:known["prefix_len"]]).hexdigest() != known["prefix"]):
                        offset, gap = 0, True
                    if not initialized:
                        # Begin with recent current-file evidence, never replay historical rotations.
                        offset = max(0, stat.st_size - 256 * 1024) if path.name == "app.log" else stat.st_size
                        if offset and path.name == "app.log":
                            handle.seek(offset)
                            handle.readline()
                            offset = handle.tell()
                    if remaining <= 0:
                        checkpoints[identity] = {**(known or {"offset": offset, "prefix_len": len(prefix), "prefix": hashlib.sha256(prefix).hexdigest()}),
                                                 "size": stat.st_size, "path": path.name}
                        continue
                    handle.seek(offset)
                    raw = handle.read(remaining)
                    last = raw.rfind(b"\n")
                    if last < 0:
                        if len(raw) == remaining and remaining >= 65536:
                            offset += len(raw)
                            gap = True
                        raw = b""
                    else:
                        raw = raw[:last + 1]
                    offset += len(raw)
                    remaining -= len(raw)
                    checkpoints[identity] = {"offset": offset, "prefix_len": len(prefix), "prefix": hashlib.sha256(prefix).hexdigest(),
                                             "size": stat.st_size, "path": path.name}
                    for line in raw.decode("utf-8", "replace").splitlines():
                        clean = censor(line)
                        record = runtime_logs._record(clean, path.name)
                        if record:
                            records.append(record)
                        elif records:
                            if sum(map(len, records[-1]["detail"])) < 6000:
                                records[-1]["detail"].append(clean[:2000])
            except FileNotFoundError:
                continue
        if initialized and any(key not in current_ids and (item.get("path") == "app.log" or item.get("size", 0) > item["offset"])
                               for key, item in previous.items()):
            gap = True
        return records, checkpoints, gap, initialized


def read_database():
    """Do not instantiate Store: probes must not migrate schemas or modify business data."""
    if os.getenv("DATABASE_BACKEND", "sqlite") == "mysql":
        options = mysql_options()
        options.update(connect_timeout=3, read_timeout=3, write_timeout=3)
        connection = pymysql.connect(**options)
    else:
        directory = Path(os.getenv("PROCUREMENT_DATA_DIR", "data"))
        directory = directory if directory.is_absolute() else PROJECT_ROOT / directory
        connection = sqlite3.connect((directory / "procurement.sqlite").resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
        connection.row_factory = sqlite3.Row
    try:
        cursor = connection.cursor()
        cursor.execute("SELECT 1")
        cursor.fetchone()
        cursor.execute("""SELECT r.id,r.task,r.state,r.step,r.updated,r.expires FROM runs r
            JOIN tasks t ON t.run=r.id WHERE r.state='running' AND t.state='running' ORDER BY r.updated LIMIT 5000""")
        return [dict(row) for row in cursor.fetchall()]
    finally:
        connection.close()


async def http_probe(client, name, url, *, headers=None, validator=None):
    started = time.monotonic()
    try:
        response = await client.get(url, headers=headers)
        response.raise_for_status()
        if validator:
            validator(response)
        return name, True, {"elapsed_ms": round((time.monotonic() - started) * 1000), "status": response.status_code}
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
        return name, False, {"error": type(error).__name__, "status": status, "elapsed_ms": round((time.monotonic() - started) * 1000)}


def service_url():
    configured = os.getenv("MONITOR_SERVICE_URL")
    if configured:
        return configured.rstrip("/")
    host = os.getenv("HOST", "127.0.0.1")
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    return ("https" if os.getenv("TLS_CERT_PATH") else "http") + "://" + host + ":" + os.getenv("PORT", "8000")


class ProbeCollector:
    def __init__(self, settings, directory=None, *, transport=None):
        self.settings = settings
        self.directory = Path(directory) if directory is not None else monitor_dir()
        self.client = httpx.AsyncClient(timeout=settings.probe_timeout, trust_env=False, transport=transport, follow_redirects=False)
        self.remote = httpx.AsyncClient(timeout=settings.probe_timeout, trust_env=False, proxy=os.getenv("DEEPSEEK_PROXY") or None,
                                        transport=transport, follow_redirects=False)

    async def close(self):
        await self.client.aclose()
        await self.remote.aclose()

    async def collect(self):
        def backend_valid(response):
            if response.json().get("status") != "ok":
                raise ValueError("Invalid liveness response")

        def bge_valid(response):
            model = os.getenv("BGE_MODEL", "bge-m3:latest")
            names = [item.get("name") for item in response.json().get("models", [])]
            if model not in names and model + ":latest" not in names:
                raise ValueError("Embedding model missing")

        jobs = [http_probe(self.client, "backend", service_url() + "/api/health", validator=backend_valid),
                http_probe(self.client, "ollama_bge", os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/") + "/api/tags", validator=bge_valid)]
        if os.getenv("VECTOR_BACKEND", "mysql") == "qdrant":
            jobs.append(http_probe(self.client, "qdrant", os.getenv("QDRANT_URL", "http://127.0.0.1:6333").rstrip("/") + "/collections",
                headers={"api-key": os.getenv("QDRANT_API_KEY", "")}))
        if os.getenv("DEEPSEEK_API_KEY"):
            jobs.append(http_probe(self.remote, "deepseek", os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/") + "/models",
                headers={"Authorization": "Bearer " + os.environ["DEEPSEEK_API_KEY"]}))
        results = await asyncio.gather(*jobs)
        if not os.getenv("DEEPSEEK_API_KEY"):
            results.append(("deepseek", False, {"error": "API_KEY_NOT_CONFIGURED"}))
        rows = None
        try:
            rows = await asyncio.to_thread(read_database)
            results.append(("database", True, {"running_tasks": len(rows)}))
        except Exception as error:
            results.append(("database", False, {"error": type(error).__name__}))
        disk = shutil.disk_usage(PROJECT_ROOT)
        free_mb = disk.free // (1024 * 1024)
        results.append(("disk", free_mb >= self.settings.disk_min_mb, {"free_mb": free_mb, "minimum_mb": self.settings.disk_min_mb}))
        try:
            heartbeat = json.loads((self.directory / "backend-heartbeat.json").read_text(encoding="utf-8"))
            age = max(0, time.time() - heartbeat["at"])
            workers = heartbeat.get("workers", [])
            healthy = age < 90 and len(workers) >= heartbeat.get("expected_workers", 2) and all(time.time() - worker < 90 for worker in workers)
            results.append(("worker_heartbeat", healthy, {"age_seconds": round(age), "worker_count": len(workers),
                            "exited_workers": heartbeat.get("exited_workers", 0) if age < 90 else 0}))
        except (OSError, ValueError, KeyError, TypeError):
            results.append(("worker_heartbeat", False, {"error": "HEARTBEAT_MISSING"}))
        return results, rows
