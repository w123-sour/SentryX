"""Composition root for the five Day01 domains."""

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from companion.care.api import router as care_router
from companion.config import get_settings
from companion.contracts.ports import Authorizer, DomainPort
from companion.dialogue.api import router as dialogue_router
from companion.infra.db import create_engine, create_session_factory
from companion.infra.redis import create_redis
from companion.platform.api import router as platform_router
from companion.platform.authorizer import PlatformAuthorizer
from companion.platform.db_store import SqlPlatformRepository
from companion.platform.http import install_http, ops
from companion.platform.port import PlatformPort
from companion.platform.store import PlatformStore
from companion.services.api import router as services_router
from companion.voice.api import SignalingPort
from companion.voice.api import router as voice_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    engine = create_engine(settings)
    redis = create_redis(settings)
    app.state.session_factory = create_session_factory(engine)
    app.state.redis = redis
    # ★ 默认运行形态切真库：仅当用的是导入期内存默认装配时才换，保护测试注入的 Fake；
    #   测试走 ASGITransport 不触发 lifespan，CI 不受影响
    if settings.platform_store == "db" and app.state.authorizer is _default_authorizer:
        repo = SqlPlatformRepository(app.state.session_factory)
        app.state.authorizer = PlatformAuthorizer(repo)
        app.state.domain_ports["platform"] = PlatformPort(repo)
    try:
        yield
    finally:
        await redis.aclose()
        await engine.dispose()


def create_app(
    *,
    authorizer: Authorizer | None = None,
    domain_ports: Mapping[str, DomainPort] | None = None,
    signaling_port: SignalingPort | None = None,
    signaling_origins: Sequence[str] = (),
    pad_dist: Path | None = None,
    backoffice_dist: Path | None = None,
    family_dist: Path | None = None,
) -> FastAPI:
    app = FastAPI(title="SentryX_颐养", version="1.0.0", lifespan=lifespan)
    app.state.authorizer = authorizer
    app.state.domain_ports = dict(domain_ports or {})
    app.state.signaling_port = signaling_port
    app.state.signaling_origins = frozenset(signaling_origins)
    install_http(app)
    for router in (
        ops,
        platform_router,
        dialogue_router,
        care_router,
        voice_router,
        services_router,
    ):
        app.include_router(router)
    if pad_dist is not None:
        app.mount("/pad", StaticFiles(directory=pad_dist, html=True), name="pad")
    if backoffice_dist is not None:
        app.mount(
            "/backoffice", StaticFiles(directory=backoffice_dist, html=True), name="backoffice"
        )
    if family_dist is not None:
        app.mount("/family", StaticFiles(directory=family_dist, html=True), name="family")
    return app


pad_build = Path("frontend/pad/dist")
backoffice_build = Path("frontend/backoffice")
family_build = Path("frontend/family")

# ★ 装配默认用真实平台实现；测试仍可传 Fake 覆盖，create_app() 无参保持 fail-closed
_default_store = PlatformStore()
_default_authorizer = PlatformAuthorizer(_default_store)
app = create_app(
    authorizer=_default_authorizer,
    domain_ports={"platform": PlatformPort(_default_store)},
    pad_dist=pad_build if pad_build.is_dir() else None,
    backoffice_dist=backoffice_build if backoffice_build.is_dir() else None,
    family_dist=family_build if family_build.is_dir() else None,
)


def run() -> None:
    uvicorn.run("companion.main:app", host="127.0.0.1", port=8000, reload=True)
