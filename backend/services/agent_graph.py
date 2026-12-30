"""LangGraph execution with the existing database as the durable stage boundary.

    No second queue or independent checkpoint database is introduced. One stage
    runs under one business lease; the worker commits its output and continuation
    in the existing transaction. Agent tool graphs are deliberately ephemeral.
"""
from typing_extensions import TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context


class StageState(TypedDict, total=False):
    step: int
    node: dict
    next_step: int
    state: str


async def execute_stage_graph(execute, step):
    if type(step) is not int or not 0 <= step < 5:
        raise ValueError("采购分析阶段必须为 0 至 4 的整数。")

    builder = StateGraph(StageState)
    names = ("demand", "background", "price", "risk", "advice")

    def stage_node(index):
        async def process(state):
            return {"node": await execute(index)}
        return process

    for index, name in enumerate(names):
        builder.add_node(name, stage_node(index))
        builder.add_conditional_edges(name,
            lambda state: "clarify" if state["step"] == 0 and state["node"]["status"] == "clarify" else "checkpoint",
            {"clarify": "await_clarification", "checkpoint": "checkpoint"})
    builder.add_conditional_edges(START, lambda state: names[state["step"]], {name: name for name in names})
    builder.add_node("await_clarification", lambda state: {"state": "clarify", "next_step": 0})
    builder.add_node("checkpoint", lambda state: {"state": "running", "next_step": state["step"]+1})
    builder.add_edge("await_clarification", END)
    builder.add_edge("checkpoint", END)
    with tracing_context(enabled=False):
        result = await builder.compile().ainvoke({"step": step}, {"recursion_limit": 8})
    return {**result["node"], "workflow": {
        "engine": "langgraph", "state": result["state"], "next_step": result["next_step"],
    }}


class ToolLoopState(TypedDict, total=False):
    turn: int
    calls: list


def tool_loop_graph(model_node, tools_node, after_model, after_tools):
    builder = StateGraph(ToolLoopState)
    builder.add_node("model", model_node)
    builder.add_node("tools", tools_node)
    builder.add_edge(START, "model")
    destinations = {"model": "model", "tools": "tools", "end": END}
    builder.add_conditional_edges("model", after_model, destinations)
    builder.add_conditional_edges("tools", after_tools, destinations)
    return builder.compile()
