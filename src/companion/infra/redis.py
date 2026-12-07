"""Redis 连接：会话状态与限流。延迟连接，骨架阶段不阻塞启动。"""

from __future__ import annotations

import redis.asyncio as redis

from companion.config import Settings


def create_redis(settings: Settings) -> redis.Redis:
    return redis.from_url(settings.redis_url, decode_responses=True)
