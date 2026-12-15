"""Composition root for the five Day01 domains."""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import subprocess
import sys
import time
import traceback
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import starlette.routing as _sr
import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.types import Receive, Scope, Send

# ── Monkey-patch：Starlette lifespan 在 Windows + reload=True 下被 uvicorn
#   shutdown cancel 时会把 CancelledError 当作 error 打一长段 traceback，
#   即使 lifespan generator 里自己 try/except 也没用——异常发生在 Starlette
#   包的独立 task 里（starlette.routing.Router.lifespan 的 await receive()）。
#   这里定向 patch Router.lifespan，让 shutdown 期间的 CancelledError
#   走正常 shutdown.complete 路径而不是打 error。
_original_router_lifespan = _sr.Router.lifespan


async def _patched_router_lifespan(
    self: _sr.Router, scope: Scope, receive: Receive, send: Send
) -> None:
    started = False
    app: Any = scope.get("app")
    await receive()  # 等 lifespan.startup
    try:
        async with self.lifespan_context(app) as maybe_state:
            if maybe_state is not None:
                if "state" not in scope:
                    raise RuntimeError('The server does not support "state" in the lifespan scope.')
                scope["state"].update(maybe_state)
            await send({"type": "lifespan.startup.complete"})
            started = True
            await receive()  # 等 lifespan.shutdown（reload 模式 Ctrl+C 时这行被 cancel）
    except asyncio.CancelledError:
        # 预期内的 shutdown cancel（Ctrl+C / reload / SIGTERM）——
        # 不打 traceback，发 shutdown.complete 让 uvicorn 知道我们正常收工了。
        if started:
            with suppress(Exception):
                await send({"type": "lifespan.shutdown.complete"})
        return
    except BaseException:
        # 真异常（startup 失败、运行时异常等）照常报错，不吞
        exc_text = traceback.format_exc()
        if started:
            await send({"type": "lifespan.shutdown.failed", "message": exc_text})
        else:
            await send({"type": "lifespan.startup.failed", "message": exc_text})
        raise
    else:
        await send({"type": "lifespan.shutdown.complete"})


_sr.Router.lifespan = _patched_router_lifespan  # type: ignore[method-assign]


#              确保它们拿到的是已被 patch 的 starlette.routing.Router.lifespan
from companion.care.api import router as care_router  # noqa: E402
from companion.care.call_delivery import consume_call_delivery  # noqa: E402
from companion.care.call_reaper import CallReaperJob  # noqa: E402
from companion.care.daily_facts import SqlDailyFactsGateway  # noqa: E402
from companion.care.recovery_queue import RecoveryQueue  # noqa: E402
from companion.care.reminder_job import ReminderJob  # noqa: E402
from companion.care.reminders import CALL_INTERVAL  # noqa: E402
from companion.care.signaling_publisher import OfflineCallPublisher, SignalingCallPublisher  # noqa: E402
from companion.care.sql_calls import SqlCallRecords  # noqa: E402
from companion.care.sql_port import PostgresCareWrites  # noqa: E402
from companion.care.sql_reminders import PostgresReminderRepository  # noqa: E402
from companion.config import Settings, get_settings  # noqa: E402
from companion.contracts.events import CallDelivery, CallDeliveryPayload, CallResponse  # noqa: E402
from companion.contracts.ports import AuthContext, Authorizer, DomainPort  # noqa: E402
from companion.dialogue.api import router as dialogue_router  # noqa: E402
from companion.dialogue.defaults import build_dialogue_port  # noqa: E402
from companion.infra.db import create_engine, create_session_factory  # noqa: E402
from companion.infra.redis import create_redis  # noqa: E402
from companion.platform.api import router as platform_router  # noqa: E402
from companion.platform.authorizer import PlatformAuthorizer  # noqa: E402
from companion.platform.db_store import SqlPlatformRepository  # noqa: E402
from companion.platform.evidence import SpeechEvidenceWriter  # noqa: E402
from companion.platform.http import ContractError, install_http, ops  # noqa: E402
from companion.platform.idempotency import InMemoryIdempotencyStore, SqlIdempotencyStore  # noqa: E402
from companion.platform.port import PlatformPort  # noqa: E402
from companion.platform.speaker_port import HttpSpeakerPort, UnavailableSpeakerPort  # noqa: E402
from companion.platform.store import PlatformStore  # noqa: E402
from companion.platform.stream import verify_report_audio_token, verify_stream_token  # noqa: E402
from companion.platform.voiceprint_api import InMemoryVoiceprintStore, VoiceprintService  # noqa: E402
from companion.platform.voiceprint_registry import SqlVoiceprintRegistry  # noqa: E402
from companion.services.api import router as services_router  # noqa: E402
from companion.services.defaults import build_services_port  # noqa: E402
from companion.voice.api import SignalingPort  # noqa: E402
from companion.voice.api import router as voice_router  # noqa: E402
from companion.voice.domain_port import VoiceDomainPort  # noqa: E402
from companion.voice.runtime import SpeechConfig, SpeechRuntime  # noqa: E402

LOG = logging.getLogger(__name__)


def _now_utc() -> datetime:
    return datetime.now(UTC)


# ============================================================
# ★ Day01 Mock Ports —— care/services/dialogue 域还没真实 Port 实现，
#   这里用内存 mock 返回 dict，让 expose() → envelope() 链路能跑通。
#   后续各域真实 Port 落地时替换即可。
# ============================================================


