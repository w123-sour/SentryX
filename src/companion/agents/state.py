"""LangGraph 共享状态。"""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages

from companion.security.guards import RuntimeContext


class AgentState(TypedDict):
    elder_id: str
    thread_id: str
    messages: Annotated[list[BaseMessage], add_messages]
    tool_calls_count: int
    decision: dict[str, Any] | None
    next: str
    runtime_context: RuntimeContext | None
