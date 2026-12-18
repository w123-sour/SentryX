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
    # care 提醒调度（用药提醒的心脏）：只有 db 形态才装配，见 main.py 的 _build_care_reminder_job
    care_reminder_job_enabled: bool = True  # 本地真库调试嫌工单吵可设 false
    care_reminder_poll_seconds: int = Field(default=30, ge=1)  # 一轮扫描间隔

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
    # MCP 工单（Day09）：同进程 in-memory transport；默认关闭，E26 验收通过后开启。
    mcp_tool_enabled: bool = False
    mcp_tool_timeout_ms: int = Field(default=2000, ge=1)
    mcp_tool_max_retries: int = Field(default=1, ge=0, le=3)

    # 语音信令上游（课堂语音进程，外部服务；companion 只做信令代理，不直连 ASR）
    # 空 SPEECH_INTERNAL_TOKEN = 语音能力显式关闭：_speech=None、voice 端口不挂载、
    # signaling_port=None → /rtc/* 503、/ws/signaling 1013。与 ASR_ADAPTER/TTS_ADAPTER 不重叠，
    # 后两者是 dialogue 侧适配器开关。SPEECH_SIGNALING_URL 端口/路径以实际提供方为准。
    speech_signaling_url: str = "wss://127.0.0.1:8765/ws"
    speech_internal_token: str = ""
    speech_agent_uid: str = "agent001"
    # device_id → 课堂 uid 的 JSON 对象字符串；空=按 device_id 原样映射
    speech_device_uids: str = ""
    speech_tls_insecure: bool = True
    speech_connect_timeout_ms: int = Field(default=3000, ge=1)
    speech_request_timeout_ms: int = Field(default=8000, ge=1)
    # /ws/signaling 允许的 Origin（逗号分隔）；默认含本地 http/https 回环源，反代按实际追加
    signaling_origins: str = "http://127.0.0.1:8000,https://127.0.0.1:8000"
    # 声纹（U4）：8766 独立进程，宿主运行、不进 docker-compose
    # 空 VOICEPRINT_INTERNAL_TOKEN = 声纹关闭（不下发候选、不派生伪名），与语音开关互不牵连
    # 该 token 必须独立，不回落 SPEECH_INTERNAL_TOKEN：语音服务无权调声纹服务
    voiceprint_base_url: str = "http://127.0.0.1:8766"
    voiceprint_internal_token: str = ""
    # CAMPPlus ONNX 路径；留空或文件不存在时 8766 回落 fixed 后端（只验链路与阈值）
    voiceprint_model_path: str = ""
    # 伪名密钥：vpr_ = HMAC-SHA256(secret, elder_id)[:24]；空=声纹候选关闭。轮换会使全部向量失联
    voiceprint_ref_secret: str = ""
    # 语音证据 JSONL 目录（只有 device_id/turn_id/trace_id 与文本长度，不含身份与原文）
    speech_evidence_dir: str = "var/evidence"
    # companion 自身 HTTPS：两字段都非空时 run() 以 TLS 启动（secure cookie 才生效）
    # 留空 = HTTP 明文开发兼容；只填一个也按 HTTP 处理，避免半配置启动失败
    tls_certfile: str = ""
    tls_keyfile: str = ""

    # System One：mock=关键词表；chinese-jev/laya=本地 OpenAI 兼容推理服务
    system_one_provider: Literal["mock", "chinese-jev", "laya"] = "mock"
    system_one_confidence_threshold: float = Field(default=0.85, ge=0.0, le=1.0)
    # 真实 S1 端点：base_url 指到 OpenAI 兼容根（代码自动补 /chat/completions）
    system_one_base_url: str = ""
    system_one_api_key: str = ""
    system_one_model: str = ""
    # S1 时间预算：既是异步等待上限，也是 HTTP 调用超时
    system_one_timeout_ms: int = Field(default=200, ge=1)

    # System Two：OpenAI 兼容 Chat Completions；provider 为空或凭证不全 = 未接通（回退 UX-04）
    s2_provider: Literal["", "openai-compatible", "deepseek", "qwen"] = ""
    s2_api_key: str = ""
    s2_base_url: str = ""
    s2_model: str = ""
    s2_timeout_ms: int = Field(default=1500, ge=1)
    # 思考模式透传（火山方舟豆包等支持 thinking 参数的供应商用）：
    # 空=不带该字段（DeepSeek/Qwen 等不认）；disabled/enabled/auto=透传 thinking.type
    s2_thinking: Literal["", "disabled", "enabled", "auto"] = ""
    # S2 function calling：只读工具（用药/天气/片库）循环，provider 未接通时不生效；
    # 单次工具超时独立于单跳 HTTP 预算，调用总数受 MAX_TOOL_CALLS 约束。
    s2_tools_enabled: bool = True
    s2_tool_timeout_ms: int = Field(default=2000, ge=1)

    # 外部依赖适配器
    asr_adapter: Literal["mock", "real"] = "mock"
    tts_adapter: Literal["mock", "real"] = "mock"
    notification_adapter: Literal["mock", "real"] = "mock"
    his_adapter: Literal["mock", "real"] = "mock"
    media_adapter: Literal["mock", "real"] = "mock"
    # 向量生成（长期记忆语义检索）：real=OpenAI 兼容 embeddings 接口，须 1024 维模型
    embedding_adapter: Literal["mock", "real"] = "mock"
    embedding_api_key: str = ""
    embedding_base_url: str = ""
    embedding_model: str = ""
    # 服务端截断维度（随请求携带 dimensions）：模型原生维度 > 1024 时填 1024
    # 对齐仓储红线；留空则用模型原生维度
    embedding_dimension: int | None = Field(default=None, ge=1)
    embedding_timeout_ms: int = Field(default=20000, ge=1)

    # 微信推送：公众号模板消息（默认形态，预留 channel 字段便于切换）
    wechat_channel: Literal["official_account"] = "official_account"
    wechat_app_id: str = ""
    wechat_app_secret: str = ""
    wechat_template_id: str = ""
    wechat_token: str = ""
    wechat_encoding_aes_key: str = ""

    # Pad 前端配置：对话播报完后多少秒无新对话自动回待机（麦不关，只进 KWS 检测）
    pad_idle_timeout_sec: int = Field(default=10, ge=0, le=600)

    # Agent 约束
    max_tool_calls: int = Field(default=8, ge=1, le=32)


@lru_cache
def get_settings() -> Settings:
    return Settings()
