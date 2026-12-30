import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from backend.monitoring.agent import DiagnosticAgent
from backend.monitoring.collector import LogCollector
from backend.monitoring.recovery import (
    _start_local, execute_repair, repair_option, restore_workers, verify_repairs,
)
from backend.monitoring.rules import probe_result
from backend.monitoring.runner import Monitor
from backend.monitoring.settings import MonitorSettings
from backend.monitoring.storage import MonitorStore


def call(name, **args):
    return {"tool_calls": [{"id": name, "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)}}]}


DIAGNOSIS = dict(summary="服务离线", possible_causes=["异常退出"], evidence=["连续失败"], recommendations=["复查"])


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = self.enterContext(MonitorStore(self.directory))
        self.settings = MonitorSettings(failure_threshold=1, interval=1)
        self.enterContext(mock.patch.dict(os.environ, {
            "OLLAMA_BASE_URL": "http://127.0.0.1:11434", "QDRANT_URL": "http://127.0.0.1:6333",
            "MYSQL_HOST": "127.0.0.1", "MYSQL_PORT": "3306", "DATABASE_BACKEND": "mysql", "VECTOR_BACKEND": "qdrant",
            "MONITOR_WEBHOOK_URL": "", "DEEPSEEK_API_KEY": "local-fixture",
        }))

    def fault(self, component="ollama_bge", detail=None, at=None):
        identifier = probe_result(self.store, component, False, detail or {"error": "ConnectError"}, self.settings, at)
        return self.store.incident(identifier)

    async def test_decision_requires_prior_dependency_observation_and_no_extra_parameters(self):
        incident = self.fault()
        for enabled, responses in (
            (True, [call("request_repair", **DIAGNOSIS)]),
            (True, [call("read_recent_errors"), call("request_repair", **DIAGNOSIS)]),
            (True, [call("check_dependencies"), call("request_repair", command="unsupported", **DIAGNOSIS)]),
            (False, [call("check_dependencies"), call("request_repair", **DIAGNOSIS)]),
        ):
            agent = DiagnosticAgent(self.directory, replace(self.settings, repair_enabled=enabled),
                                    turn=mock.AsyncMock(side_effect=responses))
            state, result = await agent.diagnose(incident)
            self.assertEqual(state, "failed")
            self.assertNotIn("repair_requested", result)

    async def test_final_turn_is_reserved_for_a_decision(self):
        responses = [call("read_recent_errors"), call("check_dependencies"), call("request_repair", **DIAGNOSIS)]
        async def turn(messages, tools):
            if len(responses) == 1:
                self.assertEqual({t["function"]["name"] for t in tools}, {"submit_diagnosis", "request_repair"})
            return responses.pop(0)
        state, result = await DiagnosticAgent(self.directory, self.settings, turn=turn).diagnose(self.fault())
        self.assertEqual((state, result["repair_requested"]), ("complete", True))

    async def test_monitor_model_decision_and_continuous_verification(self):
        incident = self.fault()
        stop = asyncio.Event()
        turns = [call("check_dependencies"), call("request_repair", **DIAGNOSIS)]
        async def turn(client, messages, tools):
            self.assertIn("request_repair", [tool["function"]["name"] for tool in tools])
            if len(turns) == 1:
                self.assertEqual(messages[-1]["role"], "tool")
                stop.set()
            return turns.pop(0)
        monitor = Monitor(self.directory, self.settings, collector=LogCollector(self.directory), probes=mock.AsyncMock())
        with mock.patch.object(DiagnosticAgent, "turn", side_effect=turn), mock.patch(
                "backend.monitoring.recovery._start_local", return_value=None) as start:
            await asyncio.wait_for(monitor.diagnostic_loop(stop), 3)
            await execute_repair(self.directory, incident, self.settings)
            start.assert_called_once()
        identifier = incident["id"]
        self.assertTrue(self.store.incident(identifier)["diagnosis"]["repair_requested"])
        for n, state in enumerate(["verifying", "verified"], 1):
            at = time.time() + n
            probe_result(self.store, "ollama_bge", True, {}, self.settings, at)
            verify_repairs(self.store, self.settings, at)
            self.assertEqual(self.store.incident(identifier)["repair"]["state"], state)
        self.assertEqual(self.store.incident(identifier)["state"], "resolved")
        self.assertEqual(self.store.listing(), [])

    async def test_old_acknowledged_stale_or_recovered_incident_cannot_launch(self):
        with mock.patch("backend.monitoring.recovery._start_local") as start:
            old = self.fault(at=time.time()-1000)
            await execute_repair(self.directory, old, self.settings)
            self.store.resolve(old["id"])
            current = self.fault()
            await execute_repair(self.directory, old, self.settings)
            probe_result(self.store, "ollama_bge", True, {}, self.settings)
            await execute_repair(self.directory, current, self.settings)
            self.fault()
            self.store.action(current["id"], "acknowledge", "admin")
            await execute_repair(self.directory, current, self.settings)
            start.assert_not_called()

    async def test_unsupported_components_remote_endpoints_and_invalid_errors(self):
        for name in ("disk", "deepseek", "backend", "workflow", "worker_heartbeat", "database"):
            self.assertIsNone(repair_option(self.fault(name), self.settings))
        self.assertIsNone(repair_option(self.fault("qdrant", {"error": "HTTPStatusError"}), self.settings))
        with mock.patch.dict(os.environ, {"MYSQL_HOST": "remote", "OLLAMA_BASE_URL": "http://remote:11434"}):
            self.assertIsNone(repair_option(self.fault(), self.settings))
            self.assertIsNone(repair_option(self.fault("database", {"error": "OperationalError"}), self.settings))
        self.assertIsNone(repair_option(self.fault(), replace(self.settings, ai_enabled=False)))

    async def test_timeout_escalation_and_cooldown_survive_reopen(self):
        incident = self.fault()
        with mock.patch("backend.monitoring.recovery._start_local", return_value=None) as start:
            await execute_repair(self.directory, incident, self.settings)
            verify_repairs(self.store, self.settings, time.time()+120)
            item = self.store.incident(incident["id"])
            self.assertEqual((item["state"], item["repair"]["state"]), ("open", "failed"))
            self.assertIsNone(repair_option(item, self.settings))
            self.store.resolve(incident["id"])
            await execute_repair(self.directory, self.fault(), self.settings)
            self.assertEqual(self.store.incident(incident["id"])["repair"]["state"], "skipped")
            start.assert_called_once()

    async def test_worker_only_replaces_finished_task_then_checks_heartbeat(self):
        stop = asyncio.Event()
        live, dead = asyncio.create_task(stop.wait()), asyncio.create_task(asyncio.sleep(0))
        await dead
        workers = [live, dead]
        core = mock.Mock(worker_heartbeats={id(dead): 10}, worker=lambda event: event.wait())
        try:
            incident = self.fault("worker_heartbeat", {"exited_workers": 1})
            await execute_repair(self.directory, incident, self.settings)
            restore_workers(self.store, core, workers, stop, True, time.time())
            self.assertIs(workers[0], live)
            self.assertIsNot(workers[1], dead)
            self.assertNotIn(id(dead), core.worker_heartbeats)
            self.assertEqual(self.store.incident(incident["id"])["repair"]["state"], "verifying")
            previous = list(workers)
            restore_workers(self.store, core, workers, stop, True, time.time())
            self.assertEqual(workers, previous)
        finally:
            stop.set()
            await asyncio.gather(*workers)

    async def test_local_launch_guard_and_container_identity(self):
        endpoint, identifier = "npipe:////./pipe/dockerDesktopLinuxEngine", "a"*64
        meta = identifier + '|mysql-local:8.4|exited|1|{"3306/tcp":[{"HostIp":"","HostPort":"3306"}]}'
        with mock.patch("backend.monitoring.recovery._docker") as docker, mock.patch(
                "socket.create_connection", side_effect=ConnectionRefusedError):
            for change in (meta.replace("exited", "running"), meta.replace("|1|", "|0|"),
                           meta.replace("mysql-local", "other"), meta.replace("3306", "1234")):
                docker.side_effect = [endpoint, change]
                self.assertTrue(_start_local("database", lambda: True))
            docker.side_effect = [endpoint, meta, ""]
            self.assertIsNone(_start_local("database", lambda: True))
            docker.assert_called_with("--host", endpoint, "container", "start", identifier)
            docker.side_effect = ["tcp://remote"]
            self.assertTrue(_start_local("database", lambda: True))
        with mock.patch("socket.create_connection"), mock.patch("subprocess.Popen") as popen:
            self.assertTrue(_start_local("ollama_bge", lambda: True))
            popen.assert_not_called()

    async def test_local_execution_failure_is_audited_without_raw_exception(self):
        incident = self.fault()
        with mock.patch("backend.monitoring.recovery._start_local", side_effect=OSError("CANARY")):
            await execute_repair(self.directory, incident, self.settings)
        item = self.store.incident(incident["id"])
        self.assertEqual(item["repair"]["state"], "failed")
        self.assertNotIn("CANARY", str(item))
        self.assertEqual(item["actions"][0]["actor"], "运维 Agent")
