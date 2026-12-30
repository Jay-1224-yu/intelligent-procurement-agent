"""Bounded local recovery. Model output never supplies an executable, target or argument."""
import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import threading
import time

from backend.monitoring.storage import MonitorStore


OPERATIONS = {
    "worker_heartbeat": "补齐已退出的采购工作器",
    "ollama_bge": "启动本机 Ollama 服务",
    "qdrant": "启动异常退出的本机 Qdrant 容器",
    "database": "启动异常退出的本机 MySQL 容器",
}
CONTAINERS = {
    "qdrant": ("procurement-vectors-qdrant-1", ("procurement-qdrant", "qdrant/qdrant"), 6333),
    "database": ("mysql", ("mysql-local", "mysql"), 3306),
}
HIDDEN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def repair_option(incident, settings):
    if (not settings.ai_enabled or not settings.repair_enabled or incident.get("repair")
            or incident["state"] != "open" or incident["code"] != "DEPENDENCY_UNAVAILABLE"):
        return None
    component = incident["component"]
    detail = incident["detail"]
    if component == "database":
        if (os.getenv("DATABASE_BACKEND") != "mysql" or os.getenv("MYSQL_HOST", "127.0.0.1") not in ("localhost", "127.0.0.1")
                or os.getenv("MYSQL_PORT", "3306") != "3306" or detail.get("error") != "OperationalError"):
            return None
    if component in ("ollama_bge", "qdrant"):
        if component == "qdrant" and os.getenv("VECTOR_BACKEND") != "qdrant":
            return None
        key, port = ("OLLAMA_BASE_URL", 11434) if component == "ollama_bge" else ("QDRANT_URL", 6333)
        url = os.getenv(key, f"http://127.0.0.1:{port}").rstrip("/")
        if url not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}") or detail.get("error") != "ConnectError":
            return None
    if component == "worker_heartbeat" and not detail.get("exited_workers"):
        return None
    return OPERATIONS.get(component)


def _audit(store, key, state, note, at):
    store.db.execute("UPDATE repairs SET state=?,note=?,updated=? WHERE incident=? AND generation=?",
                     (state, note, at, *key))
    store.db.execute("INSERT INTO actions(incident,actor,action,at) VALUES(?,?,?,?)",
                     (key[0], "运维 Agent", note, at))


def _still_failing(store, component, settings, now):
    probe = store.db.execute("SELECT * FROM probes WHERE name=?", (component,)).fetchone()
    return (probe and probe["status"] == "failing" and probe["failures"] >= settings.failure_threshold
            and 0 <= now - probe["checked_at"] <= max(90, 3 * settings.interval))


def _claim(store, incident, settings, now):
    key = (incident["id"], incident["generation"])
    current = store.incident(key[0])
    if not current or current["generation"] != key[1]:
        return False
    operation = repair_option(current, settings)
    component = current["component"]
    if not operation or not _still_failing(store, component, settings, now):
        return False
    # Durable reservation before side effects. A restart cannot replay this generation.
    recent = store.db.execute("SELECT 1 FROM repairs WHERE operation=? AND started>? AND state!='skipped'",
                              (operation, now - settings.repair_cooldown)).fetchone()
    store.db.execute("INSERT INTO repairs VALUES(?,?,?,?,?,?,?)", (*key, operation, "starting", now, now, ""))
    if recent:
        _audit(store, key, "skipped", "近期已尝试同类修复，请人工核查。", now)
        return False
    if component == "worker_heartbeat":
        _audit(store, key, "queued", "已请求采购服务补齐退出的工作器。", now)
        return False
    _audit(store, key, "starting", "开始核查启动条件：" + operation, now)
    return True


def _docker(*args):
    executable = shutil.which("docker")
    if not executable:
        raise FileNotFoundError("Docker")
    return subprocess.run([executable, *args], check=True, timeout=10, creationflags=HIDDEN,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, encoding="utf-8").stdout.strip()


def _crashed_container(component):
    name, images, port = CONTAINERS[component]
    endpoint = _docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if endpoint not in ("npipe:////./pipe/dockerDesktopLinuxEngine", "npipe:////./pipe/docker_engine",
                        "unix:///var/run/docker.sock"):
        return None
    # Inspect only non-sensitive metadata. Start the checked ID, never a replacement by name.
    template = "{{.Id}}|{{.Config.Image}}|{{.State.Status}}|{{.State.ExitCode}}|{{json .HostConfig.PortBindings}}"
    data = _docker("--host", endpoint, "container", "inspect", "--format", template, name)
    identifier, image, state, code, bindings = data.split("|", 4)
    if (not re.fullmatch("[0-9a-f]{64}", identifier) or image.split(":")[0] not in images
            or state != "exited" or int(code) not in range(1, 125)):
        return None
    ports = (json.loads(bindings) or {}).get(f"{port}/tcp") or []
    if not any(p.get("HostPort") == str(port) and p.get("HostIp") in ("", "127.0.0.1", "0.0.0.0") for p in ports):
        return None
    return endpoint, identifier


