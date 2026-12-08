"""Day01 合同守卫：冻结 DTO 的校验规则与四类样例，谁改坏合同这里立刻红。"""

import pytest
from pydantic import ValidationError

from companion.contracts.models import ErrorResponse, Page, Response
from companion.contracts.ports import AuthContext
from companion.services.api import DailyReport, Media, MediaPatch


def test_daily_report_empty_shape() -> None:
    """空日不伪造：status=empty 不得携带摘要/音频/版本。"""
    with pytest.raises(ValidationError):
        DailyReport.model_validate(
            {
                "elder_id": "elder_demo_a",
                "business_date": "2026-12-01",
                "status": "empty",
                "summary": "空日不该有摘要",
            }
        )


def test_daily_report_ready_requires_version() -> None:
    """ready 必须同时具备摘要与版本，缺一即拒。"""
    with pytest.raises(ValidationError):
        DailyReport.model_validate(
            {
                "elder_id": "elder_demo_a",
                "business_date": "2026-12-07",
                "status": "ready",
                "summary": "有摘要但没有版本",
            }
        )
    ready = DailyReport.model_validate(
        {
            "elder_id": "elder_demo_a",
            "business_date": "2026-12-07",
            "status": "ready",
            "summary": "摘要与版本齐全",
            "report_version": 1,
        }
    )
    assert ready.report_version == 1


def test_media_patch_only_genre_era_clearable() -> None:
    """PATCH 只有 genre/era 可显式清空；省略字段与显式 null 严格区分。"""
    with pytest.raises(ValidationError):
        MediaPatch.model_validate({"expected_version": 1, "title": None})
    cleared = MediaPatch.model_validate({"expected_version": 1, "genre": None})
    assert cleared.genre is None and cleared.era is None
    # 只带 expected_version、没有任何变更 → 同样拒绝
    with pytest.raises(ValidationError):
        MediaPatch.model_validate({"expected_version": 1})
    # 省略 title（不传）是合法的最小变更
    assert MediaPatch.model_validate({"expected_version": 1, "genre": "昆曲"}).genre == "昆曲"


def test_contract_rejects_extra_field() -> None:
    """统一契约拒绝未声明字段（extra=forbid）。"""
    with pytest.raises(ValidationError):
        DailyReport.model_validate(
            {
                "elder_id": "elder_demo_a",
                "business_date": "2026-12-07",
                "status": "empty",
                "undeclared_field": "x",
            }
        )
    with pytest.raises(ValidationError):
        MediaPatch.model_validate({"expected_version": 1, "genre": "昆曲", "unknown_field": 1})


# ---------------------------------------------------------------------------
# SupportGateway 三类样例（常量 dict，供成员 2 写 Tool Fake 对照）
# ---------------------------------------------------------------------------

SUPPORT_GATEWAY_SAMPLES: dict[str, dict[str, object]] = {
    "preference_normal": {
        "call": {
            "operation": "get_preferences",
            "auth_context": {
                "actor_id": "pad_demo_01",
                "role": "device",
                "device_id": "pad_demo_01",
                "elder_id": "elder_demo_a",
                "identity_mode": "verified",
            },
        },
        "response": {
            "items": [
                {
                    "elder_id": "elder_demo_a",
                    "key": "preferred_name",
                    "value": "王阿姨",
                    "status": "active",
                    "source_event_id": "evt_demo_01",
                }
            ]
        },
    },
    "preference_empty": {
        "call": {
            "operation": "get_preferences",
            "auth_context": {
                "actor_id": "pad_demo_02",
                "role": "device",
                "device_id": "pad_demo_02",
                "elder_id": "elder_demo_b",
                "identity_mode": "verified",
            },
        },
        "response": {"items": []},
    },
    "preference_denied_generic": {
        "call": {
            "operation": "get_preferences",
            "auth_context": {
                "actor_id": "family_visitor",
                "role": "family",
                "identity_mode": "generic",
            },
        },
        "error": {"code": "FORBIDDEN", "message": "通用模式不可读取个人偏好。"},
    },
}


