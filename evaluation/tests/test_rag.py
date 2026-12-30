"""Hand-derived metric checks and a real SQLite retrieval round trip."""

import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evaluation import rag


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "PYTHON_DOTENV_DISABLED": "1",
                    "PROCUREMENT_STORAGE_KEY": "",
                },
            )
        )
        self.work = Path(self.enterContext(TemporaryDirectory()))

    def test_macro_scores_include_missed_queries_and_use_fixed_k(self):
        def case(gold, hits, evidence, latency, group=None, access=None):
            return {
                "expected": gold,
                "retrieved": hits,
                "evidence_hits": evidence,
                "latency_ms": latency,
                "access_status": access,
                "negative_type": group,
                "status": "found" if hits else (access or "no_hits"),
            }

        rows = [
            case(["A", "B"], ["C", "A", "B"], ["A"], 4),
            case(["C"], [], [], 3),
            case([], [], [], 6, "access", "forbidden"),
            case([], ["X"], [], 1, "access", "no_hits"),
            case([], [], [], 3, "hard"),
            case([], ["C"], [], 4, "semantic"),
            case([], ["A"], [], 2, "semantic"),
        ]
        metrics = rag._summarize(rows, {"A", "B", "C"})
        self.assertEqual(metrics["recall_at_1"], 0)
        self.assertEqual(metrics["recall_at_3"], 0.5)
        self.assertAlmostEqual(metrics["precision_at_3"], 1 / 3, places=6)
        self.assertEqual(metrics["precision_at_5"], 0.2)
        self.assertEqual(metrics["mrr_at_5"], 0.25)
        self.assertEqual(metrics["evidence_recall_at_5"], 0.25)
        self.assertAlmostEqual(metrics["no_hit_accuracy"], 1 / 3, places=6)
        self.assertEqual(metrics["hard_no_hit_accuracy"], 1)
        self.assertEqual(metrics["semantic_no_hit_accuracy"], 0)
        self.assertEqual(metrics["forbidden_hits"], 1)
        self.assertEqual(metrics["access_checks_passed"], 1)
        self.assertEqual(metrics["p95_ms"], 6)

    def test_bad_gold_does_not_become_a_silent_miss(self):
        corpus = json.loads(rag.DATASET.read_text(encoding="utf-8"))
        query = next(q for q in corpus["queries"] if q["kind"] == "policy")
        for identifier, quote in (
            ("D01", "不存在的证据"),
            ("A01", "仅供管理员查阅"),
            ("X01", "其他组织"),
            ("UNKNOWN", "资料不存在"),
        ):
            query["expected"] = {identifier: quote}
            with self.subTest(document=identifier), self.assertRaises(ValueError):
                rag._validate(corpus)

    def test_retrieval_has_independent_indexes_and_denies_restricted_docs(self):
        class ObservedEmbeddings(rag.LexicalEmbeddings):
            async def embed(inner, texts):
                for text in texts:
                    self.assertNotIn("仅供管理员查阅", text)
                    self.assertNotIn("其他组织的办公设备", text)
                return await super().embed(texts)

        with patch("httpx.AsyncClient.send", side_effect=AssertionError("network")):
            report = asyncio.run(rag.evaluate(ObservedEmbeddings(), self.work))
        self.assertEqual(list(self.work.iterdir()), [])
        self.assertGreaterEqual(report["positive_queries"], 15)
        self.assertEqual(report["negative_queries"], 8)
        self.assertEqual(report["hard_queries"], 2)
        self.assertEqual(report["semantic_queries"], 6)
        self.assertEqual(report["access_queries"], 2)
        self.assertEqual(
            report["queries"],
            report["positive_queries"]
            + report["negative_queries"]
            + report["access_queries"],
        )
        variants = {v["name"]: v for v in report["variants"]}
        self.assertEqual(
            set(variants),
            {f"{m}/{s}" for s in rag.SPLITS for m in ("hybrid", "vector")},
        )
        self.assertEqual(len({v["chunks"] for v in variants.values()}), 3)
        for result in variants.values():
            self.assertEqual(result["forbidden_hits"], 0)
            self.assertEqual(result["access_checks"], 2)
            self.assertEqual(result["access_checks_passed"], 2)
            self.assertEqual(len(result["cases"]), report["queries"])
            for row in result["cases"]:
                self.assertTrue(set(row["evidence_hits"]) <= set(row["retrieved"]))
                self.assertTrue(set(row["evidence_hits"]) <= set(row["expected"]))
        cases = {c["id"]: c for c in variants["hybrid/current"]["cases"]}
        self.assertEqual(set(cases["s1"]["retrieved"]), {"S01", "S02"})
        self.assertEqual(cases["a1"]["status"], "forbidden")
        self.assertEqual(cases["a2"]["status"], "no_hits")
        self.assertEqual(
            {row["id"] for row in cases.values() if row["negative_type"] == "semantic"},
            {"n3", "n4", "n5", "n6", "n7", "n8"},
        )
        json.dumps(report, allow_nan=False)

    def test_cutoff_replays_only_policy_questions_and_keeps_equal_scores(self):
        good = {
            "kind": "policy",
            "expected": ["A"],
            "retrieved": ["A", "B"],
            "scores": [0.55, 0.35],
            "evidence_hits": ["A"],
            "negative_type": None,
        }
        unmatched = {
            **good,
            "negative_type": "semantic",
            "expected": [],
            "scores": [0.45, 0.35],
            "evidence_hits": [],
        }
        rows = rag.policy_cutoffs(
            [
                good,
                unmatched,
                {**unmatched, "negative_type": "access"},
                {**good, "kind": "supplier"},
            ]
        )
        by_score = {row["threshold"]: row for row in rows}
        self.assertEqual(by_score[0.45]["false_hits"], 1)
        self.assertEqual(by_score[0.55]["false_hits"], 0)
        self.assertEqual(by_score[0.55]["evidence_recall"], 1)
        self.assertEqual(by_score[0.6]["evidence_recall"], 0)
        self.assertEqual(by_score[0.6]["positive_count"], 1)

    def test_version_change_is_an_error_and_discards_temporary_index(self):
        class DriftingEmbeddings(rag.LexicalEmbeddings):
            version = 0

            async def embedding_id(self):
                self.version += 1
                return f"test-{self.version}"

        with self.assertRaisesRegex(RuntimeError, "BGE_VERSION_CHANGED"):
            asyncio.run(rag.evaluate(DriftingEmbeddings(), self.work))
        self.assertEqual(list(self.work.iterdir()), [])

    def test_inherited_key_is_rejected_before_sqlite_initialization(self):
        with patch.dict(os.environ, {"PROCUREMENT_STORAGE_KEY": "fixture"}):
            with self.assertRaises(RuntimeError):
                asyncio.run(rag.evaluate(rag.LexicalEmbeddings(), self.work))
        self.assertEqual(list(self.work.iterdir()), [])
