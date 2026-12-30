"""Framework integration contracts without production data or paid model calls."""
import asyncio
import json
import unittest
from unittest import mock

import httpx

from backend.infrastructure.model_services import Models, ModelIssue
from backend.services import workflow
from tests import test_background_agent as background_fixtures

call = background_fixtures.call


def completion(message=None, *, finish="tool_calls", model="deepseek-flash", tokens=21):
    return {
        "id": "synthetic-completion", "object": "chat.completion", "created": 1,
        "model": model,
        "choices": [{"index": 0, "finish_reason": finish,
                     "message": message or call("inspect_evidence_gaps", {"line_id": "1"})}],
        "usage": {"prompt_tokens": tokens-1, "completion_tokens": 1, "total_tokens": tokens},
    }


class LangChainTransportTests(unittest.IsolatedAsyncioTestCase):
    async def models(self, handler):
        models = Models()
        models.key = "synthetic-key"
        await models.remote.aclose()
        models.remote = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(models.close)
        return models

    async def test_langchain_tool_binding_preserves_provider_protocol_and_usage(self):
        requests = []
        def respond(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json=completion())
        models = await self.models(respond)
        message, meta = await models.agent_turn(
            [{"role": "system", "content": "synthetic"}],
            [{"type": "function", "function": {"name": "inspect_evidence_gaps",
              "description": "inspect", "parameters": {"type": "object", "properties": {}}}}],
        )
        self.assertEqual(meta["framework"], "langchain")
        self.assertEqual(meta["usage"]["total_tokens"], 21)
        self.assertEqual(message["tool_calls"][0]["function"]["arguments"], '{"line_id": "1"}')
        self.assertEqual(requests[0]["thinking"], {"type": "disabled"})
        self.assertEqual(requests[0]["tool_choice"], "auto")
        self.assertNotIn("response_format", requests[0])

    async def test_json_completion_uses_same_langchain_transport(self):
        seen = []
        def respond(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, json=completion(
                {"role": "assistant", "content": '{"questions": []}'}, finish="stop"))
        models = await self.models(respond)
        data, meta = await models.complete("返回问题", {"synthetic": True})
        self.assertEqual(data, {"questions": []})
        self.assertEqual(meta["framework"], "langchain")
        self.assertEqual(seen[0]["response_format"], {"type": "json_object"})

    async def test_transient_error_retries_only_within_existing_budget(self):
        attempts = []
        def respond(request):
            attempts.append(request)
            return httpx.Response(503) if len(attempts) < 3 else httpx.Response(200, json=completion())
        models = await self.models(respond)
        with mock.patch("backend.infrastructure.model_services.asyncio.sleep", new=mock.AsyncMock()):
            _, meta = await models.agent_turn([], [])
        self.assertEqual(len(attempts), 3)
        self.assertEqual(meta["attempts"], 3)

    async def test_authentication_failure_does_not_retry(self):
        requests = []
        def respond(request):
            requests.append(request)
            return httpx.Response(401)
        models = await self.models(respond)
        with self.assertRaises(ModelIssue) as raised:
            await models.agent_turn([], [])
        self.assertEqual(raised.exception.code, "DeepSeek_401")
        self.assertEqual(len(requests), 1)

    async def test_truncated_tool_calls_are_never_returned_for_execution(self):
        models = await self.models(lambda request: httpx.Response(200, json=completion(finish="length")))
        with self.assertRaises(ModelIssue) as raised:
            await models.agent_turn([], [])
        self.assertEqual(raised.exception.code, "DEEPSEEK_AGENT_SCHEMA")

    async def test_raw_argument_limit_is_checked_before_normalization(self):
        message = call("read_evidence", {"document_id": "PUBLIC"})
        message["tool_calls"][0]["function"]["arguments"] = " "*8100 + '{"document_id":"PUBLIC"}'
        models = await self.models(lambda request: httpx.Response(200, json=completion(message)))
        with self.assertRaises(ModelIssue) as raised:
            await models.agent_turn([], [])
        self.assertEqual(raised.exception.code, "DEEPSEEK_AGENT_SCHEMA")

    async def test_malformed_tool_arguments_can_be_returned_with_rejection_feedback(self):
        seen = []
        malformed = call("inspect_evidence_gaps", {})
        malformed["tool_calls"][0]["function"]["arguments"] = "{invalid-json"
        def respond(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, json=completion(malformed if len(seen) == 1 else None))
        models = await self.models(respond)
        messages = [{"role": "system", "content": "synthetic"}]
        first, _ = await models.agent_turn(messages, [])
        messages.extend([first, {"role": "tool", "tool_call_id": "call-1", "content": '{"status":"rejected"}'}])
        with mock.patch("backend.infrastructure.model_services.asyncio.sleep", new=mock.AsyncMock()):
            reply, _ = await models.agent_turn(messages, [])
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[1]["messages"][1]["tool_calls"][0]["function"]["arguments"], "{invalid-json")
        self.assertEqual(reply["tool_calls"][0]["function"]["name"], "inspect_evidence_gaps")


class LangGraphStageTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_lease_executes_one_stage_and_returns_next_checkpoint(self):
        for step in range(5):
            run = {"input": "synthetic", "nodes": {}}
            async def execute(models, store, org, current, index):
                self.assertIs(current, run)
                self.assertEqual(index, step)
                current["evidence"] = {"synthetic": index}
                return {"status": "ok", "data": {"stage": index}}
            with mock.patch.object(workflow, "_execute_stage", execute):
                node = await workflow.execute_stage(None, None, "org", run, step)
            self.assertEqual(node["data"]["stage"], step)
            self.assertEqual(node["workflow"], {
                "engine": "langgraph", "state": "running", "next_step": step+1,
            })
            self.assertEqual(run["nodes"], {})
            self.assertEqual(run["evidence"], {"synthetic": step})

    async def test_clarification_routes_back_to_demand_without_advancing(self):
        execute = mock.AsyncMock(return_value={"status": "clarify", "data": {}})
        with mock.patch.object(workflow, "_execute_stage", execute):
            node = await workflow.execute_stage(None, None, "org", {}, 0)
        self.assertEqual(node["workflow"], {
            "engine": "langgraph", "state": "clarify", "next_step": 0,
        })

    async def test_failure_propagates_without_a_successful_checkpoint(self):
        execute = mock.AsyncMock(side_effect=ModelIssue("TEST_FAILURE", "synthetic", True))
        with mock.patch.object(workflow, "_execute_stage", execute):
            with self.assertRaises(ModelIssue) as raised:
                await workflow.execute_stage(None, None, "org", {}, 2)
        self.assertEqual(raised.exception.code, "TEST_FAILURE")

    async def test_invalid_stage_is_rejected_before_running_business_code(self):
        for step in (-1, 5, True, "1"):
            with self.assertRaises(ValueError):
                await workflow.execute_stage(None, None, "org", {}, step)


class LangGraphEvidenceTests(unittest.TestCase):
    setUp = background_fixtures.BackgroundAgentTests.setUp
    doc = background_fixtures.BackgroundAgentTests.doc
    run_agent = background_fixtures.BackgroundAgentTests.run_agent
    finish = background_fixtures.BackgroundAgentTests.finish

    def test_real_graph_and_langchain_tools_execute_feedback_loop(self):
        (review, meta, docs), _ = self.run_agent([
            call("read_evidence", {"document_id": "PUBLIC"}), self.finish(),
        ])
        self.assertEqual(review["runtime"], {"graph": "langgraph", "tools": "langchain"})
        self.assertEqual([row["tool"] for row in review["journal"]], ["read_evidence", "finish_review"])
        self.assertEqual(meta["model_calls"], 2)
        self.assertEqual([doc["id"] for doc in docs], ["PUBLIC"])

    def test_model_framework_metadata_is_retained_in_node_metadata(self):
        usage = {"model": "fixture-deepseek-flash", "framework": "langchain", "attempts": 1, "usage": {}}
        (_, meta, _), _ = self.run_agent([
            (call("read_evidence", {"document_id": "PUBLIC"}), usage),
            (self.finish(), usage),
        ])
        self.assertEqual(meta["framework"], "langchain")

    def test_revocation_between_calls_in_one_response_blocks_cached_evidence(self):
        first = call("read_evidence", {"document_id": "PUBLIC"}, "one")
        second = call("read_evidence", {"document_id": "PUBLIC"}, "two")
        first["tool_calls"].extend(second["tool_calls"])
        from backend.services.background_agent import KnowledgeTools
        execute = KnowledgeTools.execute
        async def revoke_after_read(tools, name, args):
            result = await execute(tools, name, args)
            self.doc("PUBLIC", "org1", False, "REVOKED_SECRET", rev=2)
            return result
        with mock.patch.object(KnowledgeTools, "execute", revoke_after_read):
            (review, _, _), models = self.run_agent([first])
        self.assertEqual((review["status"], review["stop_reason"]), ("limited", "permission_revoked"))
        self.assertEqual(review["tool_calls"], 1)
        self.assertEqual(len(models.turns), 1)


if __name__ == "__main__":
    unittest.main()
