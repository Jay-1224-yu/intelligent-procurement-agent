import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import json
import hashlib
import hmac
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from fastapi.testclient import TestClient
import httpx

from backend.api.server import make_app
from backend.infrastructure.database import Store
from backend.monitoring.agent import DiagnosticAgent
from backend.monitoring.api import deliver_inbox
from backend.monitoring.collector import LogCollector, ProbeCollector, http_probe
from backend.monitoring.launcher import start_monitor_if_needed
from backend.monitoring.rules import coalesce_errors, inspect_runs, log_incident, probe_result
from backend.monitoring.runner import Monitor, single_monitor
from backend.monitoring.settings import MonitorSettings
from backend.monitoring.storage import MonitorStore
from backend.settings import PROJECT_ROOT
from tests.test_workbench import FixtureModels, PASSWORD


class MonitorStartupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name) / "monitor"
        self.enterContext(mock.patch.dict(os.environ, {
            "MONITOR_DIR": str(self.directory), "PROCUREMENT_DATA_DIR": temp.name,
            "DATABASE_BACKEND": "sqlite", "VECTOR_BACKEND": "mysql",
        }))
        os.environ.pop("MONITOR_AUTOSTART", None)
        self.spawn = self.enterContext(mock.patch("backend.monitoring.launcher.subprocess.Popen"))
        self.spawn.return_value.wait.return_value = 0

    def test_default_start_uses_project_interpreter_even_with_recent_dead_heartbeat(self):
        with MonitorStore(self.directory) as store:
            store.put("heartbeat", {"at": time.time()})
        with TestClient(make_app(model_factory=FixtureModels, autostart_monitor=True)) as client:
            self.assertEqual(client.get("/api/health").status_code, 200)
        self.spawn.assert_called_once()
        args, options = self.spawn.call_args
        self.assertEqual(args[0], [sys.executable, "-m", "scripts.monitor"])
        self.assertEqual(options["cwd"], PROJECT_ROOT)
        self.assertEqual(options["env"]["MONITOR_DIR"], str(self.directory))
        if os.name == "nt":
            self.assertEqual(options["creationflags"], subprocess.CREATE_NO_WINDOW)
        else:
            self.assertTrue(options["start_new_session"])

    def test_live_lock_skips_launch_even_without_heartbeat(self):
        with single_monitor(self.directory):
            start_monitor_if_needed(self.directory)
        self.spawn.assert_not_called()
        start_monitor_if_needed(self.directory)
        self.spawn.assert_called_once()

    def test_disable_and_isolated_app_do_not_launch(self):
        with mock.patch.dict(os.environ, {"MONITOR_AUTOSTART": "false"}):
            start_monitor_if_needed(self.directory)
        with TestClient(make_app(self.directory.parent, FixtureModels, autostart_monitor=True)):
            pass
        self.spawn.assert_not_called()

    def test_spawn_failure_does_not_block_api(self):
        self.spawn.side_effect = OSError("cannot start")
        with self.assertLogs("procurement.monitor.launcher", logging.ERROR):
            with TestClient(make_app(model_factory=FixtureModels, autostart_monitor=True)) as client:
                self.assertEqual(client.get("/api/health").status_code, 200)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = MonitorStore(self.temp.name)
        self.addCleanup(self.store.close)

    def test_incident_dedup_cooldown_recovery_recurrence_and_acknowledgment(self):
        store = self.store
        identifier = store.record("database", "DOWN", "数据库异常", {"trace_id": "a"}, at=1000)
        self.assertEqual(store.record("database", "DOWN", "数据库异常", {"trace_id": "b"}, at=1010), identifier)
        self.assertEqual(len(store.pending("inbox", 2000)), 1)
        store.action(identifier, "acknowledge", "admin", 1020)
        store.record("database", "DOWN", "数据库异常", {}, at=1030)
        self.assertEqual(store.incident(identifier)["state"], "acknowledged")
        store.record("database", "DOWN", "数据库异常", {}, at=2000)
        self.assertEqual(len(store.pending("inbox", 2100)), 2)
        store.resolve(identifier, at=2100)
        store.resolve(identifier, at=2101)
        self.assertEqual(len(store.pending("inbox", 2200)), 3)
        store.record("database", "DOWN", "数据库异常", {}, at=2200)
        row = store.incident(identifier)
        self.assertEqual((row["state"], row["generation"], row["count"]), ("open", 2, 5))
        self.assertIsNone(row["resolved_at"])
        self.assertIsNone(row["acknowledged_by"])

    def test_encryption_scrubbing_sample_bounds_and_persistence(self):
        identifier = self.store.record("api", "ERROR", "接口异常", {"password": "CANARY_PASSWORD", "message": "Authorization: Bearer CANARY_BEARER=="})
        for number in range(30):
            self.store.record("api", "ERROR", "接口异常", {"trace_id": str(number)})
        row = self.store.incident(identifier)
        self.assertEqual(len(row["samples"]), 20)
        self.assertNotIn("CANARY_", json.dumps(row))
        self.assertNotIn(b'"trace_id"', self.store.db.execute("SELECT detail FROM incidents").fetchone()[0])
        with MonitorStore(self.temp.name) as reopened:
            self.assertEqual(reopened.incident(identifier)["count"], 31)

    def test_transaction_rolls_back_event_and_cursor_together(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.store.record("api", "ERROR", "接口异常", {})
                self.store.put("log_cursors", {"one": 99})
                raise RuntimeError("crash")
        self.assertEqual(self.store.listing(), [])
        self.assertIsNone(self.store.get("log_cursors"))

    def test_failure_and_recovery_streaks(self):
        settings = MonitorSettings()
        for at in (1000, 1030):
            probe_result(self.store, "database", False, {}, settings, at)
        self.assertEqual(self.store.listing(), [])
        probe_result(self.store, "database", False, {}, settings, 1060)
        identifier = self.store.listing()[0]["id"]
        probe_result(self.store, "database", True, {}, settings, 1090)
        self.assertEqual(self.store.incident(identifier)["state"], "open")
        probe_result(self.store, "database", True, {}, settings, 1120)
        self.assertEqual(self.store.incident(identifier)["state"], "resolved")

    def test_business_refusals_are_ignored_and_slow_requests_detected(self):
        def request(status, elapsed=10):
            return {"event": "http.request", "level": "ERROR", "fields": {"status": status, "elapsed_ms": elapsed, "path": "/api/tasks/" + "a" * 32}}
        for status in (200, 401, 403, 404, 409, 422):
            log_incident(self.store, request(status), MonitorSettings())
        self.assertEqual(self.store.listing(), [])
        log_incident(self.store, request(200, 15000), MonitorSettings())
        log_incident(self.store, request(500), MonitorSettings())
        self.assertEqual({row["code"] for row in self.store.listing()}, {"HTTP_SLOW", "HTTP_5XX"})

    def test_stack_and_access_event_are_one_incident_with_evidence(self):
        records = [{"trace_id": "same", "domain": "http", "level": "ERROR", "fields": {"exc": "RuntimeError: unavailable"}},
                   {"trace_id": "same", "domain": "http", "level": "ERROR", "event": "http.request", "fields": {"status": 500, "path": "/api/tasks/PR-000001"}}]
        for record in coalesce_errors(records):
            log_incident(self.store, record, MonitorSettings())
        rows = self.store.listing()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["count"], 1)
        self.assertIn("RuntimeError", self.store.incident(rows[0]["id"])["detail"]["stack"])

    def test_only_running_runs_are_provided_and_stall_resolves_on_progress(self):
        row = {"id": "run-1", "task": "task-1", "state": "running", "step": 1, "expires": 1000,
               "updated": datetime.fromtimestamp(1000, timezone.utc).isoformat()}
        inspect_runs(self.store, [row], MonitorSettings(), at=1700)
        self.assertEqual(self.store.listing()[0]["code"], "RUN_STALLED")
        row["updated"] = datetime.fromtimestamp(1690, timezone.utc).isoformat()
        inspect_runs(self.store, [row], MonitorSettings(), at=1701)
        self.assertEqual(self.store.listing(), [])
        self.assertEqual(self.store.listing("resolved")[0]["code"], "RUN_STALLED")

    def test_pending_notifications_retry_and_resolved_only_retention(self):
        identifier = self.store.record("api", "ERROR", "接口异常", {}, at=1)
        notification = self.store.pending("inbox", 1)[0]
        self.store.delivery(notification["id"], False, "database unavailable", 2)
        self.assertEqual(self.store.pending("inbox", 10), [])
        self.assertEqual(len(self.store.pending("inbox", 40)), 1)
        self.store.resolve(identifier, at=50)
        self.store.prune(1, at=1000000)
        self.assertIsNotNone(self.store.incident(identifier))
        for row in self.store.pending("inbox", 1000000):
            self.store.delivery(row["id"], True)
        self.store.prune(1, at=1000000)
        self.assertIsNone(self.store.incident(identifier))

    def test_monitor_status_is_stale_without_external_heartbeat(self):
        self.assertEqual(self.store.snapshot(1000)["monitor_status"], "not_started")
        self.store.put("heartbeat", {"at": 1000})
        self.assertEqual(self.store.snapshot(1030)["monitor_status"], "running")
        self.assertEqual(self.store.snapshot(1100)["monitor_status"], "stale")


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.store = MonitorStore(self.directory / "monitor")
        self.addCleanup(self.store.close)
        self.collector = LogCollector(self.directory)

    def line(self, trace="one", **fields):
        return json.dumps({"ts": "2026-12-11 10:00:00", "level": "ERROR", "logger": "procurement.api",
                           "event": "http.request", "trace_id": trace, "status": 500, **fields}) + "\n"

    def collect(self):
        records, checkpoints, gap, _ = self.collector.read(self.store)
        self.store.put("log_cursors", checkpoints)
        self.store.put("log_initialized", True)
        return records, gap

    def test_incremental_reads_handle_rotation_and_restart_without_replay(self):
        path = self.directory / "app.log"
        path.write_text(self.line(), encoding="utf-8")
        self.assertEqual(len(self.collect()[0]), 1)
        self.assertEqual(len(self.collect()[0]), 0)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(self.line("two"))
        path.rename(self.directory / "app.log.1")
        path.write_text(self.line("three"), encoding="utf-8")
        records, _ = self.collect()
        self.assertEqual([record["trace_id"] for record in records], ["two", "three"])
        self.assertEqual(self.collect()[0], [])

    def test_incomplete_lines_are_retried_and_multiline_stacks_folded(self):
        path = self.directory / "app.log"
        path.write_text(self.line()[:-1], encoding="utf-8")
        self.assertEqual(self.collect()[0], [])
        with path.open("a", encoding="utf-8") as handle:
            handle.write("\nTraceback\nRuntimeError: password=CANARY_STACK\n")
        record = self.collect()[0][0]
        self.assertIn("Traceback", record["detail"])
        self.assertNotIn("CANARY_", json.dumps(record))

    def test_truncation_is_detected(self):
        path = self.directory / "app.log"
        path.write_text(self.line("old") * 4, encoding="utf-8")
        self.collect()
        path.write_text(self.line("new"), encoding="utf-8")
        records, gap = self.collect()
        self.assertTrue(gap)
        self.assertEqual(records[0]["trace_id"], "new")

    def test_initialization_skips_old_rotations(self):
        (self.directory / "app.log.1").write_text(self.line("old"), encoding="utf-8")
        (self.directory / "app.log").write_text(self.line("current"), encoding="utf-8")
        self.assertEqual([row["trace_id"] for row in self.collect()[0]], ["current"])

    def test_process_lock_rejects_second_monitor_and_releases_after_exit(self):
        with single_monitor(self.directory):
            with self.assertRaises(RuntimeError):
                with single_monitor(self.directory):
                    pass
        with single_monitor(self.directory):
            pass


