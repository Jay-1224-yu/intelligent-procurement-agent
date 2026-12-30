import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from backend.logging_setup import event
from backend.domain.supplier_identity import legal_name, qualified_supplier_id
from backend.settings import PROJECT_ROOT
import pymysql

DATABASE_ERRORS = (sqlite3.Error, pymysql.MySQLError)
log = logging.getLogger("procurement.db")
SLOW_QUERY_MS = 500

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts(
 id TEXT PRIMARY KEY, org TEXT NOT NULL, role TEXT NOT NULL, name TEXT NOT NULL,
 password TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, account TEXT REFERENCES accounts(id), expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS routing(org TEXT, category TEXT, reviewer TEXT REFERENCES accounts(id), PRIMARY KEY(org,category));
CREATE TABLE IF NOT EXISTS tasks(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE, org TEXT NOT NULL, owner TEXT NOT NULL,
 idem TEXT NOT NULL, digest TEXT NOT NULL, input BLOB NOT NULL, state TEXT NOT NULL, run TEXT NOT NULL,
 updated TEXT NOT NULL, display_number INTEGER, UNIQUE(org,owner,idem)
);
CREATE TABLE IF NOT EXISTS runs(
 id TEXT PRIMARY KEY, task TEXT REFERENCES tasks(id), state TEXT NOT NULL, step INTEGER NOT NULL,
 data BLOB NOT NULL, updated TEXT NOT NULL, lease TEXT, expires INTEGER
);
CREATE TABLE IF NOT EXISTS reports(
 task TEXT REFERENCES tasks(id), version INTEGER, run TEXT UNIQUE REFERENCES runs(id), state TEXT NOT NULL,
 data BLOB NOT NULL, PRIMARY KEY(task,version)
);
CREATE TABLE IF NOT EXISTS reviews(
 id TEXT PRIMARY KEY, task TEXT, version INTEGER, assignee TEXT REFERENCES accounts(id), state TEXT NOT NULL, data BLOB NOT NULL,
 UNIQUE(task,version), FOREIGN KEY(task,version) REFERENCES reports(task,version)
);
CREATE UNIQUE INDEX IF NOT EXISTS only_pending ON reviews(task) WHERE state='pending';
CREATE TABLE IF NOT EXISTS approval_config(
 org TEXT NOT NULL, stage TEXT NOT NULL, scope TEXT NOT NULL, assignee TEXT NOT NULL REFERENCES accounts(id),
 PRIMARY KEY(org,stage,scope)
);
CREATE TABLE IF NOT EXISTS approval_steps(
 task TEXT NOT NULL, version INTEGER NOT NULL, stage TEXT NOT NULL, assignee TEXT REFERENCES accounts(id),
 state TEXT NOT NULL, actor TEXT, decided_at TEXT, note BLOB, reminded_at INTEGER, deadline_at INTEGER,
 PRIMARY KEY(task,version,stage), FOREIGN KEY(task,version) REFERENCES reports(task,version)
);
CREATE INDEX IF NOT EXISTS approval_assignee ON approval_steps(assignee,state,task,version);
CREATE TABLE IF NOT EXISTS procurement_progress(
 task TEXT PRIMARY KEY REFERENCES tasks(id), status TEXT NOT NULL, updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS procurement_events(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT NOT NULL REFERENCES tasks(id), kind TEXT NOT NULL,
 actor TEXT REFERENCES accounts(id), at TEXT NOT NULL, subject INTEGER REFERENCES procurement_events(seq), data BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS procurement_events_task ON procurement_events(task,seq);
CREATE TABLE IF NOT EXISTS procurement_orders(
 task TEXT PRIMARY KEY REFERENCES tasks(id), assignee TEXT REFERENCES accounts(id), revision INTEGER NOT NULL,
 data BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS procurement_requests(
 task TEXT NOT NULL REFERENCES tasks(id), actor TEXT NOT NULL REFERENCES accounts(id), idem TEXT NOT NULL,
 signature TEXT NOT NULL, event INTEGER NOT NULL REFERENCES procurement_events(seq), PRIMARY KEY(task,actor,idem)
);
CREATE TABLE IF NOT EXISTS knowledge(org TEXT, id TEXT, rev INTEGER, active INTEGER NOT NULL, data BLOB NOT NULL, PRIMARY KEY(org,id,rev));
CREATE TABLE IF NOT EXISTS knowledge_removals(org TEXT, id TEXT, removed_at TEXT NOT NULL, PRIMARY KEY(org,id));
CREATE TABLE IF NOT EXISTS knowledge_category_removals(org TEXT NOT NULL, id TEXT NOT NULL, removed_at TEXT NOT NULL, PRIMARY KEY(org,id));
CREATE TABLE IF NOT EXISTS knowledge_categories(
 org TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL COLLATE NOCASE,
 group_name TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(org,id), UNIQUE(org,name)
);
CREATE TABLE IF NOT EXISTS vectors(org TEXT, id TEXT, rev INTEGER, model TEXT, data BLOB NOT NULL, PRIMARY KEY(org,id,rev,model));
CREATE TABLE IF NOT EXISTS outbox(id TEXT PRIMARY KEY, recipient TEXT NOT NULL, org TEXT NOT NULL, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS inbox(id TEXT PRIMARY KEY, recipient TEXT NOT NULL, org TEXT NOT NULL, data BLOB NOT NULL, read_at TEXT);
CREATE TABLE IF NOT EXISTS personal_removals(
 org TEXT NOT NULL, account TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('history','inbox')),
 record_id TEXT NOT NULL, removed_at TEXT NOT NULL, PRIMARY KEY(org,account,kind,record_id)
);
CREATE TABLE IF NOT EXISTS audit(seq INTEGER PRIMARY KEY, at TEXT, actor TEXT, org TEXT, action TEXT, target TEXT, data BLOB);
CREATE TABLE IF NOT EXISTS login_attempts(throttle TEXT PRIMARY KEY, started INTEGER, attempts INTEGER);
CREATE INDEX IF NOT EXISTS runs_work ON runs(state,expires,updated);
CREATE INDEX IF NOT EXISTS tasks_org ON tasks(org,owner);
CREATE INDEX IF NOT EXISTS inbox_user ON inbox(recipient,org);
"""
ROLES = ("requester", "leader", "finance", "procurement", "admin", "reviewer", "manager")
OFFICE_COLLECTION = "office-printers"
LAPTOP_COLLECTION = "office-notebooks"


class Issue(Exception):
    def __init__(self, status, message, code="INVALID_OPERATION"):
        self.status, self.message, self.code = status, message, code
        super().__init__(message)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def required(value, label, limit=1500):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise Issue(400, f"{label}不能为空且最多 {limit} 字。", "INVALID_INPUT")
    return value.strip()


class Store:
    def __init__(self, path=None, *, backend=None):
        self.vector_backend = os.getenv("VECTOR_BACKEND", "mysql") if path is None else "mysql"
        if self.vector_backend not in ("mysql", "qdrant"):
            raise ValueError("VECTOR_BACKEND must be mysql or qdrant")
        directory = Path(path or os.getenv("PROCUREMENT_DATA_DIR", "data"))
        self.path = directory if directory.is_absolute() else PROJECT_ROOT / directory
        self.path.mkdir(parents=True, exist_ok=True, mode=0o700)
        key_from_env = os.getenv("PROCUREMENT_STORAGE_KEY")
        if key_from_env:
            key = base64.b64decode(key_from_env, validate=True)
        else:
            key_path = self.path / "storage.key"
            if not key_path.exists():
                try:
                    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "wb") as f:
                        f.write(secrets.token_bytes(32))
                except FileExistsError:
                    pass
            key = key_path.read_bytes()
        if len(key) != 32:
            raise ValueError("Storage encryption requires a 32-byte key")
        self.cipher = AESGCM(key)
        self.backend = backend or ("sqlite" if path is not None else os.getenv("DATABASE_BACKEND", "sqlite"))
        if self.backend == "mysql":
            from backend.infrastructure.mysql_backend import MySQLConnection
            self.db = MySQLConnection()
            with self.transaction():
                if not self.one("SHOW COLUMNS FROM tasks WHERE Field=?", "display_number"):
                    self.execute("ALTER TABLE tasks ADD COLUMN display_number BIGINT NULL")
                if not self.one("SHOW COLUMNS FROM approval_steps WHERE Field=?", "deadline_at"):
                    self.execute("ALTER TABLE approval_steps ADD COLUMN deadline_at BIGINT NULL, ADD INDEX approval_deadline (state,deadline_at)")
            return
        if self.backend != "sqlite":
            raise ValueError("DATABASE_BACKEND must be sqlite or mysql")
        self.db = sqlite3.connect(self.path / "procurement.sqlite", isolation_level=None, timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON;" + SCHEMA)
        category_columns = {row["name"] for row in self.many("PRAGMA table_info(knowledge_categories)")}
        if "group_name" not in category_columns:
            self.execute("ALTER TABLE knowledge_categories ADD COLUMN group_name TEXT NOT NULL DEFAULT ''")
        with self.transaction():
            if not any(column["name"]=="display_number" for column in self.many("PRAGMA table_info(tasks)")):
                self.execute("ALTER TABLE tasks ADD COLUMN display_number INTEGER")
            if not any(column["name"]=="deadline_at" for column in self.many("PRAGMA table_info(approval_steps)")):
                self.execute("ALTER TABLE approval_steps ADD COLUMN deadline_at INTEGER")
            self.execute("CREATE INDEX IF NOT EXISTS approval_deadline ON approval_steps(state,deadline_at)")

    @contextmanager
    def transaction(self):
        if self.backend == "mysql":
            self.db.begin()
        else:
            self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def backup(self, destination):
        """Write a portable SQLite snapshot for either storage backend."""
        if self.backend == "sqlite":
            self.db.backup(destination)
            return
        destination.executescript(SCHEMA)
        tables = destination.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid").fetchall()
        with self.transaction(), destination:
            for (table,) in tables:
                columns = [row[1] for row in destination.execute(f"PRAGMA table_info(`{table}`)")]
                names = ",".join(f"`{column}`" for column in columns)
                records = self.many(f"SELECT {names} FROM `{table}`")
                if records:
                    placeholders = ",".join("?" for _ in columns)
                    destination.executemany(f"INSERT INTO `{table}` ({names}) VALUES ({placeholders})",
                                            [tuple(row[column] for column in columns) for row in records])

    def execute(self, sql, *params):
        started = time.perf_counter()
        try:
            return self.db.execute(sql, params)
        finally:
            elapsed = round((time.perf_counter()-started)*1000)
            if elapsed >= SLOW_QUERY_MS:
                log.warning("慢查询 %dms 语句=%s", elapsed, sql.split(None, 1)[0].upper())

    def one(self, sql, *params):
        row = self.execute(sql, *params).fetchone()
        return dict(row) if row else None

    def many(self, sql, *params):
        return [dict(row) for row in self.execute(sql, *params)]

    def seal(self, value):
        nonce = secrets.token_bytes(12)
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        return nonce + self.cipher.encrypt(nonce, raw, None)

    def read(self, value):
        return json.loads(self.cipher.decrypt(value[:12], value[12:], None))

    def audit(self, user, action, target=None, data=None, *, org=None):
        self.execute("INSERT INTO audit(at,actor,org,action,target,data) VALUES(?,?,?,?,?,?)",
                     now(), user and user["id"], org or (user and user["org"]), action, target,
                     self.seal(data) if data else None)

    def add_account(self, account, org, role, name, password, *, operator=None):
        if not all(re.fullmatch(r"[\w.-]{2,64}", v) for v in [account, org]) or role not in ROLES:
            raise Issue(400, "账号、组织或角色无效。")
        if not 12 <= len(password) <= 128:
            raise Issue(400, "密码长度须为 12 至 128 个字符。")
        salt = secrets.token_hex(16)
        value = hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384, r=8, p=1).hex()
        with self.transaction():
            if self.one("SELECT id FROM accounts WHERE id=?", account):
                raise Issue(409, "账号已存在。")
            self.execute("INSERT INTO accounts(id,org,role,name,password) VALUES(?,?,?,?,?)",
                         account, org, role, required(name, "姓名", 80), salt + ":" + value)
            self.audit(operator or {"id": account, "org": org}, "account.created", account, {"role": role})

    def change_account(self, user, target, role, active):
        if role not in ROLES or target == user["id"]:
            raise Issue(400,"请选择其他组织账号及有效角色。")
        with self.transaction():
            current = self.one("SELECT role,active FROM accounts WHERE id=? AND org=?",target,user["org"])
            if not current:
                raise Issue(404,"找不到组织内账号。","NOT_FOUND")
            if current["role"] == role and bool(current["active"]) == active:
                return
            self.execute("UPDATE accounts SET role=?,active=? WHERE id=? AND org=?",role,int(active),target,user["org"])
            self.execute("DELETE FROM sessions WHERE account=?",target)
            if not active or role != "reviewer":
                self.execute("DELETE FROM routing WHERE org=? AND reviewer=?",user["org"],target)
                self.execute("UPDATE reviews SET assignee=NULL WHERE assignee=? AND state='pending'",target)
                self.execute("DELETE FROM outbox WHERE org=? AND recipient=? AND id LIKE '%:pending:' || ?",user["org"],target,target)
            if not active or role != current["role"]:
                self.execute("DELETE FROM approval_config WHERE org=? AND assignee=?",user["org"],target)
                self.execute("UPDATE approval_steps SET assignee=NULL,reminded_at=NULL WHERE assignee=? AND state IN ('waiting','pending')",target)
                self.execute("DELETE FROM outbox WHERE org=? AND recipient=? AND (id LIKE '%:approval_pending:%' OR id LIKE '%:approval_reminder:%')",
                             user["org"],target)
                if role != "requester":
                    self.execute("DELETE FROM approval_config WHERE org=? AND stage='leader' AND scope=?",user["org"],target)
            self.audit(user,"account.updated",target,{"role":role,"active":active})

    def login(self, identity, password, peer):
        epoch = int(time.time())
        self.execute("DELETE FROM login_attempts WHERE started < ?", epoch - 300)
        tag = digest(peer + "|" + str(identity)[:64])
        counter = self.one("SELECT attempts FROM login_attempts WHERE throttle=?", tag)
        if counter and counter["attempts"] >= 8:
            event(log, "auth.login_denied", logging.WARNING, account=str(identity)[:64], peer=peer,
                  reason="LOGIN_RATE_LIMIT", attempts=counter["attempts"])
            raise Issue(429, "登录尝试过多，请五分钟后再试。", "LOGIN_RATE_LIMIT")
        user = self.one("SELECT * FROM accounts WHERE id=? AND active=1", identity.strip()) if isinstance(identity, str) else None
        salt, known = (user["password"] if user else "anon:" + "0" * 128).split(":")
        passwd = password if isinstance(password, str) and len(password) <= 128 else ""
        actual = hashlib.scrypt(passwd.encode(), salt=salt.encode(), n=16384, r=8, p=1, dklen=64).hex()
        if not hmac.compare_digest(known, actual) or not user:
            self.execute("INSERT INTO login_attempts VALUES(?,?,1) ON CONFLICT(throttle) DO UPDATE SET attempts=attempts+1", tag, epoch)
            self.audit(user, "login.denied")
            event(log, "auth.login_denied", logging.WARNING, account=str(identity)[:64], peer=peer,
                  reason="INVALID_LOGIN", known=bool(user))
            raise Issue(401, "账号或密码错误。", "INVALID_LOGIN")
        token = secrets.token_hex(32)
        with self.transaction():
            self.execute("DELETE FROM login_attempts WHERE throttle=?", tag)
            self.execute("DELETE FROM sessions WHERE expires<=?", epoch)
            self.execute("INSERT INTO sessions VALUES(?,?,?)", digest(token), user["id"], epoch + 43200)
            self.audit(user, "login.succeeded")
        event(log, "auth.login_succeeded", account=user["id"], org=user["org"], role=user["role"], peer=peer,
              session_hours=12)
        return token, {key: user[key] for key in ("id", "org", "name", "role")}

    def user(self, token):
        if not re.fullmatch(r"[0-9a-f]{64}", token or ""):
            return None
        return self.one("""SELECT a.id,a.org,a.name,a.role FROM sessions s JOIN accounts a ON s.account=a.id
                           WHERE s.token=? AND s.expires>? AND a.active=1""", digest(token), int(time.time()))

    def docs(self, org, active_only=False):
        return self.many("""SELECT d.id,d.rev,d.active,d.data FROM knowledge d
            WHERE d.org=? AND d.rev=(SELECT max(h.rev) FROM knowledge h WHERE h.org=d.org AND h.id=d.id)
            AND NOT EXISTS(SELECT 1 FROM knowledge_removals z WHERE z.org=d.org AND z.id=d.id)"""
            + (" AND d.active=1" if active_only else "") + " ORDER BY d.id", org)

    @staticmethod
    def doc_collection(org, identifier, data):
        collection = data.get("collection")
        if collection is not None:
            return collection
        imported = org == "printer-demo" and re.fullmatch(r"PRINTER-DEMO\d{3}-(?:SUP|PRICE)", identifier)
        return OFFICE_COLLECTION if imported else ""

    def knowledge_categories(self, org):
        defaults = [
            {"id":OFFICE_COLLECTION, "name":"打印机", "group":"办公用品"},
            {"id":LAPTOP_COLLECTION, "name":"笔记本电脑", "group":"办公用品"},
        ]
        custom = [{"id":row["id"], "name":row["name"], "group":row["group_name"]}
                  for row in self.many("SELECT id,name,group_name FROM knowledge_categories WHERE org=? ORDER BY name,id", org)]
        removed = {row['id'] for row in self.many('SELECT id FROM knowledge_category_removals WHERE org=?',org)}
        return [category for category in [*defaults,*custom] if category['id'] not in removed]

    def knowledge_category(self, org, identifier):
        return next((category for category in self.knowledge_categories(org) if category["id"]==identifier), None)

    def category_deletion_snapshot(self, org, identifier):
        category = self.knowledge_category(org,identifier)
        if not category and identifier in ('general','other') and not self.one(
                'SELECT 1 FROM knowledge_category_removals WHERE org=? AND id=?',org,identifier):
            category = {'id':identifier,'name':'通用制度与规则' if identifier=='general' else '未分类资料','group':''}
        if not category:
            raise Issue(404,'找不到此知识库分类。','CATEGORY_NOT_FOUND')
        records = []
        for row in self.docs(org):
            doc = self.read(row['data'])
            collection = self.doc_collection(org,row['id'],doc) or ('general' if doc['kind'] in ('policy','risk') else 'other')
            if collection == identifier:
                records.append({'id':row['id'],'rev':row['rev'],'active':row['active']})
        revision = digest(json.dumps([category,records],ensure_ascii=False,sort_keys=True))
        return {'category':category,'count':len(records),'revision':revision}, records

    def remove_knowledge_category(self, user, identifier, revision):
        with self.transaction():
            preview, records = self.category_deletion_snapshot(user['org'],identifier)
            if revision != preview['revision']:
                raise Issue(409,'分类或资料在确认期间已变化，请重新确认删除。','VERSION_CONFLICT')
            for record in records:
                self.execute('INSERT OR IGNORE INTO knowledge_removals VALUES(?,?,?)',user['org'],record['id'],now())
            self.execute('INSERT OR IGNORE INTO knowledge_category_removals VALUES(?,?,?)',user['org'],identifier,now())
            self.execute('DELETE FROM knowledge_categories WHERE org=? AND id=?',user['org'],identifier)
            self.audit(user,'knowledge.category_deleted',identifier,{'name':preview['category']['name'],'documents':len(records)})
        return {'ok':True,'removed':len(records),'category':identifier}

    def knowledge_refs(self, org, collection=None):
        # Resolve against the whole organization so selecting a collection does
        # not change the identity of legacy suppliers with colliding codes.
        records = [(row, self.read(row["data"])) for row in self.docs(org, True)]
        names = self.supplier_names(org)
        refs = []
        for row, doc in records:
            if collection:
                assigned = self.doc_collection(org, row["id"], doc)
                if assigned != collection and (assigned or doc["kind"] not in ("policy", "risk")):
                    continue
            ref = {"id":row["id"],"rev":row["rev"]}
            if doc["kind"] in ("supplier", "price"):
                meta = doc["metadata"]
                if len(names[meta["entity_id"]]) > 1:
                    ref["supplier_id"] = qualified_supplier_id(meta["entity_id"], meta["name"])
            refs.append(ref)
        return refs

    def supplier_names(self, org):
        # Include archived/deleted documents: their codes remain referenced by
        # historical reports and cannot be silently reassigned to another company.
        rows = self.many("""SELECT k.data FROM knowledge k WHERE k.org=? AND k.rev=(
            SELECT max(v.rev) FROM knowledge v WHERE v.org=k.org AND v.id=k.id)""", org)
        names = {}
        for row in rows:
            doc = self.read(row["data"])
            if doc["kind"] in ("supplier", "price"):
                meta = doc["metadata"]
                names.setdefault(meta["entity_id"], set()).add(legal_name(meta["name"]))
        return names

    @staticmethod
    def validate_supplier_name(metadata, names):
        code, name = metadata["entity_id"], legal_name(metadata["name"])
        if code in names and name not in names[code]:
            raise Issue(409, "供应商编号已对应其他公司，请核对主体名称或使用独立编号。", "SUPPLIER_IDENTITY_CONFLICT")
        names.setdefault(code, set()).add(name)

    def doc(self, org, ref):
        row = self.one("SELECT * FROM knowledge WHERE org=? AND id=? AND rev=?", org, ref["id"], ref["rev"])
        if not row:
            return None
        return self.doc_from_row(org,row,supplier_id=ref.get("supplier_id"))

    def doc_from_row(self, org, row, *, supplier_id=None):
        """Decode a trusted row already loaded for this organization."""
        doc = self.read(row["data"])
        doc["collection"] = self.doc_collection(org, row["id"], doc)
        if supplier_id and doc["kind"] in ("supplier", "price"):
            doc["supplier_id"] = supplier_id
            doc["metadata"] = {**doc["metadata"], "entity_id":supplier_id}
        return {**doc, "id": row["id"], "rev": row["rev"], "active": bool(row["active"])}

    def outbox(self):
        if not self.one("SELECT id FROM outbox LIMIT 1"):
            return
        with self.transaction():
            self.execute("INSERT OR IGNORE INTO inbox(id,recipient,org,data) SELECT id,recipient,org,data FROM outbox")
            self.execute("DELETE FROM outbox")
