"""Exercise failure modes without any live endpoint or key."""

import asyncio
import io
import json
import os
from contextlib import redirect_stderr
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from evaluation.__main__ import options, run, write_report
from evaluation.checks import BASELINE, compare
from evaluation.providers import (
    MeasuredModels,
    RequestBudget,
    StopRun,
    isolated_environment,
)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "DEEPSEEK_API_KEY": "production-sentinel",
                    "EVAL_DEEPSEEK_API_KEY": "",
                    "DATABASE_BACKEND": "mysql",
                    "MYSQL_PASSWORD": "test",
                    "PROCUREMENT_STORAGE_KEY": "not-base64",
                    "MONITOR_AUTOSTART": "true",
                    "LANGCHAIN_TRACING_V2": "true",
                    "DEEPSEEK_BASE_URL": "https://example.invalid",
                },
            )
        )

    def test_real_network_requires_explicit_options(self):
        with redirect_stderr(io.StringIO()):
            for args in (
                ["--deepseek"],
                ["--deepseek", "--max-requests", "3"],
                ["--ollama-port", "8999"],
                ["--bge", "--check"],
                ["--bge", "--suite", "pricing"],
            ):
                with self.subTest(args=args), self.assertRaises(SystemExit):
                    options(args)
            with patch.dict(os.environ, {"EVAL_DEEPSEEK_API_KEY": "test"}):
                with self.assertRaises(SystemExit):
                    options(["--deepseek", "--max-requests", "0"])

    def test_configuration_restored_even_on_abort(self):
        before = dict(os.environ)
        with self.assertRaises(StopRun), isolated_environment(self.tmp):
            self.assertNotIn("DEEPSEEK_API_KEY", os.environ)
            self.assertNotIn("MYSQL_PASSWORD", os.environ)
            self.assertNotIn("PROCUREMENT_STORAGE_KEY", os.environ)
            self.assertEqual(os.environ["PYTHON_DOTENV_DISABLED"], "1")
            self.assertEqual(os.environ["DATABASE_BACKEND"], "sqlite")
            self.assertEqual(os.environ["MONITOR_AUTOSTART"], "false")
            self.assertEqual(Path(os.environ["LOG_DIR"]).parent, self.tmp)
            raise StopRun()
        self.assertEqual(before, dict(os.environ))

    def test_pricing_run_does_not_connect_and_reports_are_append_only(self):
        with (
            isolated_environment(self.tmp),
            patch("httpx.AsyncClient.send", side_effect=AssertionError("network")),
        ):
            report = asyncio.run(
                run(options(["--suite", "pricing", "--check"]), self.tmp, None)
            )
        self.assertEqual(report["regressions"], [])
        self.assertIsNone(report["suites"]["pricing"]["direct"])
        one = write_report(report, self.tmp)
        two = write_report(report, self.tmp)
        self.assertNotEqual(one, two)
        data = (one / "results.json").read_text(encoding="utf-8")
        self.assertNotIn("production-sentinel", data)
        self.assertEqual(json.loads(data), report)
        self.assertIn("金额计算", (two / "report.md").read_text(encoding="utf-8"))
        baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
        report["suites"]["pricing"]["rules"]["accuracy"] = 0.25
        self.assertTrue(compare(report, baseline))
        report["dataset_ids"]["pricing"] = "altered"
        self.assertIn("数据集", compare(report, baseline)[0])

    def test_unavailable_local_model_is_not_silently_replaced(self):
        with (
            isolated_environment(self.tmp),
            patch(
                "backend.infrastructure.model_services.Models.embedding_id",
                side_effect=ValueError("sensitive"),
            ),
        ):
            with self.assertRaises(StopRun) as exc:
                asyncio.run(run(options(["--suite", "rag", "--bge"]), self.tmp, None))
            self.assertNotIn("sensitive", str(exc.exception))


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(isolated_environment(path))
        from backend.infrastructure.model_services import Models

        self.chat = Models()
        await self.chat.remote.aclose()
        self.addAsyncCleanup(self.chat.close)
        self.chat.key = "test"
        self.budget = RequestBudget(2)
        self.sent = []
        self.chat.remote = httpx.AsyncClient(
            transport=httpx.MockTransport(self.reply),
            trust_env=False,
        )
        self.models = MeasuredModels(self.chat, self.chat, budget=self.budget)

    def reply(self, request):
        self.sent.append(request.url.path)
        if len(self.sent) == 1:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "id": "example",
                "object": "chat.completion",
                "created": 1,
                "model": "synthetic",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": '{"total":3350}'},
                    }
                ],
                "usage": {
                    "total_tokens": 70,
                    "prompt_tokens": 60,
                    "completion_tokens": 10,
                },
            },
        )

    async def test_retries_count_against_budget(self):
        value = await self.models.direct_price({"example": True})
        self.assertEqual(value, {"total": 3350})
        self.assertEqual(
            self.models.counters(),
            {"model_calls": 1, "tool_calls": 0, "total_tokens": 70},
        )
        self.assertEqual(self.budget.sent, 2)
        with self.assertRaises(StopRun):
            await self.models.single_pass({"example": True})
        self.assertEqual(self.sent, ["/chat/completions"] * 2)

    async def test_budget_cannot_be_overrun_by_a_retry(self):
        self.budget.limit = 1
        with self.assertRaises(StopRun):
            await self.models.direct_price({})
        self.assertEqual(self.sent, ["/chat/completions"])

    async def test_reject_unexpected_host(self):
        self.chat.deepseek = "https://example.invalid"
        with self.assertRaises(StopRun):
            await self.models.direct_price({})
        self.assertEqual(self.sent, [])
