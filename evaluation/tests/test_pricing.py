"""Price benchmark contracts, including the distinction between refusal and failure."""

import json
import os
import tempfile
import unittest
from itertools import cycle
from pathlib import Path
from unittest.mock import AsyncMock, patch

from evaluation import pricing


class PricingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(
                os.environ,
                {"PYTHON_DOTENV_DISABLED": "1", "PROCUREMENT_STORAGE_KEY": ""},
            )
        )
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))

    async def test_real_rules_and_naive_baseline(self):
        models = AsyncMock()
        models.direct_price.return_value = NotImplemented
        result = await pricing.evaluate(models, self.work)
        self.assertEqual(list(self.work.iterdir()), [])
        self.assertTrue(result["passed"])
        self.assertIsNone(result["direct"])
        self.assertEqual(result["rules"]["correct"], result["case_count"])
        self.assertEqual(result["count_accuracy"], 1)
        self.assertEqual(result["sample_accuracy"], 1)
        self.assertEqual(result["naive"]["false_quotes"], result["unanswerable"])
        self.assertGreater(result["rules"]["accuracy"], result["naive"]["accuracy"])
        rows = {row["id"]: row for row in result["cases"]}
        self.assertEqual(rows["P02"]["rules_total"], 1000.10)
        self.assertEqual(rows["P07"]["rules_total"], 3312)
        self.assertEqual(rows["P07"]["naive_total"], 3120)
        self.assertEqual(rows["P09"]["actual_samples"], ["Q2", "Q3", "Q4"])
        self.assertEqual(rows["P13"]["rules_total"], 300.99)
        self.assertIsNone(rows["P14"]["rules_total"])
        self.assertEqual(rows["P14"]["actual_samples"], ["Q3", "QD"])
        self.assertIn("重复样本", rows["P14"]["excluded"][0]["reason"])
        self.assertIsNone(rows["P14"]["direct_ok"])
        json.dumps(result, allow_nan=False)

    async def test_explicit_abstention_and_no_gold_labels_in_model_input(self):
        models = AsyncMock()
        models.direct_price.return_value = {"total": None}
        result = await pricing.evaluate(models, self.work)
        self.assertEqual(result["direct"]["correct"], result["unanswerable"])
        self.assertEqual(result["direct"]["amount_accuracy"], 0)
        self.assertEqual(result["direct"]["abstention_accuracy"], 1)
        self.assertEqual(models.direct_price.await_count, result["case_count"])
        for call in models.direct_price.await_args_list:
            payload = call.args[0]
            self.assertEqual(
                set(payload), {"instructions", "as_of", "minimum", "item", "quotes"}
            )
            self.assertNotIn("expected_", json.dumps(payload))

    async def test_errors_and_invalid_replies_never_earn_abstention_credit(self):
        samples = [
            None,
            {},
            {"total": True},
            {"total": "null"},
            {"total": float("nan")},
            {"total": float("inf")},
            RuntimeError("must-not-be-logged"),
        ]
        models = AsyncMock()
        models.direct_price.side_effect = cycle(samples)
        result = await pricing.evaluate(models, self.work)
        self.assertEqual(result["direct"]["correct"], 0)
        self.assertEqual(result["direct"]["errors"], result["case_count"])
        self.assertEqual(result["direct"]["abstention_accuracy"], 0)
        self.assertNotIn("must-not-be-logged", json.dumps(result, allow_nan=False))

    async def test_provider_budget_signal_aborts_immediately(self):
        class BudgetLimit(BaseException):
            pass

        models = AsyncMock()
        models.direct_price.side_effect = BudgetLimit
        with self.assertRaises(BudgetLimit):
            await pricing.evaluate(models, self.work)
        self.assertEqual(models.direct_price.await_count, 1)

    async def test_count_regression_fails_even_when_total_is_correct(self):
        original = pricing._rules

        def wrong_count(payload):
            total, count, excluded, samples = original(payload)
            return total, count + 1, excluded, samples

        with patch.object(pricing, "_rules", side_effect=wrong_count):
            result = await pricing.evaluate(None, self.work)
        self.assertEqual(result["rules"]["accuracy"], 1)
        self.assertEqual(result["count_accuracy"], 0)
        self.assertFalse(result["passed"])

    async def test_stale_sample_with_same_total_and_count_fails(self):
        from backend.domain import procurement_rules

        calculate = procurement_rules.calculate_prices

        def replace_latest(*args, **kwargs):
            result = calculate(*args, **kwargs)
            # P09 retains A's June 23 quote (Q2), not its June 1 quote (Q1).
            # Simulate incorrect provenance without altering the computed price.
            for row in result["lines"][0]["rows"]:
                if row["entity_id"] == "A" and row["quote_date"] == "2026-06-23":
                    row["sample_id"] = "Q1"
            return result

        with patch.object(
            procurement_rules, "calculate_prices", side_effect=replace_latest
        ):
            result = await pricing.evaluate(None, self.work)
        case = next(row for row in result["cases"] if row["id"] == "P09")
        self.assertEqual(case["expected_samples"], ["Q2", "Q3", "Q4"])
        self.assertEqual(case["actual_samples"], ["Q1", "Q3", "Q4"])
        self.assertEqual(result["rules"]["accuracy"], 1)
        self.assertEqual(result["count_accuracy"], 1)
        self.assertAlmostEqual(result["sample_accuracy"], 1 - 1 / result["case_count"])
        self.assertFalse(result["passed"])
