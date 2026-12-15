"""LangGraph 主控 Agent 与子 Agent 骨架（设计参考，未接入生产链路）。

决策（Day09）：生产对话链路是 ``companion.dialogue`` 的确定性路由 +
``dialogue.s2`` 的受约束 function calling 循环（只读工具、MAX_TOOL_CALLS 预算、
写操作仍走确定性规则与已授权端口）。``main.py`` 不装配 ``build_supervisor``，也不 import
本包；这里的 Supervisor/子 Agent 仅保留作架构评审与后续演进参考，新功能不要
再往这里写，避免出现两套并行主控。
"""

from companion.agents.supervisor import build_supervisor

__all__ = ["build_supervisor"]