def _start_local(component, allowed):
    target = None
    if component in CONTAINERS:
        target = _crashed_container(component)
        if not target:
            return "容器未满足异常退出、镜像及端口条件，已保留原状。"
    elif component != "ollama_bge":
        return "此组件不支持自动启动。"
    port = CONTAINERS[component][2] if target else 11434
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            return "本机端口已在监听，跳过启动，请核查服务响应。"
    except ConnectionRefusedError:
        pass
    if not allowed():
        return "异常状态已变化或检查过期，已取消启动。"
    if target:
        endpoint, identifier = target
        _docker("--host", endpoint, "container", "start", identifier)
    else:
        executable = shutil.which("ollama")
        if not executable or Path(executable).suffix.lower() not in ("", ".exe"):
            return "未找到本机 Ollama 程序，请人工检查安装。"
        process = subprocess.Popen([executable, "serve"], env={**os.environ, "OLLAMA_HOST": "127.0.0.1:11434"},
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=HIDDEN, start_new_session=os.name != "nt")
        threading.Thread(target=process.wait, daemon=True).start()
    return None


async def execute_repair(directory, incident, settings):
    key = (incident["id"], incident["generation"])
    with MonitorStore(directory) as store, store.transaction():
        if not _claim(store, incident, settings, time.time()):
            return

    def allowed():
        with MonitorStore(directory) as store:
            row = store.incident(key[0])
            return (row and row["generation"] == key[1] and row["state"] == "open"
                    and row["repair"]["state"] == "starting"
                    and repair_option({**row, "repair": None}, settings)
                    and _still_failing(store, row["component"], settings, time.time()))

    try:
        note = await asyncio.to_thread(_start_local, incident["component"], allowed)
        state = "skipped" if note else "verifying"
        note = note or "已发出启动请求，等待依赖检查确认恢复。"
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        state, note = "failed", "本机启动检查或执行失败，请人工核查服务与运行环境。"
    with MonitorStore(directory) as store, store.transaction():
        row = store.db.execute("SELECT state FROM repairs WHERE incident=? AND generation=?", key).fetchone()
        if row and row[0] == "starting":
            _audit(store, key, state, note, time.time())


def restore_workers(store, core, workers, stop, enabled, now):
    """Only the API can replace its own finished tasks. Never cancel a live task."""
    with store.transaction():
        row = store.db.execute("""SELECT r.*, i.state AS incident_state, i.generation AS current_generation
            FROM repairs r JOIN incidents i ON i.id=r.incident
            WHERE r.state='queued' AND i.component='worker_heartbeat' AND i.code='DEPENDENCY_UNAVAILABLE'""").fetchone()
        if not row:
            return
        key = (row["incident"], row["generation"])
        if (not enabled or stop.is_set() or row["generation"] != row["current_generation"]
                or row["incident_state"] != "open" or not 0 <= now - row["started"] <= 60):
            _audit(store, key, "skipped", "请求已过期或状态已变化，未补齐工作器。", now)
            return
        replaced = 0
        for index, worker in enumerate(workers):
            if worker.done():
                if not worker.cancelled():
                    worker.exception()
                core.worker_heartbeats.pop(id(worker), None)
                workers[index] = asyncio.create_task(core.worker(stop))
                replaced += 1
        if replaced:
            _audit(store, key, "verifying", f"已补齐 {replaced} 个工作器，等待心跳复查。", now)
        else:
            _audit(store, key, "skipped", "未发现已退出的工作器，保留现有任务。", now)


def verify_repairs(store, settings, now):
    rows = store.db.execute("""SELECT r.*, i.state AS incident_state, i.generation AS current_generation,
        p.checked_at, p.successes FROM repairs r JOIN incidents i ON i.id=r.incident
        LEFT JOIN probes p ON p.name=i.component WHERE r.state IN ('starting','queued','verifying')""").fetchall()
    for row in rows:
        key = (row["incident"], row["generation"])
        timeout = max(90, (settings.recovery_threshold + 2) * (settings.interval + settings.probe_timeout))
        if row["generation"] != row["current_generation"]:
            _audit(store, key, "skipped", "异常已再次发生，停止旧修复的复查。", now)
        elif (row["state"] == "verifying" and (row["checked_at"] or 0) > row["updated"]
              and row["successes"] >= settings.recovery_threshold):
            _audit(store, key, "verified", "连续检查通过，已确认服务恢复。", now)
        elif row["incident_state"] == "resolved":
            _audit(store, key, "skipped", "异常已关闭，未确认本次修复效果。", now)
        elif now - row["updated"] >= (timeout if row["state"] == "verifying" else 60):
            _audit(store, key, "failed", "未能在时限内确认恢复，已停止自动修复，请人工排查。", now)
            store.db.execute("UPDATE incidents SET diagnosis_state='pending' WHERE id=?", (key[0],))
