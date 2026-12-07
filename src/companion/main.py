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
from companion.platform.http import install_http, ops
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
    return app


pad_build = Path("frontend/pad/dist")
app = create_app(pad_dist=pad_build if pad_build.is_dir() else None)


def run() -> None:
    uvicorn.run("companion.main:app", host="127.0.0.1", port=8000, reload=True)
