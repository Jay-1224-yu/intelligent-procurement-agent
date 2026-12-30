"""Start the independent monitor without tying its lifetime to the API."""
import logging
import os
import subprocess
import sys
import threading

from backend.monitoring.runner import MonitorAlreadyRunning, single_monitor
from backend.monitoring.settings import flag
from backend.settings import PROJECT_ROOT

log = logging.getLogger("procurement.monitor.launcher")


def _watch_exit(process):
    # Reap the child while the API is alive. API shutdown never stops the monitor.
    code = process.wait()
    if code:
        log.error("监控进程退出，退出码 %s，请检查监控目录下的 monitor.log。", code)


def start_monitor_if_needed(directory):
    if not flag("MONITOR_AUTOSTART", True):
        return
    try:
        # Release the probe before spawning. The child takes the same lock for
        # its entire run, including when multiple API processes start together.
        with single_monitor(directory):
            pass
        process = subprocess.Popen(
            [sys.executable, "-m", "scripts.monitor"],
            cwd=PROJECT_ROOT, env={**os.environ, "MONITOR_DIR": str(directory)},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            start_new_session=os.name != "nt",
        )
        threading.Thread(target=_watch_exit, args=(process,), daemon=True).start()
        log.info("已启动独立监控进程，启动器 PID %s。", process.pid)
    except MonitorAlreadyRunning:
        log.info("监控进程已在运行，跳过重复启动。")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        log.exception("无法自动启动系统监控，采购服务将继续运行。")
