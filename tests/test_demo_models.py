"""Exercise the real procurement workflow with only simulated model responses."""

import asyncio
import os
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.demo import DEMO_ACCOUNTS, DEMO_REQUEST, DemoModels, seed_demo
from backend.infrastructure.database import Store
from backend.services.business import Procurement


class OfflineScenarioTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.password = secrets.token_urlsafe()
        self.enterContext(patch.dict(os.environ, {"PROCUREMENT_STORAGE_KEY": ""}))

    def open_example(self):
        self.enterContext(
            patch(
                "httpx.AsyncClient.send",
                side_effect=AssertionError("Unexpected network request"),
            )
        )
        self.example = seed_demo(self.directory, self.password)
        store = Store(self.directory)
        self.addCleanup(store.db.close)
        self.core = Procurement(store, DemoModels())
        self.buyer = self.login("demo-buyer")

    def login(self, account):
        _, user = self.core.store.login(account, self.password, "localhost")
        self.assertEqual(user["role"], DEMO_ACCOUNTS[account][0])
        return user

    def drain(self):
        async def run():
            while await self.core.run_once():
                pass

        asyncio.run(run())

    def test_seed_rejects_existing_data_and_inherited_key(self):
        with patch.dict(os.environ, {"PROCUREMENT_STORAGE_KEY": "inherited"}):
            with self.assertRaises(RuntimeError):
                seed_demo(self.directory, self.password)
        self.assertFalse(list(self.directory.iterdir()))
        marker = self.directory / "existing.txt"
        marker.write_text("preserve", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            seed_demo(self.directory, self.password)
        self.assertEqual(list(self.directory.iterdir()), [marker])
        self.assertEqual(marker.read_text(encoding="utf-8"), "preserve")

    def test_seeded_report_evidence_and_two_stage_approval(self):
        self.open_example()
        task = self.core.dashboard(self.buyer)["tasks"][0]
        self.assertEqual(task["input"]["raw"], DEMO_REQUEST)
        self.assertEqual((task["state"], task["stage"]), ("pending", "leader"))
        self.assertEqual([node["status"] for node in task["nodes"]], ["ok"] * 5)
        _, report, _ = self.core.report(self.buyer, self.example, 1)
        self.assertEqual(report["nodes"]["2"]["data"]["total"], 33500)
        self.assertEqual(report["nodes"]["4"]["data"]["validation"]["status"], "passed")
        for step in ("1", "2", "3"):
            findings = report["nodes"][step]["data"]["agent_review"]["findings"]
            self.assertEqual(len(findings), 3)
            for finding in findings:
                self.assertIn(finding["document_id"], report["evidence"])
        for stage, expected in (("leader", "pending"), ("finance", "approved")):
            user = self.login("demo-" + stage)
            result = self.core.review_action(
                user,
                self.example,
                "approve",
                {"version": 1, "stage": stage, "checked": True},
            )
            self.assertEqual(result["state"], expected)
        self.assertEqual(
            self.core.dashboard(self.login("demo-proc"))["tasks"][0]["purchase"][
                "status"
            ],
            "queued",
        )
        self.login("demo-admin")

    def test_changed_quantity_and_unsupported_purchase_do_not_replay_sample(self):
        self.open_example()
        task = self.core.submit(
            self.buyer, DEMO_REQUEST.replace("100 把", "80 把"), "smaller"
        )
        other = self.core.submit(self.buyer, "采购 3 台服务器", "unsupported")
        with self.assertLogs("procurement.worker", level="ERROR"):
            self.drain()
        _, report, _ = self.core.report(self.buyer, task["id"], 1)
        self.assertEqual(report["nodes"]["2"]["data"]["total"], 26800)
        unsupported = self.core.task_data(
            self.buyer, self.core.task(self.buyer, other["id"])
        )
        self.assertEqual(unsupported["error"]["code"], "DEMO_SCENARIO")
        self.assertEqual(unsupported["versions"], [])

    def test_missing_specification_requires_applicant_confirmation(self):
        self.open_example()
        task_id = self.core.submit(self.buyer, "采购 100 把办公椅", "clarification")[
            "id"
        ]
        self.drain()
        pending = self.core.task(self.buyer, task_id)
        self.assertEqual(pending["state"], "clarify")
        revision = self.core.task_data(self.buyer, pending)["clarificationRevision"]
        reference = asyncio.run(
            self.core.clarification_reference(self.buyer, task_id, revision)
        )
        spec = reference["options"][0]["spec"]
        self.core.task_action(
            self.buyer,
            task_id,
            "supplement",
            {"raw": f"明细 1（办公椅） · 关键规格：{spec}"},
        )
        self.drain()
        self.assertEqual(self.core.task(self.buyer, task_id)["state"], "pending")
