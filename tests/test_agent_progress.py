"""Public progress must stay attached to the correct stage across pause/retry."""
import unittest

from backend.infrastructure.model_services import ModelIssue
from tests import test_workbench as fixtures


class AgentProgressTests(unittest.TestCase):
    setUp = fixtures.WorkbenchTests.setUp
    call = fixtures.WorkbenchTests.call
    good = fixtures.WorkbenchTests.good
    parsed = fixtures.WorkbenchTests.parsed
    dash = fixtures.WorkbenchTests.dash
    submit = fixtures.WorkbenchTests.submit
    node = fixtures.WorkbenchTests.node
    action = fixtures.WorkbenchTests.action

    def test_sequential_progress_exposes_stable_stage_indices_and_safe_records(self):
        task = self.submit()
        run_id = self.dash("buyer")["tasks"][0]["runId"]
        for index in range(5):
            self.node(steps=1)
            row = self.dash("buyer")["tasks"][0]
            self.assertEqual(row["id"], task)
            self.assertEqual(row["runId"], run_id)
            self.assertEqual(row["step"], index + 1)
            self.assertEqual([node["index"] for node in row["nodes"]], list(range(index + 1)))
            for node in row["nodes"]:
                self.assertGreaterEqual(node["elapsed_ms"], 0)
                self.assertGreaterEqual(node["evidence_count"], 0)
                self.assertNotIn("data", node)
                self.assertNotIn("retrieval", node)
                self.assertNotIn("evidence_ids", node)

    def test_failure_and_retry_preserve_preceding_stage_records(self):
        self.submit()
        self.node(steps=2)
        before = self.dash("buyer")["tasks"][0]
        self.client.app.state.core.models.error = ModelIssue("TEST_TIMEOUT", "阶段超时", True, 2)
        self.node(steps=1)
        failed = self.dash("buyer")["tasks"][0]
        self.assertEqual((failed["state"], failed["step"], failed["error"]["step"]), ("failed", 2, 2))
        self.assertEqual(failed["nodes"], before["nodes"])
        self.client.app.state.core.models.error = None
        self.assertEqual(self.action(failed["id"], "retry").status_code, 200)
        self.node(steps=1)
        resumed = self.dash("buyer")["tasks"][0]
        self.assertEqual(resumed["step"], 3)
        self.assertEqual(resumed["nodes"][:2], before["nodes"])
        self.assertEqual(resumed["nodes"][-1]["index"], 2)

    def test_clarification_does_not_complete_stage_and_resubmission_changes_identity(self):
        task = self.submit(fixtures.PRINTER_REQUEST)
        self.node(steps=1)
        paused = self.dash("buyer")["tasks"][0]
        self.assertEqual((paused["state"], paused["step"]), ("clarify", 0))
        self.assertEqual(paused["nodes"][0]["index"], 0)
        self.assertEqual(paused["nodes"][0]["status"], "clarify")
        self.assertEqual(self.action(task, "supplement", {"raw": fixtures.PRINTER_SPEC}).status_code, 200)
        self.node(steps=1)
        resumed = self.dash("buyer")["tasks"][0]
        self.assertEqual((resumed["state"], resumed["step"]), ("running", 1))
        self.assertEqual(resumed["runId"], paused["runId"])
        self.assertNotEqual(resumed["nodes"][0]["status"], "clarify")
        self.node()
        self.assertEqual(self.action(task, "withdraw", {"version": 1}).status_code, 200)
        self.assertEqual(self.action(task, "resubmit", {"raw": fixtures.SAMPLE}).status_code, 200)
        restarted = self.dash("buyer")["tasks"][0]
        self.assertNotEqual(restarted["runId"], resumed["runId"])
        self.assertEqual((restarted["step"], restarted["nodes"]), (0, []))


if __name__ == "__main__":
    unittest.main()
