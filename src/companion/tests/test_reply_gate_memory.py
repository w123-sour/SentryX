"""半双工裁决回归（2026-12-15）：被打断回复的未播部分不入会话记忆。

播放回执 completed=True 保留全文；False 按已播时长估算已听字数、按句截断；
仅末轮仍是该 turn 时改写，避免误伤后续新轮。
"""

from __future__ import annotations

from companion.contracts.ports import AuthContext
from companion.dialogue.api import DialogueIn
from companion.dialogue.defaults import build_dialogue_port
from companion.dialogue.port import _heard_prefix

VERIFIED = AuthContext(
    actor_id="pad_demo_01",
    role="device",
    device_id="pad_demo_01",
    room_id="room_a",
    elder_id="elder_demo_a",
    binding_version=1,
    identity_mode="verified",
)


async def _say(port: object, text: str, turn_id: str, request_id: str) -> object:
    body = DialogueIn(request_id=request_id, thread_id="th_gate", turn_id=turn_id, text=text)
    return await port.execute("create_dialogue", VERIFIED, {"body": body})  # type: ignore[attr-defined]


async def test_completed_receipt_keeps_full_reply() -> None:
    port = build_dialogue_port()
    outcome = await _say(port, "今天天气怎么样", "turn_g1", "req_g1")
    reply = outcome.reply_text  # type: ignore[attr-defined]
    assert port.apply_playback_receipt("turn_g1", 50, True) is True
    assert port._threads.history("th_gate")[-1].assistant == reply.strip()[:300]


async def test_interrupted_before_any_play_stores_no_assistant_text() -> None:
    port = build_dialogue_port()
    await _say(port, "今天天气怎么样", "turn_g2", "req_g2")
    assert port.apply_playback_receipt("turn_g2", 0, False) is True
    last = port._threads.history("th_gate")[-1]
    assert last.assistant == ""
    assert last.user == "今天天气怎么样"  # 用户原话保留


async def test_partial_play_keeps_only_heard_sentences() -> None:
    port = build_dialogue_port()
    # 构造长回复：直接登记 pending 模拟 S2 长文本轮次
    port._threads.remember("th_long", "给我讲个故事", "第一句。第二句。第三句。", turn_id="turn_g3")
    port._pending_playback["turn_g3"] = ("th_long", "第一句。第二句。第三句。")
    # 4.5 字/秒 × 2s = 9 字 → 保留前两句（8 字），第三句未播不入记忆
    assert port.apply_playback_receipt("turn_g3", 2000, False) is True
    assert port._threads.history("th_long")[-1].assistant == "第一句。第二句。"


async def test_receipt_does_not_amend_newer_turn() -> None:
    port = build_dialogue_port()
    port._threads.remember("th_old", "旧问", "旧答。", turn_id="turn_old")
    port._pending_playback["turn_old"] = ("th_old", "旧答。")
    port._threads.remember("th_old", "新问", "新答。", turn_id="turn_new")
    assert port.apply_playback_receipt("turn_old", 0, False) is True
    assert port._threads.history("th_old")[-1].assistant == "新答。"


async def test_unknown_turn_receipt_is_noop() -> None:
    port = build_dialogue_port()
    assert port.apply_playback_receipt("turn_missing", 100, False) is False


def test_heard_prefix_sentence_granularity() -> None:
    assert _heard_prefix("第一句。第二句。第三句。", 8) == "第一句。第二句。"
    assert _heard_prefix("第一句。第二句。", 3) == ""
    assert _heard_prefix("没有句号的长回复", 100) == ""
    assert _heard_prefix("一句。", 4) == "一句。"
