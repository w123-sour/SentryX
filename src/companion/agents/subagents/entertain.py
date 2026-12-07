"""娱乐点播 Agent 骨架：按记忆偏好检索戏曲/老电影片库。"""

from __future__ import annotations

from langchain_core.messages import AIMessage

from companion.agents.state import AgentState


async def entertain_node(state: AgentState) -> dict:
    return {"messages": [AIMessage(content="（娱乐 Agent 骨架）好的，我给您找一段戏。")]}
