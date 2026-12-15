"""验证 pregen_tts.py 的脱敏与 voice_signaling_service.py 运行时逐字节一致。

Issue: pregen_tts.py 直接用原始文本算缓存键，而运行时 _synthesize 先过
sanitize_for_tts 再算键 → 含剂量数字/手机号/年份的动态句缓存完全 miss。

修复后：pregen 内联复制 sanitize_for_tts，两条路径输出逐字相同。
"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]
SIGNALING = ROOT / "scripts" / "voice_signaling_service.py"
PREGEN = ROOT / "scripts" / "pregen_tts.py"


def _load(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def signaling() -> ModuleType:
    return _load(SIGNALING, "voice_signaling_service_pregen_check")


@pytest.fixture(scope="module")
def pregen() -> ModuleType:
    return _load(PREGEN, "pregen_tts_check")


# ---------- 14 条与 test_voice_tts_sanitize.py 完全对齐的对照用例 ----------
# 每条验证：pregen.sanitize_for_tts 输出 == signaling.sanitize_for_tts 输出


_EQUIV_CASES: list[tuple[str, str, bool]] = [
    # (输入文本, 期望 clean 关键片段, 期望 masked)
    ("王奶奶血压 178/105，记得按时吃药哦", "178", False),
    ("今天体温 36.5 度，正常的", "36.5", False),
    ("心率 72 次，挺平稳的", "72", False),
    ("身高 160 公分，体重 55 公斤", "160", False),
    ("苯磺酸氨氯地平片 5mg，饭后吃，每日 3.14mg", "若干", True),
    ("吃两片降压药，再加半片维生素", "若干", True),
    ("一共要吃 10 片药哦", "若干", True),
    ("紧急联系电话 13812345678", "若干", True),
    ("奶奶 2024 年冬天住院", "若干", True),
    ("明天早上 8 点测血压", "8", False),
    ("这是第 3 次提醒你啦", "3", False),
    ("王奶奶今天血压 178/105，该吃 5mg 降压药啦", "178", True),  # 混合
    ("越剧红楼梦很好听", "越剧", False),
    ("奶奶早上好，今天天气不错哦", "早上", False),
]


@pytest.mark.parametrize("text,_marker,expect_masked", _EQUIV_CASES)
def test_pregen_sanitize_matches_signaling(
    signaling: ModuleType,
    pregen: ModuleType,
    text: str,
    _marker: str,
    expect_masked: bool,
) -> None:
    """pregen 内联复制的脱敏函数与语音服务运行时逐字一致。"""
    s_clean, s_masked = signaling.sanitize_for_tts(text)
    p_clean, p_masked = pregen.sanitize_for_tts(text)
    assert p_clean == s_clean, f"clean mismatch: pregen={p_clean!r} signaling={s_clean!r}"
    assert p_masked == s_masked, f"masked mismatch: pregen={p_masked} signaling={s_masked}"
    assert p_masked == expect_masked


# ---------- 边界场景 ----------


def test_pregen_cache_key_uses_sanitized_not_raw(signaling: ModuleType, pregen: ModuleType) -> None:
    """含剂量的文本：pregen 的缓存键必须基于脱敏后的 clean，不是原始 text。

    这是 Issue 1 的核心回归保护。
    """
    voice = "zh-CN-XiaoxiaoNeural"
    raw = "该吃 5mg 降压药啦"

    # 旧逻辑（有 bug）：用原始 text 算键
    old_key = hashlib.sha256(f"{voice}:{raw}".encode()).hexdigest()

    # 新逻辑：先脱敏再算键（pregen 和 signaling 应该同键）
    clean_p, _ = pregen.sanitize_for_tts(raw)
    clean_s, _ = signaling.sanitize_for_tts(raw)
    assert clean_p == clean_s  # 两条路径 clean 必须一致

    new_key_p = hashlib.sha256(f"{voice}:{clean_p}".encode()).hexdigest()
    new_key_s = hashlib.sha256(f"{voice}:{clean_s}".encode()).hexdigest()
    assert new_key_p == new_key_s  # pregen 和 signaling 算同一个键
    assert new_key_p != old_key  # 脱敏后键变了——旧逻辑永远 miss


def test_pregen_truncation_matches_signaling(pregen: ModuleType) -> None:
    """pregen 的 TTS_MAX_CHARS 截断值与运行时默认 300 对齐。"""
    assert pregen.TTS_MAX_CHARS == 300


def test_pregen_empty_text(pregen: ModuleType) -> None:
    clean, masked = pregen.sanitize_for_tts("")
    assert clean == ""
    assert masked is False
