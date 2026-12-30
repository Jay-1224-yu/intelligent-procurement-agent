"""Local maintainers only. File publication is never exposed through the web API."""
import argparse
import difflib
import json
import time

from backend.monitoring.code_jobs import job, publish, rollback, snapshots
from backend.monitoring.storage import MonitorStore


def main():
    parser = argparse.ArgumentParser(description="核查隔离测试结果、批准发布或恢复代码快照")
    parser.add_argument("action", choices=["list", "show", "approve", "rollback"])
    parser.add_argument("incident", nargs="?")
    parser.add_argument("generation", type=int, nargs="?")
    parser.add_argument("--sha256")
    args = parser.parse_args()
    with MonitorStore() as store:
        if args.action == "list":
            for row in store.db.execute("SELECT incident,generation,state,updated FROM code_jobs ORDER BY updated DESC LIMIT 100"):
                print(*row)
            return
        if not args.incident or not args.generation:
            parser.error("需要异常 ID 和发生批次")
        key = args.incident, args.generation
        entry = job(store, key)
        if args.action == "show":
            report = {**entry["report"], "state": entry["state"]}
            if entry["bundle"]:
                before, after = snapshots(store, entry)
                # Show the actual checked bytes for review, independently of the redacted UI.
                report["diff"] = "".join(difflib.unified_diff(before.decode().splitlines(True), after.decode().splitlines(True)))
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return
        if not args.sha256 or args.sha256 != entry["report"].get("sha"):
            parser.error("请先用 show 核对差异和测试，再通过 --sha256 指定完整补丁版本")
        if args.action == "approve":
            if time.time() - store.get("code_agent_at", 0) > 30:
                parser.error("发布复查进程未运行，请先启动新版监控")
            publish(store, key, args.sha256)
        else:
            rollback(store, key, manual=True)
        result = job(store, key)
        print(result["state"], result["report"]["note"])


if __name__ == "__main__":
    main()
