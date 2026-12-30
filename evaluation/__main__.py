"""Run with python -m evaluation. No imports from the application at module scope."""

import argparse
import asyncio
from contextlib import AsyncExitStack
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import platform
import sys
import tempfile

from .checks import BASELINE, HERE, compare, dataset_id
from .providers import MeasuredModels, RequestBudget, StopRun, isolated_environment

SUITES = ("rag", "agents", "pricing")


def options(args):
    parser = argparse.ArgumentParser(
        description="智能采购评测。默认隔离运行，使用合成语料和本地模拟模型。"
    )
    parser.add_argument(
        "--suite", choices=["all", *SUITES], default="all", help="只运行指定评测组"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="对比版本库中的离线质量基准，退步时退出码为 1",
    )
    parser.add_argument(
        "--bge", action="store_true", help="显式使用本机 Ollama 的 bge-m3:latest"
    )
    parser.add_argument("--ollama-port", type=int, help="本机 Ollama 端口，默认 11434")
    parser.add_argument(
        "--deepseek",
        action="store_true",
        help="允许把合成数据发往 DeepSeek 并产生 API 费用",
    )
    parser.add_argument(
        "--max-requests", type=int, help="DeepSeek HTTP 请求总上限，含重试"
    )
    parser.add_argument("--chat-model", help="用于评测的 DeepSeek 模型名称")
    opt = parser.parse_args(args)
    if opt.check and (opt.bge or opt.deepseek):
        parser.error("--check 仅适用于离线基准。")
    if opt.ollama_port is not None and (
        not opt.bge or not 1 <= opt.ollama_port <= 65535
    ):
        parser.error("--ollama-port 需与 --bge 一起使用，范围为 1–65535。")
    if opt.bge and opt.suite == "pricing":
        parser.error("金额组不需要嵌入模型。")
    if opt.deepseek:
        if opt.suite == "rag":
            parser.error("检索组不需要远程对话模型。")
        if opt.max_requests is None or opt.max_requests < 1:
            parser.error("真实对话评测需指定正整数 --max-requests 限制请求数。")
        if not os.getenv("EVAL_DEEPSEEK_API_KEY", "").strip():
            parser.error(
                "请使用评测专用环境变量 EVAL_DEEPSEEK_API_KEY。不会读取项目密钥。"
            )
    elif opt.max_requests is not None or opt.chat_model is not None:
        parser.error("--max-requests 和 --chat-model 只用于 --deepseek。")
    return opt


async def run(opt, temp, api_key):
    from backend.demo import DemoModels
    from backend.infrastructure.model_services import Models
    from importlib import import_module

    selected = SUITES if opt.suite == "all" else [opt.suite]
    fixture = DemoModels()
    budget = RequestBudget(opt.max_requests or 0)
    profile = (
        "+".join(k for k, v in (("bge", opt.bge), ("deepseek", opt.deepseek)) if v)
        or "offline"
    )
    report = {
        "schema": 1,
        "profile": profile,
        "started_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "platform": platform.system(),
        "python": platform.python_version(),
        "dataset_ids": {key: dataset_id(key) for key in selected},
        "suites": {},
    }
    async with AsyncExitStack() as stack:
        if opt.deepseek or opt.bge:
            online = Models()
            stack.push_async_callback(online.close)
            if opt.deepseek:
                online.key = api_key
                online.model = opt.chat_model or online.model
            if opt.bge:
                online.ollama = f"http://127.0.0.1:{opt.ollama_port or 11434}"
                try:
                    await online.embedding_id()
                except Exception:
                    raise StopRun(
                        "本机 Ollama 未就绪或缺少 bge-m3:latest，未自动下载模型。"
                    ) from None

        models = MeasuredModels(
            online if opt.deepseek else fixture,
            online if opt.bge else fixture,
            budget=budget if opt.deepseek else None,
        )
        for suite in selected:
            directory = temp / suite
            directory.mkdir()
            print(f"正在评测 {suite} …", flush=True)
            module = import_module(f".{suite}", __package__)
            provider = (
                module.LexicalEmbeddings() if suite == "rag" and not opt.bge else models
            )
            result = await module.evaluate(provider, directory)
            report["suites"][suite] = result

        report["models"] = {
            "chat": models.model if models.calls else None,
            "reported_chat_ids": sorted(models.model_ids),
            "agent_embeddings": sorted(models.embedding_ids)
            if "agents" in selected
            else [],
            "deepseek_http_requests": budget.sent,
            "request_limit": budget.limit,
            **models.counters(),
        }
        if opt.deepseek and not models.model_ids:
            raise StopRun("没有收到有效的模型响应，无法形成可解释的评测结果。")
    if opt.check:
        baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
        report["regressions"] = compare(report, baseline)
    return report


def write_report(report, root):
    from .report import render

    data = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
    markdown = render(report)
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(tempfile.mkdtemp(prefix=f"{stamp}-{report['profile']}-", dir=root))
    (out / "results.json").write_text(data + "\n", encoding="utf-8")
    (out / "report.md").write_text(markdown, encoding="utf-8")
    return out


def main(args=None):
    opt = options(args)
    key = os.environ.get("EVAL_DEEPSEEK_API_KEY", "").strip() if opt.deepseek else None
    # Keep application logs and third-party HTTP diagnostics out of published artifacts.
    level = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        with tempfile.TemporaryDirectory(prefix="procurement-evaluation-") as raw:
            path = Path(raw)
            with isolated_environment(path):
                report = asyncio.run(run(opt, path, key))
        out = write_report(report, HERE.parent / "runtime" / "evaluation")
    except StopRun as exc:
        print(f"评测停止。{exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        # Never print client exception text, payloads, or authorization headers.
        print(
            f"评测未完成（{type(exc).__name__}）。请核对依赖、标注和所选模型服务。",
            file=sys.stderr,
        )
        return 2
    finally:
        logging.disable(level)

    from .report import summary

    print("\n".join(summary(report)))
    print(f"报告保存在 {out}")
    if report.get("regressions"):
        print("\n".join(report["regressions"]), file=sys.stderr)
        return 1
    if opt.check:
        print("离线质量基准检查通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
