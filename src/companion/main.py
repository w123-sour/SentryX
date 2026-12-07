"""FastAPI 应用入口：装配配置、鉴权、适配器、数据库与路由。"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from companion.api.v1.health import router as health_router
from companion.api.v1.router import router as v1_router
from companion.config import get_settings
from companion.infra.adapters import (
    get_asr_adapter,
    get_his_adapter,
    get_media_adapter,
    get_notification_adapter,
    get_tts_adapter,
)
from companion.infra.db import create_engine, create_session_factory
from companion.infra.redis import create_redis
from companion.rtc.peer import PeerManager
from companion.rtc.signaling import router as rtc_router
from companion.security.auth import TokenManager
from companion.security.guards import GuardViolation
from companion.security.rbac import InMemoryPermissionRepository
from companion.system_one.mock import get_classifier

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    engine = create_engine(settings)

    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)
    app.state.redis = create_redis(settings)  # 延迟连接，不阻塞启动
    app.state.token_manager = TokenManager(settings)
    app.state.permission_repo = InMemoryPermissionRepository()  # 可注入真实实现
    app.state.classifier = get_classifier(settings)
    app.state.notification = get_notification_adapter(settings)
    app.state.asr = get_asr_adapter(settings)
    app.state.tts = get_tts_adapter(settings)
    app.state.his = get_his_adapter(settings)
    app.state.media = get_media_adapter(settings)
    app.state.peer_manager = PeerManager()

    logging.getLogger("companion").info("companion 骨架启动完成 env=%s", settings.app_env)
    yield
    await engine.dispose()
    await app.state.redis.aclose()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Companion - 语音陪伴工单智能体",
        version="0.1.0",
        description="CCRC 康养社区 3D 数字人后端 FastAPI 骨架",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],  # 骨架阶段放行，生产按配置收敛
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(health_router)
    app.include_router(v1_router)
    app.include_router(rtc_router)

    @app.exception_handler(GuardViolation)
    async def guard_violation_handler(request: Request, exc: GuardViolation) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": exc.status_code, "message": exc.message},
        )

    return app


app = create_app()


def run() -> None:
    """console script 入口：companion。"""
    uvicorn.run("companion.main:app", host="0.0.0.0", port=8000, reload=True)
