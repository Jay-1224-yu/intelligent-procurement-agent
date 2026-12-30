"""LangChain model adapter; callers retain validation, retry and timeout policy."""
import asyncio

import httpx
from langchain_deepseek import ChatDeepSeek
from langchain_core.messages import AIMessage
from langsmith import tracing_context


class ProcurementChatDeepSeek(ChatDeepSeek):
    """Retain raw arguments alongside LangChain's parsed tool-call objects."""

    def _create_chat_result(self, response, generation_info=None):
        raw = response if isinstance(response, dict) else response.model_dump()
        result = super()._create_chat_result(response, generation_info)
        if result.generations:
            message = raw["choices"][0]["message"]
            result.generations[0].message.additional_kwargs["procurement_raw_tool_calls"] = message.get("tool_calls") or []
        return result


async def invoke_chat(client, *, model, key, base_url, messages, max_tokens=1600,
                      seconds=30, tools=None, json_mode=False):
    """Return the existing provider envelope without changing raw tool arguments.

    Both HTTP clients are supplied explicitly: no environment proxy is inherited,
    SDK retries are disabled, and the async client belongs to the calling service.
    Tracing is deliberately local even if the host has LangSmith env settings.
    """
    with httpx.Client(trust_env=False) as synchronous:
        chat = ProcurementChatDeepSeek(
            model=model, api_key=key, api_base=base_url, temperature=0,
            max_tokens=max_tokens, timeout=seconds, max_retries=0,
            http_async_client=client, http_client=synchronous,
            extra_body={"thinking": {"type": "disabled"}},
        )
        if tools is not None:
            runnable = chat.bind_tools(tools, tool_choice="auto")
        elif json_mode:
            runnable = chat.bind(response_format={"type": "json_object"})
        else:
            runnable = chat
        history = []
        for original in messages:
            if original.get("role") == "assistant":
                message = AIMessage(content=original.get("content") or "")
                # Preserve even invalid JSON so a rejected call can be shown
                # back to the provider for correction. Constructing from a
                # native dict would parse arguments before making the request.
                if original.get("tool_calls"):
                    message.additional_kwargs["tool_calls"] = original["tool_calls"]
                history.append(message)
            else:
                history.append(original)
        with tracing_context(enabled=False):
            async with asyncio.timeout(seconds):
                reply = await runnable.ainvoke(history)
    metadata = reply.response_metadata
    # Keep the raw arguments string so the application's size/schema checks run
    # before any tool execution, including for malformed JSON and truncated calls.
    message = {"role": "assistant", "content": reply.content or None,
               "tool_calls": reply.additional_kwargs.get("procurement_raw_tool_calls") or []}
    return {"choices": [{"finish_reason": metadata.get("finish_reason"), "message": message}],
            "model": metadata.get("model_name") or model,
            "system_fingerprint": metadata.get("system_fingerprint"),
            "usage": metadata.get("token_usage") or {}, "framework": "langchain"}
