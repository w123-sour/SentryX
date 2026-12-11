"""TTS 出网脱敏：选择性脱敏，三层逻辑。

保护段（健康指标后）→ 保留，不脱敏
脱敏段（剂量/身份/联系方式）→ 替换为「若干」
保留段（时间、序号）→ 原样

规则确认：
- 健康数值（血压、体温、血糖、心率…）✅ 长者要听清 → 保留
- 用药剂量（mg、片、粒、ml…）❌ 云端禁止 → 脱敏
- 身份/联系信息（手机号、年份、身份证…）❌ 禁止 → 脱敏
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "voice_signaling_service.py"


def load_signaling_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("voice_signaling_service", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["voice_signaling_service"] = module
    spec.loader.exec_module(module)
    return module


# ---------- 保护段：健康数值必须保留 ----------


def test_blood_pressure_preserved() -> None:
    """血压 178/105 是长者自报，要完整播报，不脱敏。"""
    module = load_signaling_module()
    cleaned, masked = module.sanitize_for_tts("王奶奶血压 178/105，记得按时吃药哦")
    assert masked is False
    assert "178" in cleaned
    assert "105" in cleaned


def test_body_temperature_preserved() -> None:
    """体温 36.5℃ 保留。"""
    module = load_signaling_module()
    cleaned, masked = module.sanitize_for_tts("今天体温 36.5 度，正常的")
    assert masked is False
    assert "36.5" in cleaned


def test_heart_rate_preserved() -> None:
    """心率 72 次/分 保留。"""
    module = load_signaling_module()
    cleaned, masked = module.sanitize_for_tts("心率 72 次，挺平稳的")
    assert masked is False
    assert "72" in cleaned


def test_height_weight_preserved() -> None:
    """身高体重保留。"""
    module = load_signaling_module()
    cleaned, masked = module.sanitize_for_tts("身高 160 公分，体重 55 公斤")
    assert masked is False
    assert "160" in cleaned
    assert "55" in cleaned


# ---------- 脱敏段：剂量数字必须脱敏 ----------


def test_dose_arabic_masked() -> None:
    """阿拉伯剂量 5mg / 3.14mg → 脱敏。"""
    module = load_signaling_module()
    cleaned, masked = module.sanitize_for_tts("苯磺酸氨氯地平片 5mg，饭后吃，每日 3.14mg")
    assert masked is True
    assert "5mg" not in cleaned
    assert "3.14mg" not in cleaned
    assert cleaned.count("若干") == 2


def test_dose_chinese_masked() -> None:
    """中文剂量 两片 / 半片 / 三粒 → 脱敏。"""
    module = load_signaling_module()
    cleaned, masked = module.sanitize_for_tts("吃两片降压药，再加半片维生素")
    assert masked is True
    assert "两" not in cleaned
    assert "半" not in cleaned
    assert cleaned.count("若干") == 2


def test_dose_generic_pill_masked() -> None:
    """通用剂量数字+单位：10片 → 脱敏。"""
    module = load_signaling_module()
    cleaned, masked = module.sanitize_for_tts("一共要吃 10 片药哦")
    assert masked is True
    assert "10" not in cleaned
    assert "若干" in cleaned


# ---------- 脱敏段：身份/联系信息必须脱敏 ----------


def test_phone_masked() -> None:
    """11 位手机号 → 脱敏。"""
    module = load_signaling_module()
    cleaned, masked = module.sanitize_for_tts("紧急联系电话 13812345678")
    assert masked is True
    assert "13812345678" not in cleaned
    assert "若干" in cleaned


def test_year_masked() -> None:
    """年份+年 → 脱敏（身份/病情时间锚点）。"""
    module = load_signaling_module()
    cleaned, masked = module.sanitize_for_tts("奶奶 2024 年冬天住院")
    assert masked is True
    assert "2024" not in cleaned


# ---------- 保留段：时间/序号不脱敏 ----------


def test_time_preserved() -> None:
    """时间 8 点 / 下午 3 点 → 保留，不属于剂量或身份。"""
    module = load_signaling_module()
    cleaned, masked = module.sanitize_for_tts("明天早上 8 点测血压")
    assert masked is False
    assert "8" in cleaned


def test_order_number_preserved() -> None:
    """序号/计数 → 保留。"""
    module = load_signaling_module()
    cleaned, masked = module.sanitize_for_tts("这是第 3 次提醒你啦")
    assert masked is False
    assert "3" in cleaned


# ---------- 混合场景 ----------


def test_health_and_dose_same_sentence() -> None:
    """同一句话里健康数值保留、剂量脱敏。"""
    module = load_signaling_module()
    cleaned, masked = module.sanitize_for_tts("王奶奶今天血压 178/105，该吃 5mg 降压药啦")
    # 健康数值保留
    assert "178" in cleaned
    assert "105" in cleaned
    # 剂量脱敏
    assert "5mg" not in cleaned
    assert "若干" in cleaned
    assert masked is True


def test_plain_text_unchanged() -> None:
    """纯闲聊文本不变，masked=False。"""
    module = load_signaling_module()
    cleaned, masked = module.sanitize_for_tts("越剧红楼梦很好听")
    assert cleaned == "越剧红楼梦很好听"
    assert masked is False


def test_masked_false_when_no_change() -> None:
    """没有敏感内容时 masked 必须是 False。"""
    module = load_signaling_module()
    cleaned, masked = module.sanitize_for_tts("奶奶早上好，今天天气不错哦")
    assert cleaned == "奶奶早上好，今天天气不错哦"
    assert masked is False
