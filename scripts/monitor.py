"""python -m scripts.monitor [--once | --status]. Does not start the API."""
import argparse
import asyncio
import json
import logging

from backend.monitoring.runner import Monitor, MonitorAlreadyRunning, configure_monitor_logging
from backend.monitoring.settings import monitor_dir
from backend.monitoring.storage import MonitorStore


async def execute(once):
    monitor = Monitor()
    try:
        result = await monitor.run(once=once)
        if result is not None:
            print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        await monitor.close()


def main():
    parser = argparse.ArgumentParser(description="采购系统独立监控 Agent")
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--once", action="store_true", help="执行一次采集和探测后退出")
    options.add_argument("--status", action="store_true", help="查看本地监控状态，无需业务服务或 MySQL")
    args = parser.parse_args()
    if args.status:
        with MonitorStore(monitor_dir()) as store:
            print(json.dumps(store.snapshot(), ensure_ascii=False, indent=2))
        return
    configure_monitor_logging(monitor_dir())
    try:
        asyncio.run(execute(args.once))
    except MonitorAlreadyRunning:
        if args.once:
            raise
        logging.getLogger("procurement.monitor").info("已有监控进程运行，跳过重复启动。")
    except KeyboardInterrupt:
        pass
    except Exception:
        logging.getLogger("procurement.monitor").exception("监控进程异常退出。")
        raise


if __name__ == "__main__":
    main()
