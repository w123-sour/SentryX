"""演示话术 TTS 预生成：按 8765 缓存键落 deploy/tts_cache（gitignore 不入库）。

缓存键 = sha256(f"{voice}:{text}")。
固定 UX 话术内置；认领句按长者名补；动态句（药名/时间）用 --text 追加。
演示前跑一遍，固定句首包可降到毫秒级（未预生成动态句走实时合成，方差大）。

用法：
    uv run --frozen --extra tts python scripts/pregen_tts.py
    uv run --frozen --extra tts python scripts/pregen_tts.py 王奶奶 李爷爷
    uv run --frozen --extra tts python scripts/pregen_tts.py --text 动态句
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import pathlib

import edge_tts

VOICE = "zh-CN-XiaoxiaoNeural"
ROOT = pathlib.Path(__file__).resolve().parent.parent
CACHE = ROOT / "deploy" / "tts_cache"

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
]


async def main() -> None:
    parser = argparse.ArgumentParser(description="预生成演示话术 TTS 缓存")
    parser.add_argument("names", nargs="*", help="长者名（补认领句）")
    parser.add_argument("--text", action="append", default=[], help="追加动态句（可多次）")
    parser.add_argument("--voice", default=VOICE, help="音色（须与 8765 配置一致）")
    args = parser.parse_args()

    texts = list(FIXED) + [f"好嘞，记住您是{n}啦。" for n in args.names] + list(args.text)
    CACHE.mkdir(parents=True, exist_ok=True)
    new = hit = 0
    for text in texts:
        key = hashlib.sha256(f"{args.voice}:{text}".encode()).hexdigest()
        clip = CACHE / f"{key}.mp3"
        if clip.exists():
            hit += 1
            continue
        part = clip.with_suffix(".part")
        await edge_tts.Communicate(text, args.voice).save(str(part))
        part.replace(clip)
        new += 1
    print(f"pregen done: new={new} cached={hit} total={len(texts)} dir={CACHE}")


if __name__ == "__main__":
    asyncio.run(main())
