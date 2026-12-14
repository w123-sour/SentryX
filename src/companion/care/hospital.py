"""模拟医院请求边界：红色健康事项经授权医生确认后才会调用。

教学环境只接模拟实现，禁止连真实医院；真实适配器必须能区分“未送达”和“结果未知”。
"""

from typing import Protocol
from uuid import uuid4


class HospitalPort(Protocol):
    async def submit(self, *, elder_id: str, record_id: str, note: str) -> str:
        """提交一次模拟医院请求，返回可追溯的回执号。"""
        ...


class SimulatedHospital:
    """可计数、可追溯的模拟医院；调用即“已送达”，不产生任何外部网络请求。"""

    def __init__(self, prefix: str = "SIMHOSP") -> None:
        self._prefix = prefix
        self.calls: list[dict[str, str]] = []

    async def submit(self, *, elder_id: str, record_id: str, note: str) -> str:
        receipt = f"{self._prefix}-{uuid4().hex[:16].upper()}"
        self.calls.append(
            {"elder_id": elder_id, "record_id": record_id, "note": note, "receipt": receipt}
        )
        return receipt
