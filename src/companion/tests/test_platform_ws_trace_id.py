"""平台域回归：异常处理器在 WS 握手无 trace_id 时不得把真实拒绝码掩成 500。

成员4排查 F2 时发现：WS 握手不走 add_trace HTTP 中间件，request.state 里没有
trace_id，而 http_error 直接读它 → 处理器自身抛 AttributeError → 真实拒绝码
（403/1013 等）被掩成 500。三条异常处理器统一用 _trace() 兜底后回归。
"""

import json
from collections.abc import Awaitable, Callable
from typing import Any, cast

from fastapi import FastAPI
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import Response

from companion.platform.http import install_http


def _async_handler(app: FastAPI, exc_type: type[Exception]) -> Callable[..., Awaitable[Response]]:
    """app.exception_handlers 的类型是同步/异步联合，测试里都是 async，cast 一下好 await。"""
    return cast(Callable[..., Awaitable[Response]], app.exception_handlers[exc_type])


def _json_body(response: Response) -> dict[str, Any]:
    """JSONResponse.body 静态类型是 bytes | memoryview，运行时就是 bytes。"""
    return cast(dict[str, Any], json.loads(cast(bytes, response.body)))


def _bare_request() -> Request:
    """没有 state.trace_id 的 request，模拟 WS 握手（不过 HTTP 中间件）的场景。"""
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/ws/signaling/pad_demo_01",
        "headers": [],
        "query_string": b"",
        "scheme": "http",
        "server": ("testserver", 80),
        "client": ("testclient", 123),
    }
    return Request(scope)


def _with_trace(trace: str) -> Request:
    request = _bare_request()
    request.state.trace_id = trace
    return request


async def test_http_error_without_trace_keeps_real_status() -> None:
    """无 trace_id 时 http_error 必须返回真实状态码，不得自身抛 AttributeError 掩成 500。"""
    app = FastAPI()
    install_http(app)
    handler = _async_handler(app, StarletteHTTPException)

    response = await handler(_bare_request(), StarletteHTTPException(403, "无权访问"))

    assert response.status_code == 403
    body = _json_body(response)
    assert body["error"]["code"] == "FORBIDDEN"
    assert body["trace_id"]  # 兜底生成了合法 Id，非空


async def test_http_error_with_trace_preserves_original_trace_id() -> None:
    """正常 HTTP 路径带了 trace_id 时必须原样透传，兜底逻辑不干扰正常链路。"""
    app = FastAPI()
    install_http(app)
    handler = _async_handler(app, StarletteHTTPException)

    response = await handler(
        _with_trace("trace_from_middleware"), StarletteHTTPException(404, "未找到")
    )

    assert response.status_code == 404
    body = _json_body(response)
    assert body["trace_id"] == "trace_from_middleware"


async def test_unexpected_error_without_trace_still_returns_500_envelope() -> None:
    """无 trace_id 时 unexpected_error 仍能构造合法 ErrorResponse，不二次抛错。"""
    from companion.platform.http import ErrorResponse

    app = FastAPI()
    install_http(app)
    handler = _async_handler(app, Exception)

    response = await handler(_bare_request(), RuntimeError("boom"))

    assert response.status_code == 500
    body = _json_body(response)
    assert body["error"]["code"] == "INTERNAL_ERROR"
    assert body["trace_id"]
    # 兜底 trace_id 必须能通过契约模型校验（必填 Id）
    ErrorResponse.model_validate(body)
