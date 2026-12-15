"""演示话术 TTS 预生成：按 8765 缓存键落 deploy/tts_cache（gitignore 不入库）。

缓存键 = sha256(f"{voice}:{sanitized_text}") —— 与 voice_signaling_service.py
运行时 _tts_clip 完全一致：先过 sanitize_for_tts 脱敏，再算键，再合成。

固定 UX 话术内置；认领句按长者名补；动态句（药名/时间）用 --text 追加。
演示前跑一遍，固定句首包可降到毫秒级（未预生成动态句走实时合成，方差大）。

用法：
    uv run --frozen --extra tts python scripts/pregen_tts.py
    uv run --frozen --extra tts python scripts/pregen_tts.py 王奶奶 李爷爷
    uv run --frozen --extra tts python scripts/pregen_tts.py --text 该吃5mg降压药啦
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import pathlib
import re

VOICE = "zh-CN-XiaoxiaoNeural"
ROOT = pathlib.Path(__file__).resolve().parent.parent
CACHE = ROOT / "deploy" / "tts_cache"
TTS_MAX_CHARS = 300  # 与 voice_signaling_service.py 默认值对齐


# ---------- TTS 出网脱敏（复制自 scripts/voice_signaling_service.py §TTS 脱敏） ----------
# 三层：保护健康数值 → 脱敏剂量/手机号/年份 → 保留其他
_PROTECT_MARKER = "\x00PROTECT\x00"
_DOSE_UNITS = r"(?:mg|g|ml|mcg|μg|微克|毫克|克|毫升|粒|片|袋|勺|滴)"
_CN_DIGIT_CHARS = "零一二两三四五六七八九十百千万亿半"
_DIGIT_DOSE = re.compile(rf"\d+(?:\.\d+)?\s*{_DOSE_UNITS}")
_CN_DOSE = re.compile(rf"[{_CN_DIGIT_CHARS}]{{1,4}}\s*{_DOSE_UNITS}")
_PHONE = re.compile(r"\d{11}")
_YEAR = re.compile(r"(?:19|20)\d{2}\s*年")
_SANITIZERS = [_DIGIT_DOSE, _CN_DOSE, _PHONE, _YEAR]


def _protect_health(text: str) -> str:
    """给健康指标+数字段加保护标记，避免健康数值被误脱敏。"""

    def _wrap(match: re.Match) -> str:
        return f"{_PROTECT_MARKER}{match.group()}{_PROTECT_MARKER}"

    kw = r"(?:血压|体温|温度|血糖|心率|脉搏|血氧|胆固醇|甘油三酯|身高|体重)"
    return re.compile(kw + r"[\d./℃°c\s]{0,10}").sub(_wrap, text)


def _strip_markers(text: str) -> str:
    return text.replace(_PROTECT_MARKER, "")


def _split_protected(text: str) -> list[tuple[bool, str]]:
    """按保护标记切分，返回 [(is_protected, segment), ...]。"""
    parts: list[tuple[bool, str]] = []
    current_is_protected = False
    buf: list[str] = []
    i = 0
    while i < len(text):
        if text[i:].startswith(_PROTECT_MARKER):
            if buf:
                parts.append((current_is_protected, "".join(buf)))
                buf.clear()
            i += len(_PROTECT_MARKER)
            current_is_protected = not current_is_protected
        else:
            buf.append(text[i])
            i += 1
    if buf:
        parts.append((current_is_protected, "".join(buf)))
    return parts


def sanitize_for_tts(text: str) -> tuple[str, bool]:
    """TTS 出网前选择性脱敏，返回（可播报文本, 是否发生脱敏）。

    与 voice_signaling_service.py 同名函数逐字节一致，确保预生成和运行时
    的缓存键、合成音频完全对齐。
    """
    protected = _protect_health(text)
    parts = _split_protected(protected)
    result_parts: list[str] = []
    changed = False
    for is_protected, segment in parts:
        if is_protected:
            result_parts.append(_strip_markers(segment))
        else:
            sanitized = segment
            for regex in _SANITIZERS:
                sanitized, count = regex.subn("若干", sanitized)
                if count > 0:
                    changed = True
            result_parts.append(sanitized)
    return "".join(result_parts), changed


FIXED = [
    "到吃药时间啦，接一下好吗？",
    "想跟您聊聊今天的身体情况，方便吗？",
    "好的，我已经告诉工作人员，请他们来帮您。您先坐下歇会儿，别着急。",
    "已经记下啦。",
    "这条提醒已经记录过了，不用重复确认～",
    "我还不确定您是哪位、或提醒详情还没接通，先按屏幕上的按钮或告诉护工，认出您之后才能帮您记录用药哦。",
    "吃没吃呀？照实告诉我就行：「吃了」「还没吃」或「不想吃」，我按您说的记。",
    "我在呢，您再说一遍好吗？",
    "语音暂时不可用，请看屏幕上的文字。",
    "哎，我来啦～",
    "我在一句一句听，稍等一下哈",
    "想再确认一下您的意思",
    # Day09 演示台词扩库：规则层固定回复（教学夹具口径，与 rules.py/tools.py 逐字一致；
    # 已对齐 #157 片库：京剧·武生亮相/昆曲·水袖/老电影·竖屏胶片风格，越剧等诚实澄清）
    "社区天气：今天晴，气温 18 到 24 度，适合在院子里走走。",
    "您想听什么剧种，或者想看什么电影？现在有京剧、昆曲和老电影。",
    "好的，为您播放京剧·武生亮相。",
    "好的，为您播放昆曲·水袖。",
    "好的，为您播放老电影·竖屏胶片风格。",
    "现在没有越剧的节目，咱们有京剧、昆曲和老电影，您想听哪一个？",
    "现在没有黄梅戏的节目，咱们有京剧、昆曲和老电影，您想听哪一个？",
    "现在没有评剧的节目，咱们有京剧、昆曲和老电影，您想听哪一个？",
    "现在没有豫剧的节目，咱们有京剧、昆曲和老电影，您想听哪一个？",
    "现在没有川剧的节目，咱们有京剧、昆曲和老电影，您想听哪一个？",
    "现在没有粤剧的节目，咱们有京剧、昆曲和老电影，您想听哪一个？",
    "好的，先暂停～",
    "好的，继续播放～",
    "好的，换一个～",
    "好的，声音大一点。",
    "好的，声音小一点。",
    "得先确认一下您是哪位，我才能记住或说起您的事。",
    "您想让我记住什么？",
    "好的，我记住了。",
    "药量我记不住，您还是问护士更稳妥。",
    "我一时想不起来了，您再跟我说一遍吧。",
    "我这会儿想不起来了，您稍后再问我吧。",
    "您还没告诉过我您的喜好，现在跟我说也来得及。",
    "您需要服用：降压药 1 片，早饭后服用。",
    "目前没有需要服用的药。",
    "我现在暂时答不上来，您可以稍后重试或先使用文字。",
    "暂时没能提交，请使用社区呼叫渠道。",
    "已帮您呼叫工作人员，请稍等。",
    "好的，我先休息啦～说一声小伴小伴我就回来。",
]


async def main() -> None:
    # 惰性导入 edge_tts：CI 只装 dev extra（无 tts extra），句库/脱敏/缓存键
    # 的加载与单测不依赖合成能力；仅运行本脚本真正合成时才需要 tts extra。
    import edge_tts

    parser = argparse.ArgumentParser(description="预生成演示话术 TTS 缓存")
    parser.add_argument("names", nargs="*", help="长者名（补认领句）")
    parser.add_argument("--text", action="append", default=[], help="追加动态句（可多次）")
    parser.add_argument("--voice", default=VOICE, help="音色（须与 8765 配置一致）")
    args = parser.parse_args()

    texts = list(FIXED) + [f"好嘞，记住您是{n}啦。" for n in args.names] + list(args.text)
    CACHE.mkdir(parents=True, exist_ok=True)
    new = hit = masked_count = 0
    for text in texts:
        # 与运行时 _synthesize 完全对齐：先截断 → 再脱敏
        truncated = text[:TTS_MAX_CHARS]
        clean, was_masked = sanitize_for_tts(truncated)
        if was_masked:
            masked_count += 1
            print(f"  [masked] {text[:40]}... → {clean[:40]}...")
        # 用脱敏后的文本计算缓存键 + 合成音频，确保与运行时 _tts_clip 命中同键
        key = hashlib.sha256(f"{args.voice}:{clean}".encode()).hexdigest()
        clip = CACHE / f"{key}.mp3"
        if clip.exists():
            hit += 1
            continue
        part = clip.with_suffix(".part")
        await edge_tts.Communicate(clean, args.voice).save(str(part))
        part.replace(clip)
        new += 1
    extra = f" masked={masked_count}" if masked_count else ""
    print(f"pregen done: new={new} cached={hit} total={len(texts)}{extra} dir={CACHE}")


if __name__ == "__main__":
    asyncio.run(main())
