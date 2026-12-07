"""用药提醒 Agent 骨架。高危副作用（通知陪护/建工单）走 LangGraph 子图 + HITL，不自动越级。"""

from __future__ import annotations

from langchain_core.messages import AIMessage

from companion.agents.state import AgentState


async def remind_node(state: AgentState) -> dict:
    return {"messages": [AIMessage(content="（提醒 Agent 骨架）我帮您查一下用药计划。")]}