class _MockCarePort:
    """care 域内存 Mock —— 工单 / 用药 / 健康 / 变更审批."""

    def __init__(self) -> None:
        now = _now_utc()
        self._orders: list[dict] = [
            {
                "order_id": "order_001",
                "elder_id": "elder_demo_a",
                "kind": "missed_dose",
                "source_event_id": "evt_001",
                "status": "open",
                "assignee_id": None,
                "detail": "降压药 08:00 未确认，已重试 2 次",
                "created_at": now,
                "building_id": "building_a",
                "closed_at": None,
                "resolution": None,
                "version": 1,
            },
            {
                "order_id": "order_002",
                "elder_id": "elder_demo_b",
                "kind": "sensitive_event",
                "source_event_id": "evt_002",
                "status": "open",
                "assignee_id": None,
                "detail": "System One 检测到头晕、站不稳",
                "created_at": now,
                "building_id": "building_b",
                "closed_at": None,
                "resolution": None,
                "version": 1,
            },
            {
                "order_id": "order_003",
                "elder_id": "elder_demo_c",
                "kind": "health_alert",
                "source_event_id": "evt_003",
                "status": "in_progress",
                "assignee_id": "staff_demo_a",
                "detail": "昨夜血压 178/105，超过 yellow 阈值",
                "created_at": now,
                "building_id": "building_a",
                "closed_at": None,
                "resolution": None,
                "version": 1,
            },
        ]
        self._plans: list[dict] = [
            {
                "plan_id": "plan_001",
                "elder_id": "elder_demo_a",
                "medication_label": "苯磺酸氨氯地平片 5mg",
                "schedule_times": ["08:00", "20:00"],
                "starts_on": "2026-12-01",
                "status": "active",
                "version": 2,
            },
            {
                "plan_id": "plan_002",
                "elder_id": "elder_demo_a",
                "medication_label": "二甲双胍 0.5g",
                "schedule_times": ["08:00", "12:00", "18:00"],
                "starts_on": "2026-12-01",
                "status": "active",
                "version": 1,
            },
        ]
        self._healths: list[dict] = [
            {
                "record_id": "hr_001",
                "elder_id": "elder_demo_a",
                "thread_id": "thread_hr_001",
                "recorded_at": now,
                "source": "self_report",
                "systolic": 142,
                "diastolic": 88,
                "sleep_hours": 7.5,
                "mood": "良好",
                "chief_complaint": None,
                "grade": "green",
                "review_state": "none",
                "missing_fields": [],
                "matched_rules": [],
            },
            {
                "record_id": "hr_002",
                "elder_id": "elder_demo_a",
                "thread_id": "thread_hr_002",
                "recorded_at": now,
                "source": "self_report",
                "systolic": 178,
                "diastolic": 105,
                "sleep_hours": 5,
                "mood": "一般",
                "chief_complaint": "头晕",
                "grade": "red",
                "review_state": "pending_staff",
                "missing_fields": [],
                "matched_rules": ["bp_high"],
            },
            {
                "record_id": "hr_003",
                "elder_id": "elder_demo_a",
                "thread_id": "thread_hr_003",
                "recorded_at": now,
                "source": "self_report",
                "systolic": 138,
                "diastolic": 82,
                "sleep_hours": 8,
                "mood": "良好",
                "chief_complaint": None,
                "grade": "green",
                "review_state": "none",
                "missing_fields": [],
                "matched_rules": [],
            },
        ]
        # seed 一条 plan change 让 doctor 审批测试能跑
        self._changes: list[dict] = [
            {
                "change_id": "change_001",
                "elder_id": "elder_demo_a",
                "plan_id": "plan_001",
                "base_plan_version": 2,
                "requested_by": "staff_demo_a",
                "changes": {"medication_label": "阿司匹林 100mg", "schedule_times": ["08:00"]},
                "reason": "血压偏高，原药剂量调整",
                "status": "pending",
                "requested_at": now.isoformat(),
                "reviewed_by": None,
                "reviewed_at": None,
                "review_note": None,
            },
        ]

    async def execute(self, operation: str, actor: AuthContext, arguments: dict) -> object:
        elder_id = arguments.get("elder_id")
        match operation:
            case "list_plans":
                items = [p for p in self._plans if elder_id is None or p["elder_id"] == elder_id]
                return {"items": items, "total": len(items), "limit": 50, "offset": 0}
            case "create_plan":
                body = arguments["body"]
                p = {
                    "plan_id": f"plan_mock_{len(self._plans) + 1}",
                    "elder_id": elder_id or actor.actor_id,
                    "medication_label": body.medication_label,
                    "schedule_times": body.schedule_times,
                    "starts_on": body.starts_on,
                    "status": "active",
                    "version": 1,
                }
                self._plans.append(p)
                return p
            case "update_plan":
                plan_id = arguments["plan_id"]
                plan = next(p for p in self._plans if p["plan_id"] == plan_id)
                plan["version"] += 1
                if (
                    hasattr(arguments["body"], "medication_label")
                    and arguments["body"].medication_label
                ):
                    plan["medication_label"] = arguments["body"].medication_label
                return plan
            case "confirm_reminder":
                body = arguments["body"]
                plan = next(p for p in self._plans if p["plan_id"] == arguments["plan_id"])
                return {
                    "reminder_id": body.reminder_id,
                    "plan_id": plan["plan_id"],
                    "elder_id": plan["elder_id"],
                    "scheduled_at": _now_utc(),
                    "plan_version": plan["version"],
                    "state": "confirmed",
                    "last_outcome": body.result,
                    "updated_at": _now_utc(),
                }
            case "list_work_orders":
                return {
                    "items": list(self._orders),
                    "total": len(self._orders),
                    "limit": 50,
                    "offset": 0,
                }
            case "get_work_order":
                return next(o for o in self._orders if o["order_id"] == arguments["order_id"])
            case "create_work_order":
                body = arguments["body"]
                existing = next(
                    (o for o in self._orders if o["source_event_id"] == body.source_event_id),
                    None,
                )
                if existing is not None:
                    return existing
                o = {
                    "order_id": f"order_mock_{len(self._orders) + 1}",
                    # OrderIn 不含身份/楼栋：长者取运行时上下文，楼栋落到演示楼栋。
                    "elder_id": actor.elder_id,
                    "kind": body.kind,
                    "source_event_id": body.source_event_id,
                    "status": "open",
                    "assignee_id": None,
                    "detail": body.detail,
                    "created_at": _now_utc(),
                    "building_id": "building_a",
                    "closed_at": None,
                    "resolution": None,
                    "version": 1,
                }
                self._orders.append(o)
                return o
            case "claim_work_order":
                order_id = arguments["order_id"]
                o = next(x for x in self._orders if x["order_id"] == order_id)
                o["status"] = "in_progress"
                o["assignee_id"] = actor.actor_id
                o["version"] += 1
                return o
            case "close_work_order":
                order_id = arguments["order_id"]
                o = next(x for x in self._orders if x["order_id"] == order_id)
                o["status"] = "closed"
                o["closed_at"] = _now_utc()
                o["version"] += 1
                return o
            case "record_health":
                body = arguments["body"]
                elder = elder_id or actor.elder_id or "elder_demo_a"
                h = {
                    "record_id": f"hr_mock_{len(self._healths) + 1}",
                    "elder_id": elder,
                    "thread_id": body.thread_id or f"thread_mock_{len(self._healths) + 1}",
                    "recorded_at": _now_utc(),
                    "source": "self_report",
                    "systolic": body.systolic,
                    "diastolic": body.diastolic,
                    "sleep_hours": body.sleep_hours,
                    "mood": body.mood,
                    "chief_complaint": body.chief_complaint,
                    "grade": body.grade or "green",
                    "review_state": "none",
                    "missing_fields": [],
                    "matched_rules": [],
                }
                self._healths.append(h)
                return h
            case "list_health_records":
                items = [h for h in self._healths if elder_id is None or h["elder_id"] == elder_id]
                items.sort(key=lambda r: r["recorded_at"], reverse=True)
                return {"items": items, "total": len(items), "limit": 50, "offset": 0}
            case "review_health":
                body = arguments["body"]
                # HealthReview: thread_id + decision(confirm|dismiss|follow_up|escalate) + note
                h = next(x for x in self._healths if x["thread_id"] == body.thread_id)
                state_map = {
                    "confirm": "resolved",
                    "dismiss": "resolved",
                    "follow_up": "pending_staff",
                    "escalate": "pending_doctor",
                }
                h["review_state"] = state_map.get(body.decision, "resolved")
                return h
            case "list_plan_changes":
                return {
                    "items": list(self._changes),
                    "total": len(self._changes),
                    "limit": 50,
                    "offset": 0,
                }
            case "request_plan_change":
                body = arguments["body"]
                c = {
                    "change_id": f"change_mock_{len(self._changes) + 1}",
                    "elder_id": body.elder_id,
                    "plan_id": body.plan_id,
                    "base_plan_version": body.base_plan_version,
                    "requested_by": actor.actor_id,
                    "reason": body.reason,
                    "changes": body.changes,
                    "status": "pending",
                    "requested_at": _now_utc(),
                    "reviewed_by": None,
                    "reviewed_at": None,
                    "review_note": None,
                }
                self._changes.append(c)
                return c
            case "review_plan_change":
                change_id = arguments["change_id"]
                body = arguments["body"]
                c = next(x for x in self._changes if x["change_id"] == change_id)
                # ChangeReview.decision = "approve"/"reject" → Change.status = "approved"/"rejected"
                c["status"] = "approved" if body.decision == "approve" else "rejected"
                c["reviewed_by"] = actor.actor_id
                c["reviewed_at"] = _now_utc()
                c["review_note"] = body.note
                return c
            case _:
                raise ContractError(503, "DEPENDENCY_UNAVAILABLE", f"care.{operation} 未实现")


