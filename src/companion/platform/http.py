"""Shared transport and fail-closed composition for the new API."""

import hashlib
import inspect
import logging
import re
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Annotated, Any, cast
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.exceptions import HTTPException as StarletteHTTPException

from companion.contracts.models import Error, ErrorResponse, Id
from companion.contracts.models import Response as Result
from companion.contracts.ports import AuthContext, Authorizer, DomainPort

ERROR_CODES = {
    400: "NEGOTIATION_INVALID",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    409: "STATE_CONFLICT",
    422: "VALIDATION_ERROR",
    503: "DEPENDENCY_UNAVAILABLE",
}
logger = logging.getLogger(__name__)

# A non-bearer fingerprint for checking that a delayed operation still belongs
# to the originally authenticated session. Never persist the bearer itself.
session_fingerprint: ContextVar[str | None] = ContextVar("session_fingerprint", default=None)


def fingerprint_for_hash(token_hash: str) -> str:
    return hashlib.sha256(("care-recovery:" + token_hash).encode()).hexdigest()


class ContractError(HTTPException):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(status_code, message)
        self.code = code


def unavailable() -> HTTPException:
    return HTTPException(503, "该功能的服务尚未接入。")


def _trace(request: Request) -> Id:
    """取 trace_id 并兜底：WebSocket 握手不走 add_trace 中间件，state 里没有该属性。

    ★ 原来三个异常处理器直接读 request.state.trace_id，WS 被拒时处理器自身抛
    AttributeError，把真实拒绝码掩成 500（成员4排查 F2 时踩到）。兜底生成一个
    合法 Id —— ErrorResponse.trace_id 是必填 Id，不能给空串。
    """
    return cast(Id, getattr(request.state, "trace_id", None) or uuid4().hex)


bearer = HTTPBearer(auto_error=False)


async def authenticated(
    request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
) -> AuthContext:
    if credentials is None:
        raise HTTPException(401, "请先登录。")
    provider: Authorizer | None = request.app.state.authorizer
    actor = await provider.authenticate(credentials.credentials) if provider else None
    if actor is None:
        raise HTTPException(401, "凭证无效或已过期。")
    if actor.role == "device":
        digest = hashlib.sha256(credentials.credentials.encode()).hexdigest()
        session_fingerprint.set(fingerprint_for_hash(digest))
    return actor


Actor = Annotated[AuthContext, Depends(authenticated)]
ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    status: {"model": ErrorResponse} for status in ERROR_CODES
}


def envelope(request: Request, data: object) -> dict[str, object]:
    return {"data": data, "error": None, "trace_id": request.state.trace_id}


async def require_access(
    request: Request, actor: AuthContext, operation: str, arguments: dict[str, object]
) -> None:
    provider: Authorizer = request.app.state.authorizer
    if not await provider.authorize(actor, operation, arguments):
        raise HTTPException(403, "当前身份无权访问此资源。")


def install_http(app: FastAPI) -> None:
    @app.middleware("http")
    async def add_trace(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.trace_id = uuid4().hex
        marker = session_fingerprint.set(None)
        try:
            response = await call_next(request)
        finally:
            session_fingerprint.reset(marker)
        response.headers["X-Trace-Id"] = request.state.trace_id
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        message = error.detail if isinstance(error.detail, str) else "请求失败。"
        code = (
            error.code
            if isinstance(error, ContractError)
            else ERROR_CODES.get(error.status_code, "HTTP_ERROR")
        )
        result = ErrorResponse(
            error=Error(code=code, message=message),
            trace_id=_trace(request),
        )
        return JSONResponse(result.model_dump(), error.status_code, headers=error.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, _: RequestValidationError) -> JSONResponse:
        return await http_error(request, HTTPException(422, "请求字段无效。"))

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, error: Exception) -> JSONResponse:
        trace_id = _trace(request)
        logger.error("unhandled request error trace_id=%s type=%s", trace_id, type(error).__name__)
        result = ErrorResponse(
            error=Error(code="INTERNAL_ERROR", message="服务暂时无法处理请求。"), trace_id=trace_id
        )
        return JSONResponse(result.model_dump(), 500, headers={"X-Trace-Id": trace_id})


def expose(
    router: APIRouter,
    domain: str,
    method: str,
    path: str,
    operation: str,
    result: Any,
    *,
    body: Any = None,
    filters: Any = None,
    roles: tuple[str, ...] = (),
    idempotent: bool = False,
    binary: bool = False,
) -> None:
    """Register a typed transport endpoint without duplicating domain implementation."""

    async def endpoint(request: Request, actor: AuthContext, **arguments: object) -> object:
        if roles and actor.role not in roles:
            raise HTTPException(403, "当前角色无权执行此操作。")
        await require_access(request, actor, operation, arguments)
        # 注入 request.state.trace_id 到 arguments —— 供 DomainPort 内部 trace 记录对齐响应 header；
        # 同时也注入到 actor（AuthContext.trace_id Optional），两处都能消费
        arguments["trace_id"] = request.state.trace_id
        provider: DomainPort | None = request.app.state.domain_ports.get(domain)
        if provider is None:
            raise unavailable()
        value = await provider.execute(operation, actor, arguments)
        if binary and isinstance(value, Response):
            return value
        return envelope(request, value)

    parameter = inspect.Parameter
    items = [parameter("request", parameter.KEYWORD_ONLY, annotation=Request)]
    items.append(parameter("actor", parameter.KEYWORD_ONLY, annotation=Actor))
    for name in re.findall(r"\{(\w+)\}", path):
        items.append(parameter(name, parameter.KEYWORD_ONLY, annotation=Id))
    if body is not None:
        items.append(parameter("body", parameter.KEYWORD_ONLY, annotation=body))
    if filters is not None:
        items.append(
            parameter("filters", parameter.KEYWORD_ONLY, annotation=Annotated[filters, Query()])
        )
    if idempotent:
        key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]
        items.append(parameter("idempotency_key", parameter.KEYWORD_ONLY, annotation=key))
    cast(Any, endpoint).__signature__ = inspect.Signature(items)
    responses = ERROR_RESPONSES.copy()
    if binary:
        responses[200] = {"content": {"audio/wav": {}, "application/octet-stream": {}}}
    router.add_api_route(
        path,
        endpoint,
        name=operation,
        operation_id=operation,
        methods=[method],
        response_model=Result[result],
        responses=responses,
    )


ops = APIRouter(tags=["ops"])


@ops.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@ops.get("/metrics", response_class=PlainTextResponse, responses=ERROR_RESPONSES)
async def metrics(request: Request, actor: Actor) -> str:
    if actor.role != "operator":
        raise HTTPException(403, "当前角色无权查看指标。")
    await require_access(request, actor, "metrics", {})
    provider = request.app.state.domain_ports.get("platform")
    if provider is None:
        raise unavailable()
    return str(await provider.execute("metrics", actor, {}))
