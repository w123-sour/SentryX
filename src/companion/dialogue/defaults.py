"""Day02 default wiring: mock S1/S2 and in-memory tools for a runnable demo."""

from __future__ import annotations

from companion.dialogue.port import DialoguePort
from companion.dialogue.rules import RuleEngine
from companion.dialogue.s2 import S2Responder, UnavailableS2
from companion.dialogue.safety import SafetyGate
from companion.dialogue.tools import (
    InMemoryMedicationReader,
    InMemoryWorkOrderTool,
    StaticMediaCatalog,
    StaticWeatherTool,
    WorkOrderTool,
)
from companion.dialogue.trace import InMemoryTraceSink, TraceSink
from companion.system_one.base import SystemOneClassifier
from companion.system_one.mock import MockClassifier


def build_dialogue_port(
    *,
    classifier: SystemOneClassifier | None = None,
    traces: TraceSink | None = None,
    work_orders: WorkOrderTool | None = None,
    s2: S2Responder | None = None,
) -> DialoguePort:
    """Build a fail-closed Day02 dialogue port.

    S2 is unavailable by default; callers that have an approved provider inject
    it explicitly. Tools are teaching fakes until the corresponding MCP client
    is signed off.
    """

    actual_traces = traces or InMemoryTraceSink()
    actual_work_orders = work_orders or InMemoryWorkOrderTool()
    rules = RuleEngine(
        weather=StaticWeatherTool(),
        medications=InMemoryMedicationReader(),
        media=StaticMediaCatalog(),
        work_orders=actual_work_orders,
    )
    return DialoguePort(
        classifier=classifier or MockClassifier(),
        safety=SafetyGate(),
        rules=rules,
        s2=s2 or UnavailableS2(),
        traces=actual_traces,
        work_orders=actual_work_orders,
    )