class _MockServicesPort:
    """services 域内存 Mock —— media + daily report.

    注意：所有返回 dict 必须严格白名单过滤，对应 services/api.py 的 Contract schema
    （Contract 基类 extra="forbid"，多一个 schema 没有的键就 ResponseValidationError 500）。
    修复历史：PR #30 — media seed 删 artist/media_url/copyright_status 三越界键；
    get_playback 补齐 PlaybackGrant 5 键；update_media_progress 回显 MediaProgress 3 键。
    """

    # Media schema 精确 9 键（services/api.py L39-L41），一个不多一个不少
    _ALLOWED_MEDIA_KEYS = frozenset(
        {
            "media_id",
            "media_type",
            "title",
            "genre",
            "era",
            "duration_seconds",
            "license_ref",
            "status",
            "version",
        }
    )

    # PlaybackGrant schema 精确 5 键（services/api.py L76-L81）
    _ALLOWED_PLAYBACK_KEYS = frozenset(
        {
            "media_id",
            "playback_session_id",
            "playback_url",
            "expires_at",
            "content_type",
        }
    )

    # MediaProgress schema 精确 3 键（services/api.py L84-L87）
    _ALLOWED_PROGRESS_KEYS = frozenset({"playback_session_id", "position_seconds", "sequence"})

    def __init__(self) -> None:
        # 三个越界键 artist/media_url/copyright_status 已删（PR #30）
        # asset_ref 对应 public/ 下真实文件名（PR #35 钉板：services 域单一事实源）
        # asset_ref 严格对齐 public/ 下真实文件（member-05-asset-manifest.md）
        # 标题也按文件内容对齐，避免"越剧片名配昆曲视频"的语义错位
        self._media = [
            {
                "media_id": "media_opera_01",
                "title": "京剧·武生亮相",
                "media_type": "opera",
                "genre": "京剧",
                "era": None,
                "duration_seconds": 10,
                "license_ref": "lic_ai_teaching_01",
                "status": "published",
                "version": 1,
                "asset_ref": "01_京剧武生亮相_16x9_10s.mp4",
            },
            {
                "media_id": "media_opera_02",
                "title": "昆曲·水袖",
                "media_type": "opera",
                "genre": "昆曲",
                "era": None,
                "duration_seconds": 10,
                "license_ref": "lic_ai_teaching_01",
                "status": "published",
                "version": 1,
                "asset_ref": "02_昆曲水袖_9x16_10s.mp4",
            },
            {
                "media_id": "media_movie_01",
                "title": "老电影·竖屏胶片风格",
                "media_type": "movie",
                "genre": None,
                "era": "老电影风格",
                "duration_seconds": 10,
                "license_ref": "lic_ai_teaching_01",
                "status": "published",
                "version": 1,
                "asset_ref": "03_竖屏老电影_9x16_10s.mp4",
            },
            {
                "media_id": "media_movie_02",
                "title": "老电影·横屏胶片风格",
                "media_type": "movie",
                "genre": None,
                "era": "老电影风格",
                "duration_seconds": 10,
                "license_ref": "lic_ai_teaching_01",
                "status": "published",
                "version": 1,
                "asset_ref": "04_横屏老电影_16x9_10s.mp4",
            },
        ]
        self._progress_state: dict[str, dict] = {}

    async def execute(self, operation: str, actor: AuthContext, arguments: dict) -> object:
        match operation:
            case "check_playable":
                # platform 域 /stream/{media_id} 端点调用：重查素材 publish 状态 + 授权有效性
                # PR #35 钉板 b：token 只证身份不授内容权，每次请求必重查
                # PR #35 钉板语义：None=不可播任意原因（未发布/授权撤销/不存在）
                media_id = arguments["media_id"]
                for m in self._media:
                    if m["media_id"] == media_id:
                        # 钉板：asset_ref 无 fallback——services 域单一事实源
                        # （PR #35 真实现 self._assets 字典 key 不存在时 asset_ref=None）
                        asset_ref = m.get("asset_ref")
                        if not asset_ref:
                            return None
                        return {
                            "media_id": media_id,
                            "status": m["status"],
                            "license_ref": m["license_ref"],
                            "asset_ref": asset_ref,
                            "content_type": "video/mp4",
                        }
                return None  # 不存在 → 钉板统一：不可播
            case "search_media":
                filters = arguments.get("filters")
                items = [{k: m[k] for k in self._ALLOWED_MEDIA_KEYS if k in m} for m in self._media]
                if filters and getattr(filters, "genre", None):
                    items = [m for m in items if m.get("genre") == filters.genre]
                if filters and getattr(filters, "media_type", None):
                    items = [m for m in items if m.get("media_type") == filters.media_type]
                return {"items": items, "total": len(items), "limit": 50, "offset": 0}
            case "get_playback":
                media_id = arguments["media_id"]
                # playback_url 指向 platform 域即将建的公开流式端点
                # /stream/{media_id}?token={short_lived_jwt}（PR #30 预留形态）
                playback_url = f"/stream/{media_id}?token=mock_token_{media_id}"
                expires_at = _now_utc() + __import__("datetime").timedelta(minutes=10)
                session_id = f"pbs_{media_id}"
                return {
                    "media_id": media_id,
                    "playback_session_id": session_id,
                    "playback_url": playback_url,
                    "expires_at": expires_at,
                    "content_type": "video/mp4",
                }
            case "update_media_progress":
                # echo bug 修：body 是 MediaProgress 模型（expose body=MediaProgress），
                # 字段在 arguments["body"].playback_session_id / position_seconds / sequence，
                # 之前错从 arguments 根键取（永远取不到，用了 fallback 默认值）
                body = arguments.get("body")
                pb = getattr(body, "playback_session_id", None) or arguments.get(
                    "playback_session_id", "pbs_demo_01"
                )
                pos = getattr(body, "position_seconds", None) or arguments.get(
                    "position_seconds", 0.0
                )
                seq = getattr(body, "sequence", None) or arguments.get("sequence", 0)
                self._progress_state[pb] = {
                    "playback_session_id": pb,
                    "position_seconds": pos,
                    "sequence": seq,
                }
                return self._progress_state[pb]
            case "create_media":
                return {"media_id": f"media_mock_{len(self._media) + 1}"}
            case "update_media":
                return {"media_id": arguments["media_id"]}
            case "get_daily_report":
                # 端点声明的是 filters=ReportFilters，elder_id / business_date / format 全在
                # arguments["filters"] 里，根键永远取不到 —— 旧写法回退到 actor.elder_id，
                # 而家属会话的 elder_id 必为 None（家属身份不带个人上下文），
                # 结果 elder_id=None 触发 DailyReport 校验 → 500（PR #55 家属日报打不开的根因）。
                # 资源级授权已由 require_access → Authorizer.authorize 完成（按 filters.elder_id
                # 查绑定关系），这里只负责取对参数，不再用 actor 冒充请求方身份。
                filters = arguments.get("filters")
                elder_id = getattr(filters, "elder_id", None)
                if not isinstance(elder_id, str):
                    raise ContractError(422, "INVALID_REQUEST", "日报请求缺少长者标识。")
                if getattr(filters, "format", "json") == "audio":
                    # 与 services/port.py 对齐：语音日报 Day05 才落地，Mock 不冒充能出声
                    raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "日报语音合成尚未接入。")
                return {
                    "elder_id": elder_id,
                    "business_date": getattr(filters, "business_date", None) or _now_utc().date(),
                    "status": "ready",
                    "report_version": 1,
                    "summary": (
                        "奶奶今天精神很好～血压 142/88 正常，昨晚睡了 7.5 小时。"
                        "主动和小伴聊了 3 次，共 25 分钟。"
                    ),
                    "audio_url": None,
                    "updated_at": _now_utc().isoformat(),
                }
            case "get_report_audio":
                # F6 直调合同（services 域 execute 分发）：(elder_id, business_date) → bytes | None
                # Mock 无音频缓存 → 一律 None；平台端点据此映射 404 AUDIO_NOT_FOUND
                return None
            case _:
                raise ContractError(503, "DEPENDENCY_UNAVAILABLE", f"services.{operation} 未实现")