class AsyncMonitoringTests(unittest.IsolatedAsyncioTestCase):
    async def test_webhook_failure_retries_same_delivery_with_signature(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
            "MONITOR_WEBHOOK_URL": "https://alerts.test/monitor", "MONITOR_WEBHOOK_SECRET": "fixture-signing-key"
        }):
            with MonitorStore(folder) as store:
                store.record("database", "DOWN", "数据库异常", {})
            requests, first, stop = [], asyncio.Event(), asyncio.Event()
            def reply(request):
                requests.append(request)
                self.assertEqual(request.headers["X-Monitor-Signature"], hmac.new(b"fixture-signing-key", request.content, hashlib.sha256).hexdigest())
                if len(requests) == 1:
                    first.set()
                    return httpx.Response(503)
                stop.set()
                return httpx.Response(200)
            client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
            monitor = Monitor(folder, probes=mock.AsyncMock())
            with mock.patch("backend.monitoring.runner.httpx.AsyncClient", return_value=client):
                task = asyncio.create_task(monitor.webhook_loop(stop))
                try:
                    await asyncio.wait_for(first.wait(), 2)
                    await asyncio.sleep(.03)
                    with MonitorStore(folder) as store:
                        row = store.db.execute("SELECT state,attempts FROM notifications WHERE channel='webhook'").fetchone()
                        self.assertEqual((row["state"], row["attempts"]), ("pending", 1))
                        store.db.execute("UPDATE notifications SET next_at=0 WHERE channel='webhook'")
                    await asyncio.wait_for(task, 7)
                    self.assertEqual(requests[0].headers["X-Monitor-Delivery-Id"], requests[1].headers["X-Monitor-Delivery-Id"])
                    with MonitorStore(folder) as store:
                        self.assertEqual(store.db.execute("SELECT state FROM notifications WHERE channel='webhook'").fetchone()[0], "sent")
                finally:
                    stop.set()
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

    async def test_http_probe_captures_failures_without_leaking_headers_or_url(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(401))) as client:
            name, healthy, detail = await http_probe(client, "deepseek", "https://example.test/models?token=CANARY", headers={"Authorization": "Bearer CANARY"})
        self.assertEqual((name, healthy, detail["status"]), ("deepseek", False, 401))
        self.assertNotIn("CANARY", json.dumps(detail))

    async def test_probe_database_failure_still_checks_other_components(self):
        def reply(request):
            if request.url.path == "/api/health":
                return httpx.Response(200, json={"status": "ok"})
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{"name": "bge-m3:latest"}]})
            return httpx.Response(200, json={"result": []})
        with tempfile.TemporaryDirectory() as folder:
            probes = ProbeCollector(MonitorSettings(), folder, transport=httpx.MockTransport(reply))
            try:
                with mock.patch("backend.monitoring.collector.read_database", side_effect=RuntimeError("CANARY_DB_SECRET")):
                    results, rows = await probes.collect()
                self.assertIsNone(rows)
                self.assertFalse(next(ok for name, ok, _ in results if name == "database"))
                self.assertTrue(next(ok for name, ok, _ in results if name == "backend"))
                self.assertNotIn("CANARY_", json.dumps(results))
            finally:
                await probes.close()

    async def test_diagnostic_agent_tools_budget_validation_and_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            with MonitorStore(folder) as store:
                identifier = store.record("api", "HTTP_5XX", "接口异常", {"trace_id": "test"})
                incident = store.incident(identifier)
            responses = [
                {"tool_calls": [{"id": "one", "type": "function", "function": {"name": "read_recent_errors", "arguments": "{}"}}]},
                {"tool_calls": [{"id": "two", "type": "function", "function": {"name": "submit_diagnosis", "arguments": json.dumps({
                    "summary": "接口返回错误", "possible_causes": ["可能是依赖连接异常"], "evidence": ["HTTP_5XX"], "recommendations": ["核对依赖状态"]})}}]},
            ]
            async def turn(messages, tools):
                return responses.pop(0)
            state, result = await DiagnosticAgent(folder, MonitorSettings(), turn=turn).diagnose(incident)
            self.assertEqual((state, result["source"]), ("complete", "model"))
            async def unauthorized(messages, tools):
                return {"tool_calls": [{"id": "bad", "function": {"name": "shell", "arguments": "{}"}}]}
            state, result = await DiagnosticAgent(folder, MonitorSettings(), turn=unauthorized).diagnose(incident)
            self.assertEqual((state, result["source"]), ("failed", "rules"))
            async def hanging(messages, tools):
                await asyncio.sleep(2)
            state, _ = await DiagnosticAgent(folder, replace(MonitorSettings(), ai_timeout=0.02), turn=hanging).diagnose(incident)
            self.assertEqual(state, "failed")

    async def test_monitor_survives_all_dependencies_failing_with_ai_disabled(self):
        class FailingProbes:
            async def collect(self):
                return [("database", False, {"error": "unreachable"}), ("backend", False, {})], None
            async def close(self):
                pass
        with tempfile.TemporaryDirectory() as folder:
            settings = replace(MonitorSettings(), ai_enabled=False, failure_threshold=1)
            monitor = Monitor(Path(folder) / "monitor", settings, collector=LogCollector(folder), probes=FailingProbes())
            result = await monitor.cycle()
            self.assertEqual(result["monitor_status"], "running")
            self.assertEqual(result["counts"]["open"], 2)
            with MonitorStore(Path(folder) / "monitor") as store:
                identifier = store.listing()[0]["id"]
                state, diagnosis = await DiagnosticAgent(store.directory, settings).diagnose(store.incident(identifier))
                self.assertEqual((state, diagnosis["source"]), ("unavailable", "rules"))


class MonitoringApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name) / "monitor"
        store = Store(self.temp.name)
        store.add_account("monitor-admin", "org-1", "admin", "管理员", PASSWORD)
        store.add_account("monitor-requester", "org-1", "requester", "需求人", PASSWORD)
        store.add_account("other-admin", "org-2", "admin", "另一组织管理员", PASSWORD)
        store.db.close()
        self.client = TestClient(make_app(self.temp.name, FixtureModels, start_worker=False))
        self.client.__enter__()
        self.addCleanup(lambda: self.client.__exit__(None, None, None))

    def login(self, account="monitor-admin"):
        self.assertEqual(self.client.post("/api/login", json={"account": account, "password": PASSWORD}).status_code, 200)

    def test_monitor_api_authorization_and_state_actions(self):
        self.assertEqual(self.client.get("/api/monitoring").status_code, 401)
        self.login("monitor-requester")
        self.assertEqual(self.client.get("/api/monitoring").status_code, 403)
        with MonitorStore(self.directory) as store:
            identifier = store.record("database", "DOWN", "数据库异常", {"password": "CANARY"})
        path = "/api/monitoring/incidents/" + identifier
        self.assertEqual(self.client.get(path).status_code, 403)
        self.assertEqual(self.client.post(path + "/actions", json={"action": "resolve"}).status_code, 403)
        self.login()
        self.assertEqual(len(self.client.get("/api/monitoring").json()["incidents"]), 1)
        response = self.client.get(path)
        self.assertNotIn("CANARY", response.text)
        for action, expected in (("acknowledge", "acknowledged"), ("resolve", "resolved")):
            result = self.client.post(path + "/actions", json={"action": action})
            self.assertEqual(result.json()["state"], expected)
        self.assertEqual(self.client.get("/api/monitoring").json()["incidents"], [])
        self.assertEqual(len(self.client.get("/api/monitoring?state=resolved").json()["incidents"]), 1)
        self.assertEqual(self.client.post(path + "/actions", json={"action": "shell"}).status_code, 422)
        self.assertEqual(self.client.get("/api/monitoring/incidents/missing").status_code, 404)

    def test_client_errors_authenticated_scrubbed_and_rate_limited(self):
        payload = {"kind": "javascript", "message": "password=CANARY_PASSWORD", "source": "https://host/app.js?token=CANARY_URL",
                   "stack": "at https://host/app.js?secret=CANARY_STACK:1", "path": "/?token=CANARY_PATH"}
        path = "/api/monitoring/client-errors"
        self.assertEqual(self.client.post(path, json=payload).status_code, 401)
        self.login("monitor-requester")
        with self.assertLogs("procurement.api", logging.ERROR) as captured:
            response = self.client.post(path, json=payload)
        self.assertEqual(response.status_code, 202)
        record = next(record for record in captured.records if getattr(record, "event", "") == "frontend.error")
        self.assertNotIn("CANARY_", json.dumps(record.fields))
        self.assertEqual(record.fields["source"], "/app.js")
        with mock.patch("backend.monitoring.api.event"):
            for _ in range(9):
                self.assertEqual(self.client.post(path, json=payload).status_code, 202)
        self.assertEqual(self.client.post(path, json=payload).status_code, 429)

    def test_durable_admin_inbox_delivery_is_idempotent_and_cross_org_admin_only(self):
        with MonitorStore(self.directory) as store:
            identifier = store.record("database", "DOWN", "数据库异常", {})
            notification = store.pending("inbox")[0]
            business = Store(self.temp.name)
            self.addCleanup(business.db.close)
            deliver_inbox(store, business)
            # Simulate a crash after the business commit, before local acknowledgment.
            store.db.execute("UPDATE notifications SET state='pending' WHERE id=?", (notification["id"],))
            deliver_inbox(store, business)
            rows = business.many("SELECT recipient,data FROM inbox")
            self.assertEqual({row["recipient"] for row in rows}, {"monitor-admin", "other-admin"})
            self.assertEqual(len(rows), 2)
            self.assertEqual(business.read(rows[0]["data"])["taskId"], identifier)
            self.assertEqual(store.pending("inbox"), [])

    def test_failed_inbox_delivery_is_retained(self):
        with MonitorStore(self.directory) as store:
            store.record("database", "DOWN", "数据库异常", {})
            with mock.patch.object(self.client.app.state.store, "many", side_effect=RuntimeError("CANARY_CONNECTION")):
                deliver_inbox(store, self.client.app.state.store)
            row = store.db.execute("SELECT state,attempts,error FROM notifications").fetchone()
            self.assertEqual((row["state"], row["attempts"]), ("pending", 1))
            self.assertNotIn("CANARY", row["error"])


if __name__ == "__main__":
    unittest.main()