def test_support_gateway_samples_shapes() -> None:
    """三类样例自洽：普通恰一条 active、空态是空列表不是报错、generic 明确拒绝。"""
    normal = SUPPORT_GATEWAY_SAMPLES["preference_normal"]
    normal_call = normal["call"]
    assert isinstance(normal_call, dict)
    context = AuthContext.model_validate(normal_call["auth_context"])
    assert context.identity_mode == "verified" and context.elder_id == "elder_demo_a"
    normal_response = normal["response"]
    assert isinstance(normal_response, dict)
    items = normal_response["items"]
    assert isinstance(items, list) and len(items) == 1
    first = items[0]
    assert isinstance(first, dict)
    assert first["key"] == "preferred_name" and first["status"] == "active"

    empty_response = SUPPORT_GATEWAY_SAMPLES["preference_empty"]["response"]
    assert isinstance(empty_response, dict)
    assert empty_response["items"] == []

    denied = SUPPORT_GATEWAY_SAMPLES["preference_denied_generic"]
    denied_call = denied["call"]
    assert isinstance(denied_call, dict)
    generic = AuthContext.model_validate(denied_call["auth_context"])
    assert generic.identity_mode == "generic" and generic.elder_id is None
    denied_error = denied["error"]
    assert isinstance(denied_error, dict)
    assert denied_error["code"] == "FORBIDDEN"


# ---------------------------------------------------------------------------
# 四类 HTTP 样例（格式照 contracts/fixtures/http.examples.json；
# 进共享文件需另走合同 PR，先冻结在本文件）
# ---------------------------------------------------------------------------

HTTP_SAMPLES: dict[str, dict[str, object]] = {
    "media_search_normal": {
        "query": {"media_type": "opera", "limit": 20, "offset": 0},
        "headers": {"Authorization": "Bearer <device-token>"},
        "response": {
            "data": {
                "items": [
                    {
                        "media_id": "media_opera_01",
                        "media_type": "opera",
                        "title": "天仙配",
                        "genre": "黄梅戏",
                        "era": None,
                        "duration_seconds": 5400,
                        "license_ref": "lic_demo_01",
                        "status": "published",
                        "version": 1,
                    }
                ],
                "limit": 20,
                "offset": 0,
                "total": 1,
            },
            "error": None,
            "trace_id": "trace_demo_10",
        },
    },
    "media_search_empty": {
        "query": {"q": "不存在的片名", "limit": 20, "offset": 0},
        "headers": {"Authorization": "Bearer <device-token>"},
        "response": {
            "data": {"items": [], "limit": 20, "offset": 0, "total": 0},
            "error": None,
            "trace_id": "trace_demo_11",
        },
    },
    "family_report_forbidden": {
        "query": {"elder_id": "elder_unbound", "business_date": "2026-12-07"},
        "headers": {"Authorization": "Bearer <family-token-unbound>"},
        "response": {
            "data": None,
            "error": {"code": "FORBIDDEN", "message": "当前身份无权访问此资源。"},
            "trace_id": "trace_demo_12",
        },
    },
    "family_report_audio_missing": {
        "query": {"elder_id": "elder_demo_a", "business_date": "2026-12-07", "format": "audio"},
        "headers": {"Authorization": "Bearer <family-token-bound>"},
        "response": {
            "data": None,
            "error": {"code": "NOT_FOUND", "message": "该日期暂无摘要音频。"},
            "trace_id": "trace_demo_13",
        },
    },
}


def test_http_samples_follow_envelope_contract() -> None:
    """四类样例符合统一信封：成功 {data,error:null,trace_id}，失败 {data:null,error,trace_id}。"""
    assert set(HTTP_SAMPLES) == {
        "media_search_normal",
        "media_search_empty",
        "family_report_forbidden",
        "family_report_audio_missing",
    }
    for name, sample in HTTP_SAMPLES.items():
        payload = sample["response"]
        assert isinstance(payload, dict), name
        if payload["error"] is None:
            envelope = Response[dict[str, object]].model_validate(payload)
            data = envelope.data
            assert isinstance(data, dict), name
            if "items" in data:
                page = Page[Media].model_validate(data)
                assert page.total == len(page.items), name
        else:
            error = ErrorResponse.model_validate(payload)
            assert error.data is None, name
            assert error.error.code in {"FORBIDDEN", "NOT_FOUND"}, name