class _MockDialoguePort:
    """dialogue 域内存 Mock —— System One + S2 responder."""

    async def execute(self, operation: str, actor: AuthContext, arguments: dict) -> object:
        if operation != "create_dialogue":
            raise ContractError(503, "DEPENDENCY_UNAVAILABLE", f"dialogue.{operation} 未实现")
        body = arguments["body"]
        text = (
            body.text
            if hasattr(body, "text")
            else (body.get("text") if isinstance(body, dict) else "")
        )
        text = text or ""
        text.lower()
        route, reply, media_action = "agent", "嗯嗯，奶奶说的我都听着呢～您今天心情怎么样呀？", None
        if "越剧" in text or "红楼梦" in text:
            route, reply, media_action = (
                "direct",
                "好的，这就为您播放越剧《红楼梦》选段",
                {"type": "play", "media_id": "media_opera_01", "volume": None},
            )
        elif "地道战" in text or "老电影" in text:
            route, reply, media_action = (
                "direct",
                "为您播放老电影《地道战》",
                {"type": "play", "media_id": "media_movie_01", "volume": None},
            )
        elif "天气" in text:
            route, reply = "direct", "今天北京晴天，22 度，适合出门晒晒太阳～"
        elif "头晕" in text or "难受" in text or "跌倒" in text:
            route, reply = "handoff", "奶奶您先坐好，我马上通知护工过来看看！"
        elif "戏曲" in text or "豫剧" in text:
            route, reply, media_action = (
                "direct",
                "好的，为您播放豫剧《穆桂英挂帅》",
                {"type": "play", "media_id": "media_opera_02", "volume": None},
            )
        return {
            "reply_text": reply,
            "route": route,
            "needs_clarification": False,
            "client_action": media_action,
        }


# ============================================================
# ★ FastAPI 装配
# ============================================================


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    engine = create_engine(settings)
    redis = create_redis(settings)
    app.state.session_factory = create_session_factory(engine)
    recovery: RecoveryQueue | None = None
    app.state.redis = redis
    # ★ 语音启动探测（方案 A）：后台任务，不阻塞 FastAPI startup
    # companion 启动时立刻把 8765/TLS/token 错配暴露到日志，
    # 而不是等用户打开 pad 才发现 banner 卡住"正在连接语音..."
    if _speech is not None:
        # 后台探测（短生命周期，不保存引用）
        asyncio.create_task(_speech.probe())  # noqa: RUF006
    # ★ 8765 看门狗：运行中掉线（被 kill / 端口被抢 / 机器休眠唤醒）自动拉起。
    # 没有它，8765 一挂就是 /rtc/offer 持续 503、前端无限"语音断开了，2 秒后自动重连"。
    # 只在生产装配（db + 默认 authorizer + 语音已启用）下开，避免测试环境拉起进程。
    watchdog: asyncio.Task[None] | None = None
    if (
        _speech is not None
        and settings.platform_store == "db"
        and app.state.uses_default_authorizer
    ):
        watchdog = asyncio.create_task(_signaling_watchdog(settings))
    if settings.platform_store == "db" and app.state.uses_default_authorizer:
        repo = SqlPlatformRepository(app.state.session_factory)
        authorizer = PlatformAuthorizer(repo, voiceprint_ref_secret=settings.voiceprint_ref_secret)
        app.state.authorizer = authorizer

        async def authorize_elder(actor: AuthContext, elder_id: str) -> bool:
            return await authorizer.authorize(actor, "get_elder", {"elder_id": elder_id})

        async def authorize_building(actor: AuthContext, building_id: str) -> bool:
            return await repo.has_building_access(actor.actor_id, building_id)

        if settings.dialogue_port == "real" and settings.mcp_tool_enabled:
            recovery = RecoveryQueue(app.state.session_factory, _speech)
        app.state.domain_ports["care"] = PostgresCareWrites(
            app.state.session_factory,
            recovery=recovery,
            clock=_now_utc,
            resolve_building=repo.building_of_elder,
            authorize_thread=repo.owns_active_thread,
            authorize_elder=authorize_elder,
            authorize_building=authorize_building,
            work_order_scope=repo.active_work_order_scope,
            elder_scope=repo.active_elder_scope,
            building_of_room=repo.building_of_room,
            speech=_speech,
            push_staff_call=(_speech.push_staff_event if _speech is not None else None),
            online_staff=(_speech.online_staff_ids if _speech is not None else None),
            push_elder_call=(_speech.push_elder_event if _speech is not None else None),
            close_call_room=(_speech.close_bridge_room if _speech is not None else None),
            # 通话超时/拒接补建求助工单要定位现场：设备与物理房间从平台绑定反查。
            device_room_of_elder=repo.device_room_of_elder,
        )
        app.state.domain_ports["platform"] = PlatformPort(
            repo,
            on_binding_revoked=_on_binding_revoked,
            voiceprints=VoiceprintService(
                store=SqlVoiceprintRegistry(app.state.session_factory),
                speaker=_speaker_port,
                secret=settings.voiceprint_ref_secret,
                idempotency=SqlIdempotencyStore(app.state.session_factory),
            ),
        )
        # services 域重建（与 platform db 形态同步）：
        # authorizer 已替换为 Sql 版 PlatformAuthorizer，session_factory 已就绪；
        # 偏好仓储随 session_factory 自动切 SqlPreferenceRepo（services/defaults.py 工厂口径）。
        services_port = build_services_port(
            settings,
            authorizer=app.state.authorizer,
            session_factory=app.state.session_factory,
            care=SqlDailyFactsGateway(app.state.session_factory),
        )
        app.state.domain_ports["services"] = services_port
        # 对话域必须跟着换到同一实例：否则真库模式下偏好/记忆仍写内存版仓储，
        # 求助/敏感工单也不会落进看板读的 PostgreSQL care 端口。
        if settings.dialogue_port == "real":
            app.state.domain_ports["dialogue"] = build_dialogue_port(
                settings=settings,
                failure_sink=recovery,
                services=services_port,
                care=app.state.domain_ports["care"],
            )
    try:
        async with AsyncExitStack() as stack:
            if recovery is not None:
                await stack.enter_async_context(recovery.running())
            if app.state.care_reminder_job is not None:
                job = app.state.care_reminder_job(app.state.session_factory)
                await stack.enter_async_context(job.running())
            # 真人通话响铃超时收口：护工掉线/不接时把悬挂的 ringing 转 no_answer，
            # 否则长者端永远停在"正在呼叫"。只在装了 Sql 通话仓储时起（内存形态没有表）。
            calls = getattr(app.state.domain_ports.get("care"), "calls", None)
            if isinstance(calls, SqlCallRecords):
                await stack.enter_async_context(CallReaperJob(calls).running())
            yield
    except asyncio.CancelledError:
        # uvicorn shutdown（Ctrl+C / SIGTERM）时会 cancel lifespan 的
        # receive 队列，Starlette/uvicorn 组合在 Windows 上会把这次
        # 取消作为 error 打一长段 traceback；这里定向吞掉，finally
        # 里的资源清理仍然照常执行。
        pass
    finally:
        if watchdog is not None:
            watchdog.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await watchdog
        if _speech is not None:
            await _speech.aclose()
        await redis.aclose()
        await engine.dispose()


