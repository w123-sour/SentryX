"""Default wiring: mock S1, fail-closed S2 and in-memory tools for a runnable demo."""

from __future__ import annotations

from companion.config import Settings, get_settings
from companion.contracts.ports import DomainPort
from companion.dialogue.care_tools import CareMedicationReader, CareWorkOrderTool
from companion.dialogue.memory import (
    InMemorySupportGateway,
    MemoryGateway,
    PreferenceGateway,
    ServicesSupportGateway,
)
from companion.dialogue.port import DialoguePort
from companion.dialogue.rules import RuleEngine
from companion.dialogue.s1_adapter import SystemOneAdapter
from companion.dialogue.s2 import OpenAICompatibleS2, S2Responder, UnavailableS2
from companion.dialogue.s2_tools import S2ToolRegistry
from companion.dialogue.safety import SafetyGate
from companion.dialogue.tools import (
    InMemoryMedicationReader,
    InMemoryWorkOrderTool,
    StaticMediaCatalog,
    StaticWeatherTool,
    WeatherTool,
    WorkOrderTool,
)
from companion.dialogue.trace import InMemoryTraceSink, TraceSink
from companion.mcp.audit import LoggingMcpAuditSink
from companion.mcp.care_server import PortCareWorkOrderBusiness
from companion.mcp.client import McpCareWorkOrderTool
from companion.mcp.handoff import LoggingMcpFailureSink, McpFailureSink
from companion.mcp.models import McpToolConfig
from companion.system_one.base import SystemOneClassifier
from companion.system_one.mock import get_classifier

_S2_PROVIDERS = frozenset({"openai-compatible", "deepseek", "qwen"})


def build_s2(
    settings: Settings | None = None, *, tools: S2ToolRegistry | None = None
) -> S2Responder:
    """Build the real S2 only when provider and all credentials are configured."""

    actual = settings or get_settings()
    provider = actual.s2_provider
    if provider in _S2_PROVIDERS and actual.s2_api_key and actual.s2_base_url and actual.s2_model:
        return OpenAICompatibleS2(
            api_key=actual.s2_api_key,
            base_url=actual.s2_base_url,
            model=actual.s2_model,
            timeout_ms=actual.s2_timeout_ms,
            thinking=actual.s2_thinking,
            tools=tools,
            max_tool_calls=actual.max_tool_calls,
        )
    return UnavailableS2()


def build_dialogue_port(
    *,
    classifier: SystemOneClassifier | None = None,
    traces: TraceSink | None = None,
    work_orders: WorkOrderTool | None = None,
    care: DomainPort | None = None,
    failure_sink: McpFailureSink | None = None,
    s2: S2Responder | None = None,
    settings: Settings | None = None,
    preferences: PreferenceGateway | None = None,
    memory: MemoryGateway | None = None,
    services: DomainPort | None = None,
    weather: WeatherTool | None = None,
) -> DialoguePort:
    """Build a fail-closed dialogue port.

    S2 defaults to the configured provider; incomplete credentials keep it
    unavailable so complex requests return UX-04 instead of calling out.
    Tools are teaching fakes until the corresponding MCP client is signed off.
    ``care`` 注入时工单与用药计划走真实 Care 端口；``mcp_tool_enabled`` 打开后
    工单改走同进程 MCP，两者共用同一份 Care 实现，看板读到的是同一份库。
    ``services`` 注入时偏好/记忆走真实 ServicesPort；否则退回进程内同合同 Fake。
    ``weather`` 与 S2 读工具共用同一实例，测试可替换。
    """

    actual_settings = settings or get_settings()
    actual_traces = traces or InMemoryTraceSink()
    if work_orders is not None:
        actual_work_orders = work_orders
    elif care is not None and actual_settings.mcp_tool_enabled:
        actual_work_orders = McpCareWorkOrderTool(
            business=PortCareWorkOrderBusiness(care),
            config=McpToolConfig(
                timeout_ms=actual_settings.mcp_tool_timeout_ms,
                max_retries=actual_settings.mcp_tool_max_retries,
            ),
            audit=LoggingMcpAuditSink(),
            failure_sink=failure_sink or LoggingMcpFailureSink(),
        )
    elif care is not None:
        actual_work_orders = CareWorkOrderTool(care)
    else:
        actual_work_orders = InMemoryWorkOrderTool()
    support = ServicesSupportGateway(services) if services is not None else InMemorySupportGateway()
    weather_tool = weather or StaticWeatherTool()
    media = StaticMediaCatalog()
    # 有 Care 端口就查真库的用药计划；否则保留进程内教学号（演示/单测形态）。
    medications = CareMedicationReader(care) if care is not None else InMemoryMedicationReader()
    rules = RuleEngine(
        weather=weather_tool,
        medications=medications,
        media=media,
        work_orders=actual_work_orders,
        preferences=preferences if preferences is not None else support,
        memory=memory if memory is not None else support,
    )
    tools = (
        S2ToolRegistry(
            medications=medications,
            weather=weather_tool,
            media=media,
            timeout_ms=actual_settings.s2_tool_timeout_ms,
        )
        if actual_settings.s2_tools_enabled
        else None
    )
    return DialoguePort(
        s1=SystemOneAdapter(
            classifier or get_classifier(actual_settings),
            timeout_ms=actual_settings.system_one_timeout_ms,
        ),
        safety=SafetyGate(),
        rules=rules,
        s2=s2 if s2 is not None else build_s2(actual_settings, tools=tools),
        traces=actual_traces,
        work_orders=actual_work_orders,
    )
