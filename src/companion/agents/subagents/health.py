"""健康采集 Agent 骨架：Pydantic 结构化输出 + 异常阈值告警。"""

from __future__ import annotations

from langchain_core.messages import AIMessage

from companion.agents.state import AgentState


async def health_node(state: AgentState) -> dict:
    return {"messages": [AIMessage(content="（健康 Agent 骨架）我来问您几个健康问题。")]}
