"""Persistent repair queue, immutable snapshots and guarded file publication."""
import asyncio
import importlib
from base64 import b64decode, b64encode
import json
import logging
import os
from pathlib import Path
import tempfile
import time
import zlib

from backend.monitoring.code_agent import CodeAgent, LOGS, REVIEW, allowed, guard_patch, locate
from backend.monitoring.code_sandbox import digest, source_tree, tree_digest
from backend.monitoring.storage import MonitorStore
from backend.settings import PROJECT_ROOT

log = logging.getLogger("procurement.monitor.code")
LOADED = {path: digest((PROJECT_ROOT / path).read_bytes()) for path in REVIEW}


def refresh_logs(store):
    """Only hot-load an exact built-in log guard or its matching rollback."""
    from backend import runtime_logs
    row = store.db.execute("""SELECT incident,generation FROM code_jobs WHERE state IN
        ('staged','verifying','verified','rolled_back') ORDER BY updated DESC LIMIT 1""").fetchone()
    if not row:
        return
    entry = job(store, tuple(row))
    report = entry["report"]
    if report["site"]["file"] != LOGS or report["risk"] != "low":
        return
    reverse = entry["state"] == "rolled_back"
    if LOADED[LOGS] != report["sha" if reverse else "original"]:
        return
    old, new = snapshots(store, entry)
    if guard_patch(old, report["site"]["function"]) != new:
        return
    expected = old if reverse else new
    if target(PROJECT_ROOT, report).read_bytes() == expected:
        importlib.reload(runtime_logs)
        LOADED[LOGS] = digest(expected)


def enqueue(store, identifier, stack, root=PROJECT_ROOT):
    site = locate(stack, root)
    if not site:
        return
    row = store.db.execute("SELECT generation,state FROM incidents WHERE id=?", (identifier,)).fetchone()
    if row["state"] != "open":
        return
    key = identifier, row["generation"]
    state, note = ("queued", "已定位异常，等待隔离复现。") if allowed(site) else (
        "manual", "此位置不在自动修改范围内，仅提供诊断建议。")
    created = store.db.execute("INSERT OR IGNORE INTO code_jobs VALUES(?,?,?,?,?,NULL)",
                               (*key, state, time.time(), store.seal({"site": site, "note": note}))).rowcount
    if created:
        audit(store, key, note)


def audit(store, key, note, actor="代码修复 Agent"):
    store.db.execute("INSERT INTO actions(incident,actor,action,at) VALUES(?,?,?,?)",
                     (key[0], actor, note, time.time()))


def job(store, key):
    row = store.db.execute("SELECT * FROM code_jobs WHERE incident=? AND generation=?", key).fetchone()
    if not row:
        raise ValueError("未找到指定修复记录")
    return {**dict(row), "report": store.open(row["report"])}


def update(store, key, state, note, *, actor="代码修复 Agent", **fields):
    report = {**job(store, key)["report"], **fields, "note": note}
    store.db.execute("UPDATE code_jobs SET state=?,updated=?,report=? WHERE incident=? AND generation=?",
                     (state, time.time(), store.seal(report), *key))
    audit(store, key, note, actor)


def current(store, key):
    return store.db.execute("SELECT 1 FROM incidents WHERE id=? AND generation=? AND state='open'", key).fetchone()


def snapshots(store, row):
    data = store.open(row["bundle"])
    old, new = (zlib.decompress(b64decode(data[k])) for k in ("before", "after"))
    report = row["report"]
    if digest(old) != report["original"] or digest(new) != report["sha"]:
        raise ValueError("代码快照校验失败")
    return old, new


def target(root, report):
    site = report["site"]
    path = Path(root).resolve() / site["file"]
    if not allowed(site) or path.resolve() != path or path.is_symlink():
        raise ValueError("修复文件路径已变化")
    return path


