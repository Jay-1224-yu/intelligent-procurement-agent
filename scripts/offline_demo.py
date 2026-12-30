"""Standalone CLI. Configure the child process before importing the application."""

import argparse
import os
from pathlib import Path
import secrets
import tempfile


ROOT = Path(__file__).resolve().parents[1]
PASSWORD_FILE = "demo-password.txt"


def configure_demo():
    base = Path(
        os.environ.get("PROCUREMENT_DEMO_DIR") or ROOT / "runtime" / "offline-demo"
    ).resolve()
    directory = base / "workbench-v1"
    if base == (ROOT / "data").resolve() or directory.is_symlink():
        raise SystemExit("请为演示选择一个单独的空目录。")
    for name in list(os.environ):
        if name.startswith(
            (
                "MYSQL_",
                "QDRANT_",
                "OLLAMA_",
                "DEEPSEEK_",
                "MONITOR_",
                "LOG_",
                "LANGCHAIN_",
                "LANGSMITH_",
                "TLS_",
                "PROCUREMENT_STORAGE_",
            )
        ):
            os.environ.pop(name)
    os.environ.pop("PUBLIC_ORIGIN", None)
    os.environ.update(
        PYTHON_DOTENV_DISABLED="1",
        DATABASE_BACKEND="sqlite",
        VECTOR_BACKEND="mysql",
        PROCUREMENT_DATA_DIR=str(directory),
        LOG_DIR=str(directory / "logs"),
        MONITOR_AUTOSTART="false",
        MONITOR_AI_ENABLED="false",
        MONITOR_REPAIR_ENABLED="false",
        MONITOR_CODE_REPAIR_ENABLED="false",
        MONITOR_CODE_AUTO_PUBLISH="false",
        LANGCHAIN_TRACING_V2="false",
        LANGSMITH_TRACING="false",
    )
    return directory


def check_demo(directory):
    for name in (PASSWORD_FILE, "storage.key", "procurement.sqlite"):
        file = directory / name
        if not file.is_file() or file.is_symlink() or file.stat().st_size == 0:
            raise SystemExit(
                "演示数据缺失。请先运行 python manage.py init-demo，或指定新的空目录。"
            )


def init_main():
    parser = argparse.ArgumentParser(
        description="初始化离线演示。重复运行保留任务和登录密码。"
    )
    parser.add_argument("command", choices=["init-demo"])
    parser.parse_args()
    directory = configure_demo()
    if not directory.exists():
        from backend.demo import seed_demo

        base = directory.parent
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        if any(base.iterdir()):
            raise SystemExit(
                "目录中已有其他文件。请将 PROCUREMENT_DEMO_DIR 指向独立空目录。"
            )
        # Only publish a complete seed. Never overwrite a live or partial database.
        with tempfile.TemporaryDirectory(
            dir=base, prefix=".initializing-"
        ) as temporary:
            staged = Path(temporary) / "workbench"
            password = secrets.token_urlsafe(18)
            seed_demo(staged, password)
            with open(
                os.open(
                    staged / PASSWORD_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
                ),
                "w",
                encoding="ascii",
            ) as output:
                output.write(password)
            staged.rename(directory)
    check_demo(directory)
    print("离线演示已就绪。请选择 demo-buyer 或其他演示角色。")
    print(
        "演示密码（仅本机使用）",
        (directory / PASSWORD_FILE).read_text(encoding="ascii"),
    )
    print("运行 python server.py --demo，打开 http://127.0.0.1:8010")


def serve_main():
    parser = argparse.ArgumentParser(
        description="不带参数启动常规服务，带 --demo 启动独立离线演示。"
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        required=True,
        help="使用隔离的演示数据与模拟模型",
    )
    parser.add_argument(
        "--host",
        choices=["localhost", "127.0.0.1", "::1", "0.0.0.0"],
        default="127.0.0.1",
    )
    parser.add_argument("--port", type=int, default=8010)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口必须在 1–65535 之间")
    directory = configure_demo()
    check_demo(directory)

    import uvicorn
    from backend.api.server import make_app
    from backend.demo import DemoModels
    from backend.logging_setup import configure_logging

    configure_logging()
    app = make_app(directory, DemoModels, offline_demo=True)
    uvicorn.run(app, host=args.host, port=args.port, log_config=None)