def create_app(
    *,
    authorizer: Authorizer | None = None,
    domain_ports: Mapping[str, DomainPort] | None = None,
    signaling_port: SignalingPort | None = None,
    signaling_origins: tuple[str, ...] = (),
    care_reminder_job: Callable[[async_sessionmaker[AsyncSession]], ReminderJob] | None = None,
    web_dist: Path | None = None,
    pad_dist: Path | None = None,
    # /stream 公开端点配置；None 时跳过注册（纯测试场景）
    stream_jwt_secret: str | None = None,
    stream_jwt_ttl_seconds: int = 600,
    jwt_algorithm: str = "HS256",
) -> FastAPI:
    app = FastAPI(title="SentryX_颐养", version="1.0.0", lifespan=lifespan)
    app.state.authorizer = authorizer
    app.state.uses_default_authorizer = authorizer is _default_authorizer
    app.state.domain_ports = dict(domain_ports or {})
    app.state.signaling_port = signaling_port
    # 真人通话：护工通知 WS 需要拿到 SpeechRuntime（signaling_port 的生产实现）。
    # 用 getattr 兜底，测试注入的 mock 没有 push_staff_event 时不影响启动。
    app.state.speech_runtime = signaling_port
    app.state.care_reminder_job = care_reminder_job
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

    # ── 语音健康检查端点（方案 A）──
    # companion 启动探测 + 手动刷新探测，方便运维/排查
    @app.get("/health/voice")
    async def health_voice() -> dict[str, object]:
        if _speech is None:
            return {
                "voice": "disabled",
                "reason": "SPEECH_INTERNAL_TOKEN 未配置（显式关闭）",
                "signaling_url": _settings.speech_signaling_url,
            }
        ok = await _speech.probe()
        return {
            "voice": "ok" if ok else "down",
            "signaling_url": _settings.speech_signaling_url,
            "tls_insecure": _settings.speech_tls_insecure,
            "internal_token_set": bool(_settings.speech_internal_token),
        }

    # ── 公开流式端点 GET /stream/{media_id}?token={jwt} ──
    # 钉板：必须在 mount("/", StaticFiles) 之前注册，否则被根挂载遮蔽
    if stream_jwt_secret is not None:

        @app.get("/stream/{media_id}")
        async def stream_media(
            media_id: str,
            token: str,
            request: Request,
        ) -> Response:
            payload = verify_stream_token(
                token,
                stream_jwt_secret=stream_jwt_secret,
                stream_jwt_ttl_seconds=stream_jwt_ttl_seconds,
                jwt_algorithm=jwt_algorithm,
            )

            if payload["media_id"] != media_id:
                raise HTTPException(403, "TOKEN_MEDIA_MISMATCH")

            # ── F7：每请求重查设备绑定（token 只证身份不授内容权） ──
            platform_port = request.app.state.domain_ports.get("platform")
            if platform_port is None:
                raise HTTPException(503, "PLATFORM_UNAVAILABLE")
            repo = platform_port._repo
            device_binding = await repo.current_binding_version(payload["device_id"])
            if device_binding is None:
                raise HTTPException(403, "DEVICE_UNBOUND")

            services_port = request.app.state.domain_ports.get("services")
            if services_port is None:
                raise HTTPException(503, "SERVICES_UNAVAILABLE")

            playable = await services_port.execute(
                "check_playable",
                AuthContext(
                    actor_id="stream-anon",
                    role="operator",
                    identity_mode="generic",
                ),
                {"media_id": media_id},
            )

            # 钉板①：None = 不可播任意原因（未发布/授权撤销/不存在），
            # services 域单一事实源收口，platform 不再重复查 status/license_ref
            if playable is None:
                raise HTTPException(403, "MEDIA_UNPLAYABLE")

            # 钉板③：补真流式——从 public/{asset_ref} 读文件字节
            # services 域真实现：asset_ref 为 media_id 字符串（self._assets 字典 key）
            # 实际文件路径在 public/ 下（素材清单登记）；Mock 也按同规则映射
            asset_ref = playable.get("asset_ref")
            if not asset_ref:
                raise HTTPException(404, "ASSET_REF_MISSING")

            # 锚定项目根（Path("public") 依赖 CWD，dev.ps1 / pytest 下可能漂移）
            _PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
            _PUBLIC_DIR = _PROJECT_ROOT / "public"
            _PUBLIC_ROOT = _PUBLIC_DIR.resolve()

            def _inside_public(candidate: Path) -> bool:
                # ★ resolve() 把 .. 和符号链接都摊平，再比对锚定根，挡住路径遍历读 .env
                return candidate.resolve().is_relative_to(_PUBLIC_ROOT)

            asset_path = _PUBLIC_DIR / f"{asset_ref}.mp4"
            if not (_inside_public(asset_path) and asset_path.is_file()):
                # 兼容 services 域 asset_ref 直接存文件名的情况
                asset_path = _PUBLIC_DIR / str(asset_ref)
            if not (_inside_public(asset_path) and asset_path.is_file()):
                # ★ 越界与"文件不存在"同码 404，不给攻击者区分信号
                raise HTTPException(404, "ASSET_NOT_FOUND")

            # 安全红线：公开接口绝不返回服务器内部文件路径；
            # X-Stream-Asset 同时踩 latin-1 编码红线（中文路径 UnicodeEncodeError），
            # 按成员五钉板一并删除
            return Response(
                content=asset_path.read_bytes(),
                media_type=playable.get("content_type", "video/mp4"),
                headers={
                    "X-Stream-Media": media_id,
                    "Cache-Control": "no-store",
                },
            )

        # ── F6：公开验签端点 GET /report-audio/{elder_id} ──
        # 同 /stream 模式：短寿命 report-audio token 验签 → 重查绑定 → 取音频
        @app.get("/report-audio/{elder_id}")
        async def report_audio(
            elder_id: str,
            token: str,
            business_date: str,
            request: Request,
        ) -> Response:
            payload = verify_report_audio_token(
                token,
                stream_jwt_secret=stream_jwt_secret,
                stream_jwt_ttl_seconds=stream_jwt_ttl_seconds,
                jwt_algorithm=jwt_algorithm,
            )

            # 比对路径 elder_id 与 token 内 elder_id（防篡改）
            if payload["elder_id"] != elder_id:
                raise HTTPException(403, "TOKEN_ELDER_MISMATCH")

            # 比对 query business_date 与 token 内 business_date
            try:
                query_date = date.fromisoformat(business_date)
            except ValueError as exc:
                raise HTTPException(400, "INVALID_BUSINESS_DATE") from exc
            if payload["business_date"] != query_date.isoformat():
                raise HTTPException(403, "TOKEN_BUSINESS_DATE_MISMATCH")

            # ── 每请求重查绑定：家属-长者 access_binding + elder 存在 ──
            platform_port = request.app.state.domain_ports.get("platform")
            if platform_port is None:
                raise HTTPException(503, "PLATFORM_UNAVAILABLE")
            repo = platform_port._repo
            # 家属-长者授权绑定重查（没绑定立即失效，token 只证身份不授内容权）
            if not await repo.has_access(payload["actor_id"], elder_id):
                raise HTTPException(403, "NO_ACTIVE_BINDING")
            elder = await repo.get_entity("elders", elder_id)
            if elder is None:
                raise HTTPException(404, "ELDER_NOT_FOUND")

            # ── 调 services 直调合同取音频字节（走 DomainPort.execute，同 check_playable 先例） ──
            services_port = request.app.state.domain_ports.get("services")
            if services_port is None:
                raise HTTPException(503, "SERVICES_UNAVAILABLE")
            audio = await services_port.execute(
                "get_report_audio",
                AuthContext(
                    actor_id="report-audio-anon",
                    role="operator",
                    identity_mode="generic",
                ),
                {"elder_id": elder_id, "business_date": query_date},
            )
            if audio is None:
                raise HTTPException(404, "AUDIO_NOT_FOUND")
            if not isinstance(audio, bytes):
                raise HTTPException(502, "AUDIO_CONTRACT_DRIFT")

            return Response(
                content=audio,
                media_type="audio/mpeg",
                headers={"Cache-Control": "no-store"},
            )

    if pad_dist is not None:
        # Pad 配置注入：读取 index.html 后替换占位值，把 Settings 里的 pad_idle_timeout_sec
        # 注入给前端 window.__PAD_CONFIG__。必须在 StaticFiles mount 之前注册，否则被根挂载遮蔽。
        @app.get("/pad", response_class=HTMLResponse)
        async def pad_index() -> HTMLResponse:
            html_path = pad_dist / "index.html"
            raw = html_path.read_text(encoding="utf-8")
            raw = raw.replace(
                "window.__PAD_CONFIG__ = {idleTimeoutSec: 10};",
                f"window.__PAD_CONFIG__ = {{idleTimeoutSec: {_settings.pad_idle_timeout_sec}}};",
            )
            return HTMLResponse(content=raw)

        app.mount("/pad", StaticFiles(directory=pad_dist, html=True), name="pad")
    if web_dist is not None:
        app.mount("/", StaticFiles(directory=web_dist, html=True), name="web")
    global _active_dialogue_port
    _active_dialogue_port = app.state.domain_ports.get("dialogue")
    return app


