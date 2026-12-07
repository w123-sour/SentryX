"""五个子 Agent 骨架。"""

from companion.agents.subagents.companion import companion_node
from companion.agents.subagents.entertain import entertain_node
from companion.agents.subagents.health import health_node
from companion.agents.subagents.info import info_node
from companion.agents.subagents.remind import remind_node

__all__ = ["companion_node", "entertain_node", "health_node", "info_node", "remind_node"]
