"""embedding 生成：mock 确定性向量（测试/演示）+ OpenAI 兼容云端 API（real 档位）。

进程内不起任何模型（硬规则1）；real 档位经 HTTP 调云端 embeddings 接口，
向量维度须与 memory_chunks 的 Vector(1024) 对齐，不符由仓储 1024 维红线拒绝。
"""

from __future__ import annotations

import hashlib
import math

import httpx

from companion.infra.adapters.base import EmbeddingAdapter

EMBEDDING_DIM = 1024


class EmbeddingError(Exception):
    """embedding 服务调用失败或响应形状无效；不吞错、不假造向量。"""


class MockEmbeddingAdapter(EmbeddingAdapter):
    """确定性伪向量（SHAKE-256）：同文本同向量、异文本异向量、单位范数。

    仅测试/演示用；真实语义检索须切 real 档位（真实 embedding 服务），
    绝不用 mock 向量冒充真实评测结果。
    """

    async def embed(self, text: str) -> list[float]:
        raw = hashlib.shake_256(text.encode("utf-8")).digest(EMBEDDING_DIM * 4)
        values = [
            int.from_bytes(raw[i : i + 4], "big") / 0xFFFFFFFF * 2.0 - 1.0
            for i in range(0, len(raw), 4)
        ]
        norm = math.sqrt(sum(v * v for v in values)) or 1.0
        return [v / norm for v in values]


class OpenAICompatibleEmbeddingAdapter(EmbeddingAdapter):
    """OpenAI 兼容 embeddings 接口（火山方舟 / OpenAI / Qwen 等皆可配）。

    `POST {base_url}/embeddings`，body `{model, input: [text]}`，解析
    `data[0].embedding`；transport 可注入供测试（httpx.MockTransport）。
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_ms: int = 20000,
        dimensions: int | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not base_url or not model:
            raise ValueError("embedding real 档位必须配置 base_url 与 model")
        if timeout_ms <= 0:
            raise ValueError("timeout_ms 必须大于 0")
        if dimensions is not None and dimensions <= 0:
            raise ValueError("dimensions 必须大于 0")
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._timeout_seconds = timeout_ms / 1000
        # 服务端截断维度（OpenAI 兼容 dimensions 参数，MRL）：原生维度高于
        # MEMORY_EMBEDDING_DIM(1024) 的模型（如 doubao-embedding-vision 2048）
        # 靠它对齐仓储 1024 红线；None 则不携带该键，用模型原生维度。
        self._dimensions = dimensions
        self._transport = transport

    async def embed(self, text: str) -> list[float]:
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else None
        payload: dict[str, object] = {"model": self._model, "input": [text]}
        if self._dimensions is not None:
            payload["dimensions"] = self._dimensions
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_seconds, transport=self._transport
            ) as client:
                response = await client.post(
                    f"{self._base_url}/embeddings",
                    json=payload,
                    headers=headers,
                )
                response.raise_for_status()
                vector = response.json()["data"][0]["embedding"]
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            raise EmbeddingError(f"embedding 服务调用失败：{exc}") from exc
        if (
            not isinstance(vector, list)
            or not vector
            or not all(isinstance(v, (int, float)) for v in vector)
        ):
            raise EmbeddingError("embedding 响应形状无效")
        return [float(v) for v in vector]