web_build = Path("frontend/web")
pad_build = Path("frontend/pad/dist")

_settings = get_settings()

_default_store = PlatformStore()
# 声纹候选要用的伪名密钥：空则 voiceprint_candidates() 返回空（fail-closed）
_default_authorizer = PlatformAuthorizer(
    _default_store, voiceprint_ref_secret=_settings.voiceprint_ref_secret
)

# 生产 ServicesPort（成员5 Day06 装配工厂）：模块加载时 session_factory 尚未就绪，
# 先以 session_factory=None 建内存版（演示形态）；lifespan db 模式下重建。
_services_port = build_services_port(
    _settings, authorizer=_default_authorizer, session_factory=None
)

# Dialogue Port 按 settings 切换：real=Day02 完整链路（默认），mock=无依赖演示
# 成员 2 Day03 E05 入口测试需要 real 模式，所以默认 real。
# 注入 services 后偏好/记忆走真实直调合同；注入 care 后工单与看板共用同一个端口。
_care_port = _MockCarePort()
_dialogue_port = (
    build_dialogue_port(services=_services_port, care=_care_port)
    if _settings.dialogue_port == "real"
    else _MockDialoguePort()
)

# 语音证据（M-02 复算）：转写/播放回执落 JSONL，目录为空时整体关闭
_evidence = SpeechEvidenceWriter(_settings.speech_evidence_dir)

# 半双工裁决：播放回执要截断对话记忆，需拿到 create_app 最终装配的 dialogue 端口
_active_dialogue_port: object | None = None


async def _on_playback_receipt(event: dict[str, object]) -> None:
    """播放回执：证据落盘＋按已播时长截断未播部分（被打断的回复未播部分不入记忆）。"""
    await _evidence.write(event)
    apply = getattr(_active_dialogue_port, "apply_playback_receipt", None)
    if apply is None:
        return
    payload = event.get("payload") or {}
    if not isinstance(payload, dict):
        return
    try:
        apply(
            str(payload.get("turn_id") or ""),
            int(payload.get("played_ms") or 0),
            bool(payload.get("completed")),
        )
    except (TypeError, ValueError):
        LOG.warning("播放回执截断记忆失败 turn_id=%s", payload.get("turn_id"))


async def _on_speaker_frame(frame: dict[str, object]) -> None:
    """8765 回传的内部帧 speaker_match → 四档判定 + 待提升结论（此处不提升、不写库）。"""
    device_id = frame.get("device_id")
    token = frame.get("candidate_token")
    similarity = frame.get("similarity")
    if not isinstance(device_id, str) or not isinstance(token, str):
        return
    if not isinstance(similarity, (int, float)) or isinstance(similarity, bool):
        return
    authorizer = app.state.authorizer
    if not isinstance(authorizer, PlatformAuthorizer):
        return
    decision = await authorizer.on_speaker_match(device_id, token, float(similarity))
    # 只记档位与分数：日志不出现 elder_id、姓名或房间号
    LOG.info(
        "声纹判定 mode=%s score=%.4f reason=%s",
        decision.mode,
        decision.confidence,
        decision.reason,
    )


async def _on_binding_revoked(device_id: str) -> None:
    """E13 + U4：撤销/换绑时同时清语音通道与声纹会话态（向量不删，退房才删）。"""
    authorizer = app.state.authorizer
    if isinstance(authorizer, PlatformAuthorizer):
        authorizer.clear_device_identity(device_id)
    if _speech is not None:
        await _speech.close_device(device_id)


def _delivery_from_response(response: CallResponse) -> CallDelivery:
    """call.response（平板接听/拒接）→ call.delivery（care 域落库口径）。

    三个标识沿用回执原值：care 侧靠 call_id 找尝试行，event_id 用来判重放，
    occurred_at 用来拒收晚到的旧状态。
    """
    return CallDelivery(
        event_id=response.event_id,
        occurred_at=response.occurred_at,
        trace_id=response.trace_id,
        payload=CallDeliveryPayload(
            call_id=response.payload.call_id,
            status=response.payload.status,
        ),
    )


