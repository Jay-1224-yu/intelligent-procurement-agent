"""The scores must reject altered facts, tool failures and missing answers."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from evaluation import agents
from evaluation.providers import MeasuredModels, StopRun, isolated_environment


class AgentBenchmarks(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(isolated_environment(self.directory))
        self.dataset = json.loads(agents.DATASET.read_text(encoding="utf-8"))

    def test_production_flow_offline(self):
        from backend.demo import DemoModels

        models = MeasuredModels(DemoModels(), DemoModels())
        with patch(
            "httpx.AsyncClient.send",
            side_effect=AssertionError("Unexpected network request"),
        ):
            summary = asyncio.run(agents.evaluate(models, self.directory / "agents"))
        self.assertIsNone(summary["single_pass"])
        self.assertIsNone(summary["metrics"]["total_tokens"])
        self.assertEqual(summary["metrics"]["passed"], len(self.dataset["cases"]))
        self.assertGreater(summary["counts"]["risks"][0], 0)
        self.assertEqual(summary["counts"]["risks"][1:], [0, 0])
        self.assertEqual(summary["counts"]["fields"], [72, 72])
        self.assertEqual(summary["counts"]["amounts"], [10, 10])
        self.assertEqual(summary["counts"]["states"], [12, 12])
        self.assertEqual(summary["counts"]["blocking"], [12, 12])
        self.assertEqual(summary["counts"]["clarifications"], [2, 2])
        self.assertEqual(summary["counts"]["invalid_findings"], 0)
        for metric in ("state_accuracy", "blocking_accuracy", "clarification_accuracy"):
            self.assertEqual(summary["metrics"][metric], 1)
        self.assertEqual(summary["counts"]["tools"], [52, 52])
        self.assertEqual(summary["counts"]["finishes"], [52, 52])
        self.assertEqual(summary["metrics"]["tool_calls"], 104)
        self.assertGreater(summary["counts"]["citations"][1], 0)
        self.assertEqual(summary["counts"]["unsupported"][0], 0)
        self.assertGreater(summary["counts"]["unsupported"][1], 0)
        rows = {r["id"]: r["actual"] for r in summary["cases"]}
        self.assertTrue(rows["A08"]["blocking"])
        self.assertIsNone(rows["A09"]["total"])
        self.assertEqual(rows["A10"]["total"], 169875)
        self.assertEqual(rows["A12"]["state"], "clarify")
        self.assertIsNone(rows["A12"]["total"])

    def test_reject_existing_storage(self):
        sentinel = self.directory / "storage.key"
        sentinel.write_bytes(b"preserve")
        with self.assertRaises(FileExistsError):
            asyncio.run(agents.evaluate(None, self.directory))
        self.assertEqual(sentinel.read_bytes(), b"preserve")
        self.assertEqual(list(self.directory.iterdir()), [sentinel])

    def test_null_price_requires_explicit_abstention_and_completed_task(self):
        gold = self.dataset["cases"][4]["expected"]
        self.assertIsNone(gold["total"])
        self.assertEqual(agents._compare(gold, gold)[1], [1, 1])
        for wrong in (
            {"state": "pending"},
            {"state": "failed", "total": None},
            {"state": "pending", "total": 0},
        ):
            fields, amounts, _ = agents._compare(wrong, gold)
            self.assertEqual(fields, [0, 6])
            self.assertEqual(amounts, [0, 1])

    def test_failed_workflow_does_not_earn_points_from_empty_fields(self):
        row = agents._result(
            {"state": "failed"},
            {"nodes": {}, "evidence": {}},
            self.dataset["cases"][0],
            {},
            1,
        )
        self.assertFalse(row["passed"])
        self.assertFalse(row["completed"])
        self.assertEqual(row["counts"]["fields"], [0, 6])
        self.assertEqual(row["counts"]["amounts"], [0, 1])
        self.assertEqual(row["counts"]["risks"], [0, 0, 2])
        self.assertEqual(row["counts"]["blocking"], [0, 1])
        self.assertEqual(row["counts"]["states"], [0, 1])

    def test_clarification_must_not_include_a_price(self):
        case = self.dataset["cases"][-1]
        node = {
            "data": {
                "lines": [{"name": "办公椅"}],
                "total": 500,
                "agent_review": {
                    "journal": [
                        {"tool": "validate_demand", "status": "validated"},
                        {"tool": "finish_review", "status": "limited"},
                    ],
                    "findings": [],
                },
            }
        }
        run = {"nodes": {"0": node}, "evidence": {}}
        row = agents._result({"state": "clarify"}, run, case, {}, 1)
        self.assertEqual(row["counts"]["states"], [1, 1])
        self.assertEqual(row["counts"]["clarifications"], [0, 1])
        self.assertEqual(row["counts"]["amounts"], [0, 0])
        self.assertFalse(row["completed"])
        self.assertFalse(row["passed"])
        self.assertIn("澄清时不应给出总价", row["issues"])
        self.assertTrue(
            agents._result(
                {"state": "clarify"},
                {
                    "nodes": {"0": {"data": {**node["data"], "total": None}}},
                    "evidence": {},
                },
                case,
                {},
                1,
            )["passed"]
        )

    def test_rejected_tools_bad_quotes_and_unsupported_facts(self):
        docs = {
            "D": {
                "body": "报价单含税含运",
                "visibility": "shared",
                "model_allowed": True,
            }
        }
        review = {
            "journal": [
                {"tool": "read_evidence", "status": "found"},
                {"tool": "read_evidence", "status": "rejected"},
                {
                    "tool": "finish_review",
                    "status": "rejected",
                    "invalid_findings": [{"index": 0}, {"index": 2}],
                },
                {
                    "tool": "finish_review",
                    "status": "rejected",
                    "invalid_findings": [{"index": 1}],
                },
                {"tool": "finish_review", "status": "complete"},
            ],
            "findings": [
                {"document_id": "D", "quote": "含税含运"},
                {"document_id": "D", "quote": "不含税运"},
                {"document_id": "MISSING", "quote": "含税含运"},
            ],
        }
        nodes = {
            "2": {
                "data": {
                    "agent_review": review,
                    "total": 50,
                    "lines": [{"rows": [{"evidence": "MISSING"}]}],
                }
            },
            "4": {
                "data": {
                    "agent_review": {"journal": [], "findings": []},
                    "supplier_order": ["UNKNOWN"],
                }
            },
        }
        counts = agents._grounding(nodes, {"D": {"rev": 1}}, docs, 1, {"total": 35})
        self.assertEqual(counts["tools"], [1, 2])
        self.assertEqual(counts["finishes"], [1, 3])
        self.assertEqual(counts["invalid_findings"], 3)
        self.assertEqual(counts["citations"], [1, 3])
        self.assertEqual(counts["unsupported"], [3, 3])
        outdated = agents._grounding(nodes, {"D": {"rev": 1}}, docs, 2, {"total": 35})
        self.assertEqual(outdated["citations"], [0, 3])

    def test_single_pass_rejects_incomplete_or_ill_typed_answers(self):
        from datetime import date
        from unittest.mock import AsyncMock, Mock

        case = self.dataset["cases"][4]
        gold = case["expected"]
        self.assertIsNone(gold["total"])
        model = Mock()
        model.counters.return_value = {
            "model_calls": 1,
            "tool_calls": 0,
            "total_tokens": None,
        }
        missing_top = [
            {k: v for k, v in gold.items() if k != omitted} for omitted in gold
        ]
        missing_field = [
            {
                **gold,
                "fields": {k: v for k, v in gold["fields"].items() if k != omitted},
            }
            for omitted in agents.FIELDS
        ]
        malformed = [
            {**gold, "state": "invalid"},
            {**gold, "total": True},
            {**gold, "total": float("inf")},
            {**gold, "blocking": 0},
            {**gold, "risks": ["bad_risk"]},
            {**gold, "risks": "missing_price"},
            {**gold, "risks": [{}]},
            {**gold, "fields": {**gold["fields"], "quantity": "30"}},
            {**gold, "fields": {**gold["fields"], "spec": False}},
        ]
        rows = []
        for output in [*missing_top, *missing_field, *malformed]:
            with self.subTest(output=output):
                model.single_pass = AsyncMock(return_value=output)
                row = asyncio.run(
                    agents._single_pass(model, case, {}, date(2026, 1, 1))
                )
                rows.append(row)
                self.assertTrue(row["error"])
                self.assertEqual(row["amounts"], [0, 1])
                self.assertEqual(row["fields"], [0, 6])
                self.assertEqual(row["states"], [0, 1])
                self.assertEqual(row["blocking"], [0, 1])
                self.assertEqual(row["risks"], [0, 0, 1])
        summary = agents._summary(rows)
        self.assertEqual(summary["metrics"]["invalid_responses"], len(rows))
        self.assertEqual(summary["counts"]["invalid_responses"], len(rows))
        self.assertEqual(summary["metrics"]["risk_recall"], 0)
        self.assertIsNone(summary["metrics"]["risk_precision"])

    def test_single_pass_decision_metrics_separate_risk_and_clarification(self):
        from datetime import date
        from unittest.mock import AsyncMock, Mock

        model = Mock()
        model.counters.return_value = {
            "model_calls": 1,
            "tool_calls": 0,
            "total_tokens": None,
        }
        rows = []
        for index, changes in (
            (0, {"risks": ["delivery_unverified", "budget_over"], "blocking": True}),
            (-2, {"total": 100}),
            (-1, {}),
        ):
            case = self.dataset["cases"][index]
            model.single_pass = AsyncMock(return_value={**case["expected"], **changes})
            rows.append(
                asyncio.run(agents._single_pass(model, case, {}, date(2026, 1, 1)))
            )
        summary = agents._summary(rows)
        self.assertEqual(summary["counts"]["amounts"], [1, 1])
        self.assertEqual(summary["counts"]["risks"], [1, 1, 1])
        metrics = summary["metrics"]
        self.assertEqual(metrics["invalid_responses"], 0)
        self.assertEqual(metrics["state_accuracy"], 1)
        self.assertEqual(metrics["clarification_accuracy"], 0.5)
        self.assertAlmostEqual(metrics["blocking_accuracy"], 2 / 3)
        self.assertEqual(metrics["risk_precision"], 0.5)
        self.assertEqual(metrics["risk_recall"], 0.5)

    def test_comparator_has_no_labels_and_propagates_budget_stop(self):
        from datetime import date

        case = self.dataset["cases"][0]
        today = date(2026, 1, 2)
        docs = agents._sources(self.dataset["suppliers"], case["changes"], today)
        docs["hidden"] = {"visibility": "shared", "model_allowed": False}

        class Comparator:
            calls = 0
            result = None

            def counters(self):
                return {
                    "model_calls": self.calls,
                    "total_tokens": 5 * self.calls,
                    "tool_calls": 0,
                }

            async def single_pass(self, payload):
                self.calls += 1
                self.payload = payload
                if isinstance(self.result, BaseException):
                    raise self.result
                return self.result

        model = Comparator()
        model.result = case["expected"]
        baseline = asyncio.run(agents._single_pass(model, case, docs, today))
        self.assertEqual(set(model.payload), {"request", "documents", "rules", "date"})
        self.assertNotIn("hidden", [doc["id"] for doc in model.payload["documents"]])
        self.assertEqual(baseline["fields"], [6, 6])
        self.assertEqual(baseline["amounts"], [1, 1])
        self.assertEqual(baseline["total_tokens"], 5)
        model.result = ValueError("private-provider-detail")
        failed = asyncio.run(agents._single_pass(model, case, docs, today))
        self.assertNotIn("private-provider-detail", str(failed))
        self.assertTrue(failed["error"])
        self.assertEqual(failed["fields"], [0, 6])
        self.assertEqual(failed["amounts"], [0, 1])
        model.result = StopRun()
        with self.assertRaises(StopRun):
            asyncio.run(agents._single_pass(model, case, docs, today))
