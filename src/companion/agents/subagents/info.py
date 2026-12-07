"""信息查询 Agent 骨架：天气 / 新闻 / 家属日程。"""

from __future__ import annotations

from langchain_core.messages import AIMessage

from companion.agents.state import AgentState


async def info_node(state: AgentState) -> dict:
    return {"messages": [AIMessage(content="（信息 Agent 骨架）我帮您查一下。")]}
