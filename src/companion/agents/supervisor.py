"""主控 Agent：System One 短路 + 受约束的 Supervisor + 五个子 Agent。

约束：elder_id 由 runtime 注入；MAX_TOOL_CALLS 预算；高危副作用留 HITL 子图接口。
"""

from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from companion.agents.state import AgentState
from companion.agents.subagents import (
    companion_node,
    entertain_node,
    health_node,
    info_node,
    remind_node,
)
from companion.config import Settings
from companion.system_one.base import Intent, SystemOneClassifier

_ROUTE_BY_INTENT: dict[str, str] = {
    Intent.MEDICATION.value: "remind",
    Intent.OPERA.value: "entertain",
    Intent.MOVIE.value: "entertain",
    Intent.WEATHER.value: "info",
    Intent.HEALTH.value: "health",
    Intent.CHAT.value: "companion",
}


def _message_text(content: str | list[str | dict[str, Any]]) -> str:
    """LangChain 的 content 可能是字符串或内容块列表，这里统一收敛成文本。"""
    if isinstance(content, str):
        return content
    return " ".join(part if isinstance(part, str) else str(part) for part in content)


def build_supervisor(
    classifier: SystemOneClassifier,
    settings: Settings,
) -> CompiledStateGraph:
    async def system_one_node(state: AgentState) -> dict[str, Any]:
        last = _message_text(state["messages"][-1].content)
        if state.get("tool_calls_count", 0) >= settings.max_tool_calls:
            return {
                "decision": None,
                "next": "end",
                "messages": [AIMessage(content="（已达工具调用上限，降级话术）")],
            }
        decision = classifier.classify(last, state.get("runtime_context"))
        return {"decision": decision.model_dump(), "next": "route"}

    def route(state: AgentState) -> str:
        if state.get("next") == "end":
            return END
        decision = state.get("decision") or {}
        if decision.get("is_sensitive"):
            return "remind"  # 敏感意图先告警，不进大模型
        if decision.get("needs_escalation"):
            return "companion"  # 低置信度升级 System 2
        return _ROUTE_BY_INTENT.get(decision.get("intent", ""), "companion")

    builder = StateGraph(AgentState)
    builder.add_node("system_one", system_one_node)
    builder.add_node("companion", companion_node)
    builder.add_node("remind", remind_node)
    builder.add_node("health", health_node)
    builder.add_node("entertain", entertain_node)
    builder.add_node("info", info_node)

    builder.add_edge(START, "system_one")
    builder.add_conditional_edges(
        "system_one",
        route,
        {
            "companion": "companion",
            "remind": "remind",
            "health": "health",
            "entertain": "entertain",
            "info": "info",
            END: END,
        },
    )
    for node in ("companion", "remind", "health", "entertain", "info"):
        builder.add_edge(node, END)

    # 骨架阶段用内存 Checkpointer；真实部署替换为 PostgreSQL Checkpointer
    return builder.compile(checkpointer=MemorySaver())
