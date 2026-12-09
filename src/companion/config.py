"""应用配置：所有环境变量集中在这里读取，业务代码不直接读 os.environ。"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # 应用
    app_env: Literal["dev", "test", "prod"] = "dev"
    app_name: str = "companion"
    log_level: str = "INFO"
    secret_key: str = "dev-only-secret-change-me-please-use-32bytes"

    # 数据库
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/companion"
    db_echo: bool = False
    # ★ 平台仓储形态：memory=进程内（默认，教学/本地调试），db=真库（生产）
    platform_store: Literal["memory", "db"] = "memory"

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # JWT
    jwt_algorithm: str = "HS256"
    jwt_access_ttl_seconds: int = 3600
    device_token_ttl_seconds: int = 86400
    staff_token_ttl_seconds: int = 28800
    family_token_ttl_seconds: int = 604800
    # Stream 公开端点短寿命 token（成员 5 钉板 b：只证身份不授内容权，10 分钟过期）
    stream_jwt_secret: str = "dev-only-stream-secret-change-me"
    stream_jwt_ttl_seconds: int = 600  # 10 分钟

    # Dialogue Port：real=Day02 完整链路（默认，成员 2 Day03 入口测试用），mock=无依赖演示模式
    dialogue_port: Literal["real", "mock"] = "real"

    # System One
    system_one_provider: Literal["mock", "chinese-jev", "laya"] = "mock"
    system_one_confidence_threshold: float = Field(default=0.85, ge=0.0, le=1.0)

    # 外部依赖适配器
    asr_adapter: Literal["mock", "real"] = "mock"
    tts_adapter: Literal["mock", "real"] = "mock"
    notification_adapter: Literal["mock", "real"] = "mock"
    his_adapter: Literal["mock", "real"] = "mock"
    media_adapter: Literal["mock", "real"] = "mock"

    # 微信推送：公众号模板消息（默认形态，预留 channel 字段便于切换）
    wechat_channel: Literal["official_account"] = "official_account"
    wechat_app_id: str = ""
    wechat_app_secret: str = ""
    wechat_template_id: str = ""
    wechat_token: str = ""
    wechat_encoding_aes_key: str = ""

    # Agent 约束
    max_tool_calls: int = Field(default=8, ge=1, le=32)


@lru_cache
def get_settings() -> Settings:
    return Settings()
