"""Optional model access for evaluation. Never configure or start a running service."""

from contextlib import contextmanager
import os
from pathlib import Path


class StopRun(BaseException):
    """Cross workflow exception boundaries without becoming a scored negative case."""


@contextmanager
def isolated_environment(directory: Path):
    """Called by a dedicated CLI process before the first application import."""
    before = dict(os.environ)
    try:
        for name in before:
            if name.startswith(
                (
                    "MYSQL_",
                    "DEEPSEEK_",
                    "OLLAMA_",
                    "QDRANT_",
                    "LANGCHAIN_",
                    "LANGSMITH_",
                    "MONITOR_",
                    "PROCUREMENT_",
                    "OPENAI_",
                    "LOG_",
                    "TEST_",
                    "EVAL_",
                )
            ):
                del os.environ[name]
        os.environ.update(
            PYTHON_DOTENV_DISABLED="1",
            DATABASE_BACKEND="sqlite",
            VECTOR_BACKEND="mysql",
            PROCUREMENT_DATA_DIR=str(directory / "data"),
            LOG_DIR=str(directory / "logs"),
            MONITOR_DIR=str(directory / "monitor"),
            MONITOR_AUTOSTART="false",
            MONITOR_AI_ENABLED="false",
            MONITOR_REPAIR_ENABLED="false",
            MONITOR_CODE_REPAIR_ENABLED="false",
            MONITOR_CODE_AUTO_PUBLISH="false",
            LANGCHAIN_TRACING_V2="false",
            LANGSMITH_TRACING="false",
            BGE_MODEL="bge-m3:latest",
        )
        yield
    finally:
        # Do not leave modified settings in a caller running multiple local tests.
        for name in set(os.environ).difference(before):
            del os.environ[name]
        for name, value in before.items():
            if os.environ.get(name) != value:
                os.environ[name] = value


class RequestBudget:
    """Guard each HTTP attempt (including retries) before sending it."""

    def __init__(self, limit):
        self.limit = limit
        self.sent = 0
        self.rejected = None

    def _reject(self, reason):
        # Some SDKs wrap HTTP hook errors. Propagate the stop at the adapter boundary.
        self.rejected = reason
        raise RuntimeError(reason)

    async def before_send(self, request):
        if (request.url.scheme, request.url.host, request.url.port) != (
            "https",
            "api.deepseek.com",
            None,
        ):
            self._reject("评测只允许访问指定的 DeepSeek 接口。")
        if request.method != "POST" or request.url.path != "/chat/completions":
            self._reject("拒绝发送非对话请求。")
        if self.sent >= self.limit:
            self._reject(
                f"已达到 {self.limit} 次 DeepSeek 请求上限。已停止，未生成不完整的分数。"
            )
        self.sent += 1


class MeasuredModels:
    """Count model turns, tool requests and provider-reported usage separately."""

    def __init__(self, chat, embeddings, *, budget=None):
        self.chat = chat
        self.embeddings = embeddings
        self.budget = budget
        self.live = budget is not None
        if self.live:
            chat.remote.event_hooks["request"].append(budget.before_send)
        self.model = chat.model
        self.embed_name = embeddings.embed_name
        self.calls = self.tools = self.tokens = 0
        self.usage_complete = self.live
        self.model_ids = set()
        self.embedding_ids = set()

    def counters(self):
        return {
            "model_calls": self.calls,
            "tool_calls": self.tools,
            "total_tokens": self.tokens if self.usage_complete else None,
        }

    def _record(self, meta):
        self.model_ids.add(meta.get("model") or self.model)
        total = (meta.get("usage") or {}).get("total_tokens")
        if type(total) is int and total > 0:
            self.tokens += total
        else:
            self.usage_complete = False

    async def _turn(self, kind, *args):
        if self.live and self.budget.sent >= self.budget.limit:
            raise StopRun(f"已达到 {self.budget.limit} 次 DeepSeek 请求上限。")
        self.calls += 1
        try:
            result, meta = await getattr(self.chat, kind)(*args)
        except Exception as exc:
            if self.live and self.budget.rejected:
                raise StopRun(self.budget.rejected) from None
            self.usage_complete = False
            code = getattr(exc, "code", "")
            if self.live and code in (
                "DeepSeek_401",
                "DeepSeek_402",
                "DeepSeek_403",
                "DeepSeek_404",
            ):
                raise StopRun(
                    "DeepSeek 拒绝请求，请检查评测专用密钥、模型和账户状态。"
                ) from None
            raise
        self._record(meta)
        return result, meta

    async def agent_turn(self, messages, tools):
        result, meta = await self._turn("agent_turn", messages, tools)
        self.tools += len(result.get("tool_calls") or [])
        return result, meta

    async def complete(self, instruction, inputs):
        return await self._turn("complete", instruction, inputs)

    async def direct_price(self, payload):
        if not self.live:
            return NotImplemented
        data, _ = await self.complete(
            '请严格按输入中的核算规则独立计算。只返回 JSON 对象 {"total":人民币总额}，'
            '金额用数值表达并保留到分。证据不足必须返回 {"total":null}。',
            payload,
        )
        return data

    async def single_pass(self, payload):
        if not self.live:
            return NotImplemented
        data, _ = await self.complete(
            "仅依据输入需求和资料，一次完成字段抽取、采购估价与风险核查。"
            "只返回 JSON 对象，state 使用 pending 或 clarify，缺关键规格时澄清。"
            "fields 为对象，含 name 品名、quantity 数量、unit 单位、spec 原文规格、"
            "location 地点、budget 预算元数，缺失值填 null。total 为参考总额数字（元），"
            "澄清或无可靠依据时填 null。risks 为风险代码数组，blocking 为风险制度是否要求阻断审批的布尔值。",
            payload,
        )
        return data

    async def embedding_id(self):
        version = await self.embeddings.embedding_id()
        self.embedding_ids.add(version)
        if len(self.embedding_ids) > 1:
            raise StopRun("评测中途嵌入模型版本发生变化，请用同一版本重新运行。")
        return version

    async def embed(self, texts):
        return await self.embeddings.embed(texts)