def exchange(path, expected, replacement):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        output.write(replacement)
        output.flush()
        os.fsync(output.fileno())
    try:
        if path.read_bytes() != expected:
            raise ValueError("源码已被其他人修改，已阻止覆盖")
        temporary.chmod(path.stat().st_mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def publish(store, key, sha, root=PROJECT_ROOT, *, automatic=False):
    """Call outside a transaction. Journal intent before replacing the file."""
    with store.transaction():
        row = job(store, key)
        report = row["report"]
        if row["state"] != "review" or report["sha"] != sha or not current(store, key):
            raise ValueError("审批版本或异常状态已改变")
        if store.db.execute("SELECT 1 FROM code_jobs WHERE state IN ('installing','staged','verifying','rolling_back')").fetchone():
            raise ValueError("另一个补丁正在发布或验证")
        if tree_digest(source_tree(root)) != report["base"]:
            raise ValueError("源码或测试已变化，不能发布旧补丁")
        old, new = snapshots(store, row)
        path = target(root, report)
        if automatic and (report["risk"] != "low" or report["site"]["file"] != LOGS
                          or new != guard_patch(old, report["site"]["function"])):
            raise ValueError("该变更必须人工审核")
        update(store, key, "installing", "快照已保存，准备发布已验证版本。", actor="代码修复 Agent" if automatic else "本机维护人员")
    try:
        exchange(path, old, new)
    except Exception:
        update(store, key, "conflict", "源码替换失败，已停止发布，请人工核查。")
        raise
    with store.transaction():
        update(store, key, "staged", "补丁已写入，等待服务加载并复查。", published=time.time())


def rollback(store, key, root=PROJECT_ROOT, *, manual=False):
    with store.transaction():
        row = job(store, key)
        if row["state"] not in ("staged", "verifying", "verified", "rolling_back"):
            raise ValueError("当前修复未发布")
        path = target(root, row["report"])
        old, new = snapshots(store, row)
        update(store, key, "rolling_back", "正在恢复发布前快照。", actor="本机维护人员" if manual else "代码修复 Agent")
    if path.read_bytes() != old:
        try:
            exchange(path, new, old)
        except ValueError:
            update(store, key, "conflict", "发布后源码已变化，已停止回滚以保留其他修改。")
            return
    update(store, key, "rolled_back", "已恢复原文件。人工审核发布的补丁需重启采购服务加载原版。")


def check_release(store, root=PROJECT_ROOT, now=None):
    now = now or time.time()
    row = store.db.execute("""SELECT incident,generation FROM code_jobs
        WHERE state IN ('installing','staged','verifying','rolling_back') LIMIT 1""").fetchone()
    if not row:
        return
    key = tuple(row)
    entry = job(store, key)
    report, state = entry["report"], entry["state"]
    path = target(root, report)
    if state in ("installing", "rolling_back"):
        if now - entry["updated"] < 60:
            return
        if state == "installing":
            update(store, key, "staged", "发布中断，准备恢复快照。")
        rollback(store, key, root)
        return
    if digest(path.read_bytes()) != report["sha"]:
        update(store, key, "conflict", "发布后源码已变化，保留其他修改。")
        return
    try:
        beat = json.loads((store.directory / "backend-heartbeat.json").read_text(encoding="utf8"))
    except (OSError, ValueError):
        beat = {}
    loaded = beat.get("code_versions", {}).get(report["site"]["file"]) == report["sha"]
    probe = store.db.execute("SELECT * FROM probes WHERE name='backend'").fetchone()
    healthy = (loaded and 0 <= now - beat["at"] < 30 and probe and probe["status"] == "healthy"
               and probe["checked_at"] > report["published"] and now - probe["checked_at"] < 90)
    if probe and probe["checked_at"] > report["published"] and probe["failures"] >= 2:
        rollback(store, key, root)
        return
    if state == "staged" and not loaded:
        if now - entry["updated"] > (120 if report["risk"] == "low" else 900):
            rollback(store, key, root)
        return
    incident = store.db.execute("SELECT last_seen FROM incidents WHERE id=?", (key[0],)).fetchone()
    if incident["last_seen"] > report["published"]:
        rollback(store, key, root)
    elif healthy and state == "staged":
        update(store, key, "verifying", "服务已加载新版本，正在观察后续检查。", first_check=probe["checked_at"])
    elif healthy and probe["successes"] >= 2 and probe["checked_at"] > report["first_check"]:
        update(store, key, "verified", "新版本已加载，连续两轮健康检查正常。原异常保留供复核。")
    elif now - entry["updated"] > 180:
        rollback(store, key, root)


async def process_next(directory, settings, root=PROJECT_ROOT, agent=None):
    with MonitorStore(directory) as store, store.transaction():
        if store.db.execute("SELECT 1 FROM code_jobs WHERE state IN ('installing','staged','verifying','rolling_back')").fetchone():
            return
        row = store.db.execute("SELECT incident,generation FROM code_jobs WHERE state='queued' ORDER BY updated LIMIT 1").fetchone()
        if not row:
            return
        key = tuple(row)
        site = job(store, key)["report"]["site"]
        if not current(store, key) or time.time() - job(store, key)["updated"] > 1800:
            update(store, key, "manual", "异常状态已改变，停止自动修改。")
            return
        update(store, key, "working", "正在准备独立测试副本。")

    def progress(attempt, message):
        with MonitorStore(directory) as store, store.transaction():
            if not current(store, key) or job(store, key)["state"] != "working":
                raise RuntimeError("状态已变化")
            update(store, key, "working", f"第 {attempt} 轮 · {message}", attempt=attempt)

    try:
        files = await asyncio.to_thread(source_tree, root)
        agent = agent or CodeAgent()
        result = await agent.solve(files, site, progress)
        with MonitorStore(directory) as store, store.transaction():
            if not result or not current(store, key):
                update(store, key, "manual", "未取得可发布补丁或异常已变化，保留原文件。")
                return
            bundle = {name: b64encode(zlib.compress(result[name])).decode() for name in ("before", "after")}
            store.db.execute("UPDATE code_jobs SET bundle=? WHERE incident=? AND generation=?", (store.seal(bundle), *key))
            fields = {k: v for k, v in result.items() if k not in ("before", "after")}
            update(store, key, "review", "原版复现、补丁验证和回归测试已通过，等待发布审核。",
                   original=digest(result["before"]), **fields)
        if result["risk"] == "low" and settings.code_auto_publish:
            with MonitorStore(directory) as store:
                publish(store, key, result["sha"], root, automatic=True)
    except Exception as exc:
        log.warning("代码修复停止 %s: %s", key[0], type(exc).__name__)
        with MonitorStore(directory) as store, store.transaction():
            if job(store, key)["state"] == "working":
                update(store, key, "manual", f"自动修复中止（{type(exc).__name__}），请人工排查。")


async def code_loop(directory, settings, stop):
    with MonitorStore(directory) as store, store.transaction():
        for row in store.db.execute("SELECT incident,generation FROM code_jobs WHERE state='working'").fetchall():
            update(store, tuple(row), "manual", "上次隔离验证中断，未发布。")
    while not stop.is_set():
        try:
            if settings.ai_enabled and settings.repair_enabled and settings.code_repair_enabled and os.getenv("DEEPSEEK_API_KEY"):
                await process_next(directory, settings)
        except Exception:
            log.exception("代码修复队列暂不可用。")
        await asyncio.sleep(5)


async def release_loop(directory, stop):
    # Continue verification even while a sandbox runs or new code repairs are disabled.
    while not stop.is_set():
        try:
            with MonitorStore(directory) as store:
                check_release(store)
                refresh_logs(store)
                store.put("code_agent_at", time.time())
        except Exception:
            log.exception("代码发布复查失败。")
        await asyncio.sleep(5)