async def _on_call_response(payload: dict[str, Any]) -> None:
    """U5 回执消费：平板接听/拒接后，把 call.response 转成 delivery 语义落 care 域。

    runtime 侧已做过一次校验（voice/runtime.py 的 call.response.v1 分支），
    这里再 validate 一次是为了拿到类型化对象，不靠 dict 索引硬取字段。
    """
    try:
        response = CallResponse.model_validate(payload)
    except ValidationError:
        LOG.debug("ignore malformed call.response payload")
        return
    repo = PostgresReminderRepository(app.state.session_factory)
    try:
        outcome = await consume_call_delivery(_delivery_from_response(response), repository=repo)
    except Exception:
        # runtime 侧对钩子是 suppress(Exception)：这里不记就彻底查不到回执为什么没落库
        LOG.exception(
            "call receipt persist failed event_id=%s trace_id=%s",
            response.event_id,
            response.trace_id,
        )
        return
    # ★ trace_id 必须打：平板回填后与调度侧同一条，grep 一次就能串起"调度→推送→回执"
    # 只记结论与链路标识，不记长者/设备信息；unknown_call 属设备重放，正常不抛
    LOG.info("call receipt outcome=%s trace_id=%s", outcome, response.trace_id)


# 语音能力开关：空 SPEECH_INTERNAL_TOKEN = 显式关闭（_speech=None，voice 端口不挂载，
# signaling_port=None → /rtc/* 503、/ws/signaling 1013）。
# 构造零副作用：不建连、不起任务、不读模型；连接只在首次 offer()/serve() 的 _ensure_channel 建立。
_speech = (
    SpeechRuntime(
        SpeechConfig.from_settings(_settings),
        on_transcript=_evidence.write,
        on_playback=_on_playback_receipt,
        on_speaker=_on_speaker_frame,
        # 回执钩子只在真库形态挂：内存形态没有 care 表可落，挂了也只会 unknown_call
        on_call_response=_on_call_response if _settings.platform_store == "db" else None,
    )
    if _settings.speech_internal_token
    else None
)


def _build_care_reminder_job(sessions: async_sessionmaker[AsyncSession]) -> ReminderJob:
    """生产形态的提醒调度：仓储与 outbox 共用真库实现，设备/楼栋从平台表反查。

    语音未配（_speech is None）时用必抛的离线桩：提醒发不出去这件事必须留痕，
    走到 escalation_deadline 照常转护工工单，不能静默消失。
    """
    repo = PostgresReminderRepository(sessions)
    platform = SqlPlatformRepository(sessions)
    return ReminderJob(
        repository=repo,
        outbox=repo,
        publisher=(
            SignalingCallPublisher(_speech.push_event)
            if _speech is not None
            else OfflineCallPublisher()
        ),
        resolve_device=platform.device_of_elder,
        resolve_building=platform.building_of_elder,
        clock=_now_utc,
        poll_interval=timedelta(seconds=_settings.care_reminder_poll_seconds),
        call_validity=CALL_INTERVAL,
    )


def _local_ipv4() -> list[str]:
    """枚举本机非回环 IPv4，与 make_dev_cert.py 同款，让各成员的局域网地址自动进白名单。"""
    addresses: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            host = info[4][0]
            if isinstance(host, str):
                addresses.add(host)
    except OSError:
        pass
    return sorted(addr for addr in addresses if not addr.startswith("127."))


# 配置里的静态 origin + 本机所有 IPv4 的 http/https:8000：平板用局域网 IP 访问时 WS 不再 403
# 每个成员 clone 后无需手填自己的 IP——本机网卡地址在启动时自动放行
_origin_list = [o.strip() for o in _settings.signaling_origins.split(",") if o.strip()]
for _ip in _local_ipv4():
    _origin_list.extend((f"http://{_ip}:8000", f"https://{_ip}:8000"))
_signaling_origins = tuple(dict.fromkeys(_origin_list))


# 声纹服务端口：未配内部 token = 显式关闭（一律 503），不假装成功
_speaker_port = (
    HttpSpeakerPort(_settings.voiceprint_base_url, _settings.voiceprint_internal_token)
    if _settings.voiceprint_internal_token
    else UnavailableSpeakerPort()
)
# 内存形态的默认装配；platform_store=db 时 lifespan 换成 Sql 版（回执表 + 声纹表）
_voiceprints = VoiceprintService(
    store=InMemoryVoiceprintStore(),
    speaker=_speaker_port,
    secret=_settings.voiceprint_ref_secret,
    idempotency=InMemoryIdempotencyStore(),
)
_domain_ports: dict[str, DomainPort] = {
    "platform": PlatformPort(
        _default_store, on_binding_revoked=_on_binding_revoked, voiceprints=_voiceprints
    ),
    "care": _care_port,
    "services": _services_port,
    "dialogue": _dialogue_port,
}
if _speech is not None:
    _domain_ports["voice"] = VoiceDomainPort(_speech)

app = create_app(
    authorizer=_default_authorizer,
    domain_ports=_domain_ports,
    signaling_port=_speech,
    signaling_origins=_signaling_origins,
    # 提醒调度只在真库形态装配：内存形态没有 care 表；开关给本地真库调试留静音档
    care_reminder_job=(
        _build_care_reminder_job
        if _settings.platform_store == "db" and _settings.care_reminder_job_enabled
        else None
    ),
    web_dist=web_build if web_build.is_dir() else None,
    pad_dist=pad_build if pad_build.is_dir() else None,
    stream_jwt_secret=_settings.stream_jwt_secret,
    stream_jwt_ttl_seconds=_settings.stream_jwt_ttl_seconds,
    jwt_algorithm=_settings.jwt_algorithm,
)


def _project_root() -> Path:
    """仓库根（src/companion/main.py → 上三级）。抽成函数便于测试替换日志落点。"""
    return Path(__file__).resolve().parents[2]


