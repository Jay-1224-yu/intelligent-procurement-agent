"""Local WAL database: evidence and notification payloads are encrypted at rest.

No connection to the business database is needed to create an incident. All
writers use short transactions; the monitor lock is held by the OS, not SQLite.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from backend.logging_setup import censor
from backend.monitoring.settings import monitor_dir


def scrub(value):
    return json.loads(censor(json.dumps(value, ensure_ascii=False, default=str)))


class MonitorStore:
    def __init__(self, directory=None):
        self.directory = Path(directory) if directory is not None else monitor_dir()
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        key_path = self.directory / "monitor.key"
        try:
            descriptor = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(AESGCM.generate_key(bit_length=256))
        self.cipher = AESGCM(key_path.read_bytes())
        self.db = sqlite3.connect(self.directory / "monitor.sqlite", timeout=2, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS incidents(
                id TEXT PRIMARY KEY, fingerprint TEXT UNIQUE NOT NULL, component TEXT NOT NULL,
                code TEXT NOT NULL, severity TEXT NOT NULL, title TEXT NOT NULL,
                state TEXT NOT NULL, first_seen REAL NOT NULL, last_seen REAL NOT NULL,
                count INTEGER NOT NULL, generation INTEGER NOT NULL, last_notified REAL NOT NULL,
                resolved_at REAL, acknowledged_by TEXT, diagnosis_state TEXT NOT NULL DEFAULT 'pending',
                diagnosis BLOB, detail BLOB NOT NULL
            );
            CREATE INDEX IF NOT EXISTS incidents_recent ON incidents(state,last_seen);
            CREATE TABLE IF NOT EXISTS samples(
                seq INTEGER PRIMARY KEY AUTOINCREMENT, incident TEXT NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
                at REAL NOT NULL, data BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notifications(
                id TEXT PRIMARY KEY, incident TEXT NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
                channel TEXT NOT NULL, payload BLOB NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0,
                error TEXT, created REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS notifications_due ON notifications(channel,state,next_at);
            CREATE TABLE IF NOT EXISTS probes(
                name TEXT PRIMARY KEY, status TEXT NOT NULL, failures INTEGER NOT NULL DEFAULT 0,
                successes INTEGER NOT NULL DEFAULT 0, checked_at REAL NOT NULL, detail BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS actions(
                seq INTEGER PRIMARY KEY AUTOINCREMENT, incident TEXT NOT NULL, actor TEXT NOT NULL,
                action TEXT NOT NULL, at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS repairs(
                incident TEXT NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
                generation INTEGER NOT NULL, operation TEXT NOT NULL, state TEXT NOT NULL,
                started REAL NOT NULL, updated REAL NOT NULL, note TEXT NOT NULL,
                PRIMARY KEY(incident,generation)
            );
            CREATE TABLE IF NOT EXISTS code_jobs(
                incident TEXT NOT NULL REFERENCES incidents(id) ON DELETE RESTRICT,
                generation INTEGER NOT NULL, state TEXT NOT NULL, updated REAL NOT NULL,
                report BLOB NOT NULL, bundle BLOB,
                PRIMARY KEY(incident,generation)
            );
        """)

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def seal(self, value):
        nonce = os.urandom(12)
        raw = json.dumps(scrub(value), ensure_ascii=False).encode()
        return nonce + self.cipher.encrypt(nonce, raw, b"procurement-monitor/1")

    def open(self, value):
        return scrub(json.loads(self.cipher.decrypt(value[:12], value[12:], b"procurement-monitor/1")))

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return self.open(row[0]) if row else default

    def put(self, key, value):
        self.db.execute("INSERT INTO state VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, self.seal(value)))

    @staticmethod
    def fingerprint(component, code, scope=""):
        return hashlib.sha256(json.dumps([component, code, scope], ensure_ascii=False).encode()).hexdigest()

    def record(self, component, code, title, detail, *, severity="error", scope="", at=None, cooldown=900):
        at = time.time() if at is None else at
        fingerprint = self.fingerprint(component, code, scope)
        row = self.db.execute("SELECT * FROM incidents WHERE fingerprint=?", (fingerprint,)).fetchone()
        identifier = row["id"] if row else uuid4().hex
        reopened = bool(row and row["state"] == "resolved")
        notify = not row or reopened or at - row["last_notified"] >= cooldown
        generation = (row["generation"] + int(reopened)) if row else 1
        if row:
            self.db.execute("""UPDATE incidents SET last_seen=?,count=count+1,detail=?,severity=?,
                state=CASE WHEN state='resolved' THEN 'open' ELSE state END,
                resolved_at=CASE WHEN state='resolved' THEN NULL ELSE resolved_at END,
                acknowledged_by=CASE WHEN state='resolved' THEN NULL ELSE acknowledged_by END,
                diagnosis_state=CASE WHEN state='resolved' THEN 'pending' ELSE diagnosis_state END,
                diagnosis=CASE WHEN state='resolved' THEN NULL ELSE diagnosis END,
                generation=?,last_notified=? WHERE id=?""",
                (at, self.seal(detail), severity, generation, at if notify else row["last_notified"], identifier))
        else:
            self.db.execute("""INSERT INTO incidents(id,fingerprint,component,code,severity,title,state,
                first_seen,last_seen,count,generation,last_notified,detail) VALUES(?,?,?,?,?,?,'open',?,?,1,1,?,?)""",
                (identifier, fingerprint, component, code, severity, title[:180], at, at, at, self.seal(detail)))
        self.db.execute("INSERT INTO samples(incident,at,data) VALUES(?,?,?)", (identifier, at, self.seal(detail)))
        self.db.execute("DELETE FROM samples WHERE incident=? AND seq NOT IN (SELECT seq FROM samples WHERE incident=? ORDER BY seq DESC LIMIT 20)", (identifier, identifier))
        if notify:
            self.enqueue(identifier, "opened" if not row or reopened else "continuing", at)
        return identifier

    def enqueue(self, identifier, kind, at):
        row = self.db.execute("SELECT title,component,code,severity,generation FROM incidents WHERE id=?", (identifier,)).fetchone()
        payload = {**dict(row), "incident_id": identifier, "kind": kind, "at": at}
        for channel in ("inbox", "webhook"):
            if channel == "webhook" and not os.getenv("MONITOR_WEBHOOK_URL"):
                continue
            self.db.execute("INSERT INTO notifications(id,incident,channel,payload,created) VALUES(?,?,?,?,?)",
                            (uuid4().hex, identifier, channel, self.seal(payload), at))

    def resolve(self, identifier, actor="monitor", at=None):
        at = time.time() if at is None else at
        changed = self.db.execute("UPDATE incidents SET state='resolved',resolved_at=? WHERE id=? AND state!='resolved'", (at, identifier)).rowcount
        if changed:
            self.enqueue(identifier, "recovered", at)
            self.db.execute("INSERT INTO actions(incident,actor,action,at) VALUES(?,?,?,?)", (identifier, actor, "resolve", at))
        return bool(changed)

    def resolve_scope(self, component, code, scope="", at=None):
        row = self.db.execute("SELECT id FROM incidents WHERE fingerprint=?", (self.fingerprint(component, code, scope),)).fetchone()
        return self.resolve(row[0], at=at) if row else False

    def action(self, identifier, action, actor, at=None):
        at = time.time() if at is None else at
        if not self.db.execute("SELECT 1 FROM incidents WHERE id=?", (identifier,)).fetchone():
            return False
        if action == "resolve":
            self.resolve(identifier, actor, at)
        elif action == "acknowledge":
            self.db.execute("UPDATE incidents SET state='acknowledged',acknowledged_by=? WHERE id=? AND state='open'", (actor, identifier))
        elif action == "diagnose":
            self.db.execute("UPDATE incidents SET diagnosis_state='pending' WHERE id=?", (identifier,))
        else:
            raise ValueError("Unknown monitor action")
        if action != "resolve":
            self.db.execute("INSERT INTO actions(incident,actor,action,at) VALUES(?,?,?,?)", (identifier, actor, action, at))
        return True

    def incident(self, identifier):
        row = self.db.execute("SELECT * FROM incidents WHERE id=?", (identifier,)).fetchone()
        if not row:
            return None
        result = dict(row)
        result["detail"] = self.open(row["detail"])
        result["diagnosis"] = self.open(row["diagnosis"]) if row["diagnosis"] else None
        repair = self.db.execute("SELECT operation,state,started,updated,note FROM repairs WHERE incident=? AND generation=?",
                                 (identifier, result["generation"])).fetchone()
        result["repair"] = dict(repair) if repair else None
        job = self.db.execute("SELECT state,updated,report FROM code_jobs WHERE incident=? AND generation=?",
                              (identifier, result["generation"])).fetchone()
        result["code_repair"] = {**self.open(job["report"]), "state": job["state"], "updated": job["updated"]} if job else None
        result["samples"] = [{"at": sample["at"], "data": self.open(sample["data"])} for sample in self.db.execute(
            "SELECT at,data FROM samples WHERE incident=? ORDER BY seq DESC LIMIT 20", (identifier,))]
        result["actions"] = [dict(action) for action in self.db.execute("SELECT actor,action,at FROM actions WHERE incident=? ORDER BY seq DESC LIMIT 20", (identifier,))]
        return result

    def listing(self, state="active", limit=100):
        where = "WHERE state!='resolved'" if state == "active" else "WHERE state=?" if state != "all" else ""
        params = () if state in ("active", "all") else (state,)
        return [dict(row) for row in self.db.execute("SELECT id,component,code,severity,title,state,first_seen,last_seen,count,resolved_at,diagnosis_state FROM incidents " +
            where + " ORDER BY last_seen DESC LIMIT ?", (*params, limit))]

    def snapshot(self, at=None):
        at = time.time() if at is None else at
        heartbeat = self.get("heartbeat", {})
        interval = self.get("interval", 30)
        last = heartbeat.get("at")
        probes = [{**dict(row), "detail": self.open(row["detail"])} for row in self.db.execute("SELECT * FROM probes ORDER BY name")]
        counts = {row["state"]: row["n"] for row in self.db.execute("SELECT state,count(*) AS n FROM incidents GROUP BY state")}
        return {"monitor_status": "running" if last and at - last <= max(90, interval * 3) else "stale" if last else "not_started",
                "heartbeat": heartbeat, "interval": interval, "counts": counts, "probes": probes,
                "pending_notifications": self.db.execute("SELECT count(*) FROM notifications WHERE state='pending'").fetchone()[0],
                "ai_enabled": self.get("ai_enabled", False), "repair_enabled": self.get("repair_enabled", False),
                "code_repair_enabled": self.get("code_repair_enabled", False) and at - self.get("code_agent_at", 0) < 30}

    def pending(self, channel, at=None, limit=20):
        at = time.time() if at is None else at
        return [{**dict(row), "payload": self.open(row["payload"])} for row in self.db.execute(
            "SELECT * FROM notifications WHERE channel=? AND state='pending' AND next_at<=? ORDER BY created LIMIT ?", (channel, at, limit))]

    def delivery(self, identifier, success, error="", at=None):
        at = time.time() if at is None else at
        if success:
            self.db.execute("UPDATE notifications SET state='sent',error=NULL WHERE id=?", (identifier,))
        else:
            self.db.execute("UPDATE notifications SET attempts=attempts+1,next_at=?+min(3600,30*(1 << min(attempts,7))),error=? WHERE id=?",
                            (at, censor(error)[:120], identifier))

    def diagnose_result(self, identifier, state, result):
        self.db.execute("UPDATE incidents SET diagnosis_state=?,diagnosis=? WHERE id=?", (state, self.seal(result), identifier))

    def prune(self, days=30, at=None):
        cutoff = (time.time() if at is None else at) - days * 86400
        expired = """SELECT id FROM incidents WHERE state='resolved' AND resolved_at<?
            AND id NOT IN (SELECT incident FROM code_jobs) AND id NOT IN (SELECT incident FROM notifications WHERE state='pending')"""
        self.db.execute("DELETE FROM actions WHERE incident IN (" + expired + ")", (cutoff,))
        self.db.execute("DELETE FROM incidents WHERE id IN (" + expired + ")", (cutoff,))
        self.db.execute("DELETE FROM notifications WHERE state='sent' AND created<?", (cutoff,))
