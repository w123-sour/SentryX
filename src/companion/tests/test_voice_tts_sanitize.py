"""TTS 出网脱敏：数字必须被替换，且不把原文带进可播报文本。"""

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


def test_digits_are_masked_and_flagged() -> None:
    module = load_signaling_module()

    cleaned, masked = module.sanitize_for_tts("苯磺酸氨氯地平片 5mg，血压 178/105")

    assert masked is True
    assert "5" not in cleaned
    assert "178" not in cleaned
    assert "105" not in cleaned
    assert cleaned.count("若干") == 3


def test_plain_text_kept_unchanged() -> None:
    module = load_signaling_module()

    cleaned, masked = module.sanitize_for_tts("奶奶，早上好呀")

    assert cleaned == "奶奶，早上好呀"
    assert masked is False
