"""陪伴 Agent 骨架：真实实现接 LLM + 人设 + 长期记忆。"""

from __future__ import annotations

from langchain_core.messages import AIMessage

from companion.agents.state import AgentState


async def companion_node(state: AgentState) -> dict:
    return {"messages": [AIMessage(content="（陪伴 Agent 骨架）我在呢，您慢慢说。")]}
