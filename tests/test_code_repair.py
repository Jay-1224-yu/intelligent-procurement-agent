import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import AsyncMock

from backend.monitoring.code_agent import CodeAgent, LOGS, candidate, context, guard_patch, locate
from backend.monitoring.code_jobs import check_release, enqueue, job, process_next, publish, rollback
from backend.monitoring.code_sandbox import digest, source_tree
from backend.monitoring.rules import probe_result, log_incident
from backend.monitoring.settings import MonitorSettings
from backend.monitoring.storage import MonitorStore


SOURCE = b'def _domain(event_name, logger):\n    return logger.rsplit(".", 1)[-1] or "other"\n'
PLAN = {"mode": "null_guard", "args": ["", None], "kwargs": {}, "expected": "other", "reason": "日志缺失来源"}


class CodeRepairTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.directory = self.root / "monitor"
        self.path = self.root / LOGS
        self.path.parent.mkdir()
        self.path.write_bytes(SOURCE)
        self.store = self.enterContext(MonitorStore(self.directory))
        self.settings = MonitorSettings()
        self.stack = f'  File "{self.path}", line 2, in _domain\nAttributeError: missing'
        identifier = self.store.record("api", "HTTP_5XX", "异常", {"stack": self.stack})
        self.key = identifier, 1
        enqueue(self.store, identifier, self.stack, self.root)
        self.site = locate(self.stack, self.root)
        self.agent = CodeAgent()
        self.agent.propose = AsyncMock(return_value=PLAN)

    def entry(self):
        return job(self.store, self.key)

    async def prepare(self, auto=True, proposal=PLAN):
        calls = []
        def run(files, case=None):
            calls.append(case)
            if files[LOGS] == SOURCE:
                return "reproduced", "reproduced"
            return "passed", "passed"
        self.agent.propose.return_value = proposal
        solve = self.agent.solve
        async def isolated(files, site, progress):
            return await solve(files, site, progress, run)
        self.agent.solve = isolated
        await process_next(self.directory, MonitorSettings(code_auto_publish=auto), self.root, self.agent)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0], calls[1])
        self.assertIsNone(calls[2])

    def test_log_detection_and_project_boundaries(self):
        self.assertIsNone(locate(self.stack.replace(str(self.path), "/outside/backend/runtime_logs.py"), self.root))
        self.assertIsNone(locate(self.stack.replace(str(self.path), "../secret.py"), self.root))
        record = {"event": "http.request", "fields": {"status": 500,
                  "exc": '  File "backend/services/approvals.py", line 12, in approve\nTypeError: invalid'}}
        identifier = log_incident(self.store, record, self.settings)
        self.assertEqual(self.store.incident(identifier)["code_repair"]["state"], "manual")
        self.assertNotIn("monitor/monitor.key", source_tree(self.root))
        self.assertNotIn("bundle", self.store.incident(self.key[0])["code_repair"])

    def test_edit_cannot_modify_function_signature_or_other_functions(self):
        info = context(source_tree(self.root), self.site)
        for before, after in (("logger):", "user):"), ('or "other"', 'or "other"\n\ndef extra(): pass')):
            with self.assertRaises(ValueError):
                candidate(SOURCE, info, {"mode": "replace", "before": before, "after": after})

    async def test_baseline_must_reproduce_and_retry_is_bounded(self):
        def passing(*args):
            return "passed", "passed"
        result = await self.agent.solve(source_tree(self.root), self.site, lambda *a: None, passing)
        self.assertIsNone(result)
        self.assertEqual(self.agent.propose.await_count, 3)
        self.assertEqual(self.path.read_bytes(), SOURCE)

    async def test_retry_preserves_case_and_rejects_regression(self):
        baseline, cases = [], []
        def failing(files, case=None):
            if files[LOGS] == SOURCE:
                baseline.append(case)
                return "reproduced", "reproduced"
            if case:
                cases.append(case)
                return "passed", "passed"
            return "failed", "existing test failed"
        self.agent.propose.side_effect = [PLAN, {**PLAN, "expected": "changed"}, PLAN]
        self.assertIsNone(await self.agent.solve(source_tree(self.root), self.site, lambda *a: None, failing))
        self.assertEqual(len(baseline), 1)
        self.assertEqual(cases, baseline * 3)
        self.assertEqual(self.path.read_bytes(), SOURCE)

    async def test_only_fixed_guard_auto_publishes_and_recurrence_rolls_back(self):
        await self.prepare()
        self.assertEqual(self.entry()["state"], "staged")
        self.assertEqual(self.path.read_bytes(), guard_patch(SOURCE, "_domain"))
        now = time.time()+1
        (self.directory/"backend-heartbeat.json").write_text(json.dumps({
            "at": now, "code_versions": {LOGS: digest(self.path.read_bytes())}}))
        probe_result(self.store, "backend", True, {}, self.settings, now)
        check_release(self.store, self.root, now)
        self.assertEqual(self.entry()["state"], "verifying")
        self.store.record("api", "HTTP_5XX", "再次异常", {}, at=now+1)
        check_release(self.store, self.root, now+2)
        self.assertEqual(self.entry()["state"], "rolled_back")
        self.assertEqual(self.path.read_bytes(), SOURCE)

    async def test_general_patch_requires_exact_approval_and_protects_later_edits(self):
        await self.prepare(proposal={**PLAN, "mode": "replace", "before": "logger.rsplit", "after": '(logger or "").rsplit'})
        entry = self.entry()
        self.assertEqual(entry["state"], "review")
        sha = entry["report"]["sha"]
        for version, auto in ((sha, True), ("wrong", False)):
            with self.assertRaises(ValueError):
                publish(self.store, self.key, version, self.root, automatic=auto)
        publish(self.store, self.key, sha, self.root)
        self.path.write_bytes(SOURCE+b"# later\n")
        rollback(self.store, self.key, self.root)
        self.assertEqual(self.entry()["state"], "conflict")
        self.assertEqual(self.path.read_bytes(), SOURCE+b"# later\n")

    async def test_approval_invalidated_by_test_changes(self):
        await self.prepare(False)
        (self.root/"tests").mkdir()
        (self.root/"tests"/"new_test.py").write_text("# added")
        with self.assertRaises(ValueError):
            publish(self.store, self.key, self.entry()["report"]["sha"], self.root)
        self.assertEqual(self.path.read_bytes(), SOURCE)

    async def test_queue_dedup_and_human_intervention(self):
        enqueue(self.store, self.key[0], self.stack, self.root)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM code_jobs").fetchone()[0], 1)
        self.store.action(self.key[0], "acknowledge", "admin")
        await process_next(self.directory, self.settings, self.root, self.agent)
        self.agent.propose.assert_not_awaited()
        self.assertEqual(self.entry()["state"], "manual")

    async def test_activation_timeout_restores_original(self):
        await self.prepare()
        check_release(self.store, self.root, time.time()+150)
        self.assertEqual(self.entry()["state"], "rolled_back")
        self.assertEqual(self.path.read_bytes(), SOURCE)