def _signaling_port_open(host: str, port: int, timeout: float = 0.3) -> bool:
    """TCP 探测信令端口是否已有服务监听（不发 WS 消息，不污染上游会话表）。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _signaling_launch_args(settings: Settings, host: str, port: int, root: Path) -> list[str]:
    """拼出自建语音信令的启动参数，与 scripts/dev.ps1 段②逐条对齐。

    用 sys.executable（companion 所在 venv 的 python）而非 `uv run python`：
    用户从 IDE 直接跑 companion.exe 时 PATH 里未必有 uv，但解释器一定装齐了 aiortc。
    证书路径按项目根解析为绝对路径，避免 IDE 从不同 CWD 启动时加载不到。
    """
    script = root / "scripts" / "voice_signaling_service.py"
    args = [
        sys.executable,
        str(script),
        "--host",
        host,
        "--port",
        str(port),
        "--funasr-url",
        f"wss://127.0.0.1:{os.getenv('FUNASR_PORT', '10096')}",
        "--funasr-insecure",
        "--token",
        settings.speech_internal_token,
    ]
    # 8765 必须 wss：companion 侧 SPEECH_SIGNALING_URL 是 wss://，证书缺失会握手失败。
    # 路径与 dev.ps1 同一套（TLS_CERTFILE/TLS_KEYFILE，缺则回落 deploy/dev-tls）。
    cert = Path(settings.tls_certfile or "deploy/dev-tls/cert.pem")
    key = Path(settings.tls_keyfile or "deploy/dev-tls/key.pem")
    cert_path = cert if cert.is_absolute() else root / cert
    key_path = key if key.is_absolute() else root / key
    if cert_path.is_file() and key_path.is_file():
        args += ["--certfile", str(cert_path), "--keyfile", str(key_path)]
    # 少了这两个参数，8765 的 _maybe_match 会在入口直接 return，声纹永远不比对
    if settings.voiceprint_internal_token:
        args += [
            "--voiceprint-url",
            settings.voiceprint_base_url,
            "--voiceprint-token",
            settings.voiceprint_internal_token,
        ]
    return args


def _ensure_signaling_service(settings: Settings) -> str | None:
    """companion 启动前确保 8765 信令在跑；没跑就按 dev.ps1 同款参数拉起。

    根治"用户在 IDE 里直接启动 companion、不走 dev.ps1 → 8765 无人拉起 →
    /rtc/offer 持续 503 → 前端无限『语音断开了，2 秒后自动重连』"。
    语音显式关闭（无 token）或信令指向远端时不托管，返回 None 不打印。
    拉起失败不阻塞 companion：HTTP/工单等能力照常可用，失败原因写进横幅与日志。
    """
    if not settings.speech_internal_token:
        return None

    parsed = urlparse(settings.speech_signaling_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 8765
    if host not in {"127.0.0.1", "localhost", "::1"}:
        return f"🎤 信令：远端地址 {host}:{port}，不自动拉起"

    if _signaling_port_open(host, port):
        return f"🎤 信令：复用已运行的服务 {host}:{port}"

    root = _project_root()
    args = _signaling_launch_args(settings, host, port, root)
    log_path = root / "logs" / "voice_signaling.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with log_path.open("a", encoding="utf-8") as log_file:
            # CREATE_NO_WINDOW：建不可见控制台且子进程继承它。不能用
            # DETACHED_PROCESS——venv 的 python.exe 是跳转启动器，会再拉一层
            # 真解释器；父进程无控制台时 Windows 会给那层子进程新开可见控制台
            # （Windows Terminal 黑窗），用户关窗即杀 8765，看门狗再拉再弹窗。
            flags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                if sys.platform == "win32"
                else 0
            )
            # args 全部由本地配置拼装，无 shell、无外部输入拼接
            subprocess.Popen(
                args,
                cwd=str(root),
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                creationflags=flags,
            )
    except OSError as exc:
        return f"🎤 信令：自启失败——{type(exc).__name__}: {exc}"

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if _signaling_port_open(host, port):
            return f"🎤 信令：已自动拉起 {host}:{port}（日志 logs/voice_signaling.log）"
        time.sleep(0.25)
    return f"🎤 信令：自启超时——30s 内未监听 {host}:{port}，详见 logs/voice_signaling.log"


async def _signaling_watchdog(settings: Settings, interval_s: float = 10.0) -> None:
    """运行期 8765 自愈：每 10 秒探一次，掉线就按 dev.ps1 同款参数重新拉起。

    _ensure_signaling_service 内部已处理"语音关闭 / 远端地址 / 端口已占用"
    三种跳过，失败也只记日志，不会把 companion 拖垮。
    """
    while True:
        try:
            line = await asyncio.to_thread(_ensure_signaling_service, settings)
            if line and "已自动拉起" in line:
                LOG.warning("8765 看门狗：%s", line)
        except Exception as exc:
            LOG.warning("8765 看门狗异常：%s: %s", type(exc).__name__, exc)
        await asyncio.sleep(interval_s)


def _probe_line_sync() -> str:
    """同步跑一次语音探测，返回一行 banner 字符串。

    用于 companion.run() 的启动 banner，让 dev.ps1（reload=True）的终端
    里直接看到语音链路通不通，而不是等 lifespan 里那条 asyncio 子进程日志。
    """
    if _speech is None:
        return "🎤 语音：未配置 SPEECH_INTERNAL_TOKEN（显式关闭）"
    try:
        ok = asyncio.run(_speech.probe())
    except Exception as exc:
        return f"🎤 语音：探测异常 {type(exc).__name__}: {exc}"
    if ok:
        url = _speech.config.signaling_url
        return f"🎤 语音：OK → {url}"
    return "🎤 语音：FAILED（日志里见详情）"


def _tls_files_ready(certfile: str, keyfile: str) -> bool:
    """证书字段成对且文件真实存在时才启用 HTTPS。

    只判"配置非空"不够：新人 clone 后 .env 可能已填路径、但还没跑过
    scripts/make_dev_cert.py（deploy/dev-tls 被 .gitignore 忽略），此时若直接
    把不存在的路径交给 uvicorn，会在加载证书阶段抛异常退出，比明文开发更难排查。
    因此这里只放行"两字段都有值 + 两个文件都在盘上"，其余一律退回 HTTP。

    路径按**启动时的当前目录**解析：与把相对路径交给 uvicorn 的语义一致，也和项目里
    `var/`、`deploy/` 的相对路径约定保持统一。从非仓库根启动会解析不到，结果是静默
    退回 HTTP 而不是崩——这是有意的降级，不要改成"找不到就抛异常"。
    """
    if not certfile or not keyfile:
        return False
    return Path(certfile).is_file() and Path(keyfile).is_file()


def run() -> None:
    # ── 启动前打印正确访问地址，抵消 uvicorn 打印 "0.0.0.0:8000" 的误导 ──
    # host 必须监听 0.0.0.0（平板要通过局域网 IP 访问），但客户端浏览器不能连 0.0.0.0。
    # 横幅协议与实际启动方式必须同源判定，否则会出现"提示 https、实际 http"的误导
    _tls_ready = _tls_files_ready(_settings.tls_certfile, _settings.tls_keyfile)
    _proto = "https" if _tls_ready else "http"
    _ips = ["127.0.0.1", *_local_ipv4()]

    # ★ 先确保 8765 在跑再探测：用户从 IDE 直接跑 companion 时不会经过 dev.ps1，
    # 没有这段就会因为 8765 没人拉起而持续 503（前端无限"语音断开了，2 秒后重连"）。
    # 端口已有服务则复用，不重复拉起；失败/远端/语音关闭都不阻塞 companion 启动。
    _signaling_line = _ensure_signaling_service(_settings)

    # ★ 语音同步探测（方案 A 增强）：在 print banner 里同步跑 probe，
    # 这样 dev.ps1（reload=True）和手动 uvicorn（不带 reload）都能直接看到结果。
    # asyncio.create_task(lifespan) 里那条保留做运行时自动探测。
    _voice_line = _probe_line_sync()

    print(f"\n{'=' * 56}")
    print(f"  companion 启动中（{_proto}://0.0.0.0:8000）")
    if _signaling_line:
        print(f"  {_signaling_line}")
    print(f"  {_voice_line}")
    print("  👉 浏览器请访问：")
    for _ip in _ips:
        print(f"     {_proto}://{_ip}:8000/        登录页")
        print(f"     {_proto}://{_ip}:8000/docs    Swagger")
    print("  ⚠ 不要复制上面 uvicorn 那行 0.0.0.0:8000 到浏览器！")
    print(f"{'=' * 56}\n")

    # HTTPS 需 certfile/keyfile 成对提供且文件存在；缺任一或文件缺失则退回 HTTP，
    # 避免半配置静默起不来，也避免证书被删后启动直接崩
    if _tls_ready:
        uvicorn.run(
            "companion.main:app",
            host="0.0.0.0",
            port=8000,
            reload=True,
            ssl_certfile=_settings.tls_certfile,
            ssl_keyfile=_settings.tls_keyfile,
        )
    else:
        uvicorn.run("companion.main:app", host="0.0.0.0", port=8000, reload=True)
