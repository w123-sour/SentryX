#!/usr/bin/env python
"""U4 声纹链路联调脚本（5A 回灌 + 5B 识人验证共用）。

两段，各自独立判定：

- 阶段一（8766 直连）：同一段 PCM 注册一次、比对一次。
  验证 enroll / voiceprint_ref / 内部 token 这条链路是通的。
  fixed 后端应得到 similarity≈1.0；CAMPPlus 后端对同一段音频也应该接近 1.0。

- 阶段二（8765 全链路，真 WebRTC）：把 wav 当作平板麦克风上行，
  走 8765 → FunASR 出 final → 8765 拿末尾音频窗 PCM 调 8766 → 回 speaker_match。
  这一步吃的是 opus 编解码后的音频，所以：
  * 跑 fixed 后端时**必然 miss**（sha256 派生向量对字节极敏感），属预期，
    脚本判 `EXPECTED-MISS`，不算失败，只证明"链路走到比对"；
  * 换成 CAMPPlus 模型后重跑，才谈得上"能不能认出是谁"（5B）。

用法（先把 dev.ps1 跑起来，8765/8766/FunASR 都在）：

    python scripts/verify_voiceprint_chain.py --wav scripts/fixtures/probe_l3_zh_16k.wav

只看阶段一（不需要 FunASR、不需要 8765）：

    python scripts/verify_voiceprint_chain.py --skip-chain

参数默认从环境变量取，与 dev.ps1 导出的同名变量一致。
音窗与地板阈值默认**从服务端源码读**（`voice_signaling_service.PCM_TAIL_BYTES`、
`voiceprint_service.MIN_SIMILARITY`），服务端改了脚本自动跟上；
`--window-seconds` / `--min-similarity` 只在想复现别的口径时手动覆盖。

数字口径（重要，别混用）：

- **同段录音内部跨窗**（整段 vs 头/尾、头 vs 尾）只能证明模型对同一信道同内容稳定，
  CAMPPlus 上通常是 0.91–0.95，**不能当跨会话识人依据**。
- **真人跨会话**实测：同人 6 s vs 6 s 0.70–0.78；15 s 注册 vs 后半段 0.76–0.78；
  同人 3 s vs 3 s 0.60–0.66；异人 0.53–0.67。
- 所以「3 秒窗 + 0.80 地板」在真人身上必然 miss，是窗长与信道问题，不是链路 bug；
  地板定档要 ≥5 同人 + ≥5 异人样本的分布与误识率，别拿单次分数拍。
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import hashlib
import json
import os
import re
import sys
import wave
from pathlib import Path
from typing import Any

import httpx

_SERVICE_DIR = Path(__file__).resolve().parent


def _detect_window_seconds() -> float:
    """从 8765 源码读取音窗（`PCM_TAIL_BYTES = SAMPLE_RATE * 2 * N`）。

    不在这里另拍一个数：尺子不一致时，脚本会拿旧的窗长去验新行为，看起来像链路坏了。
    读不到就退回 3 秒，至少能让脚本跑起来。
    """
    try:
        text = (_SERVICE_DIR / "voice_signaling_service.py").read_text(encoding="utf-8")
    except OSError:
        return 3.0
    match = re.search(
        r"^PCM_TAIL_BYTES\s*=\s*(?:SAMPLE_RATE|16000)\s*\*\s*2\s*\*\s*(\d+(?:\.\d+)?)",
        text,
        re.MULTILINE,
    )
    return float(match.group(1)) if match else 3.0


def _detect_min_similarity() -> float:
    """从 8766 源码读地板阈值（`MIN_SIMILARITY`），读不到退回 0.80。"""
    try:
        text = (_SERVICE_DIR / "voiceprint_service.py").read_text(encoding="utf-8")
    except OSError:
        return 0.80
    match = re.search(r"^MIN_SIMILARITY\s*=\s*([0-9.]+)", text, re.MULTILINE)
    return float(match.group(1)) if match else 0.80


DEFAULT_WINDOW_SECONDS = _detect_window_seconds()
WINDOW_SECONDS = DEFAULT_WINDOW_SECONDS
PCM_TAIL_BYTES = int(16000 * 2 * WINDOW_SECONDS)
MIN_PCM_BYTES = 48000  # 与 8766 的 MIN_PCM_BYTES 对齐：至少 1.5 秒
MATCH_THRESHOLD = _detect_min_similarity()


def _read_pcm16k(path: Path) -> bytes:
    """读 16k / 16bit / 单声道 wav；格式不对就直说，不偷偷重采样。"""
    with wave.open(str(path), "rb") as fp:
        if fp.getframerate() != 16000 or fp.getsampwidth() != 2 or fp.getnchannels() != 1:
            raise SystemExit(
                f"{path} 不是 16k/16bit/单声道："
                f"{fp.getframerate()}Hz {fp.getsampwidth() * 8}bit {fp.getnchannels()}ch"
            )
        return fp.readframes(fp.getnframes())


def _ref(tag: str) -> str:
    """稳定伪名：同一 tag 每次跑都同一个 ref，方便复跑不残留。"""
    return "vpr_" + hashlib.sha256(f"verify-chain:{tag}".encode()).hexdigest()[:24]


def _cnd(tag: str) -> str:
    return "cnd_" + hashlib.sha256(f"verify-chain-cand:{tag}".encode()).hexdigest()[:24]


def _mask(value: str) -> str:
    return value[:8] + "…" if len(value) > 8 else "…"


class Voiceprint:
    """8766 的最小客户端。"""

    def __init__(self, base_url: str, token: str, timeout: float = 5.0) -> None:
        self._base = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}"}
        self._timeout = timeout

    async def health(self) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(f"{self._base}/health")
            resp.raise_for_status()
            return resp.json()

    async def enroll(self, ref: str, pcm: bytes) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{self._base}/internal/speaker/enroll",
                json={"pcm_b64": base64.b64encode(pcm).decode("ascii"), "voiceprint_ref": ref},
                headers=self._headers,
            )
            resp.raise_for_status()
            return resp.json()

    async def match(self, pcm: bytes, pairs: dict[str, str]) -> dict[str, Any] | None:
        payload = {
            "pcm_b64": base64.b64encode(pcm).decode("ascii"),
            "candidates": [{"token": token, "voiceprint_ref": ref} for token, ref in pairs.items()],
        }
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                f"{self._base}/internal/speaker/match", json=payload, headers=self._headers
            )
            resp.raise_for_status()
            if not resp.content:
                return None
            return resp.json()

    async def delete(self, ref: str) -> None:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            with_resp = await client.delete(
                f"{self._base}/internal/speaker/{ref}", headers=self._headers
            )
            with_resp.raise_for_status()


async def phase_one(vp: Voiceprint, pcm: bytes, ref_self: str) -> dict[str, Any]:
    """同人跨窗 + 链路比对。

    注册用整段（5.5 秒），比对用末尾音频窗 —— 这正是 8765 实际会送去比对的窗口。
    第二个候选是「未注册的诱饵 ref」：8765 要求 len(candidates) > 1 才比对，
    但诱饵在 8766 里没有向量，天然不会被选中，所以能同时满足形状与真实性。
    """
    tail = pcm[-PCM_TAIL_BYTES:]
    head = pcm[:PCM_TAIL_BYTES] if len(pcm) > PCM_TAIL_BYTES else pcm
    await vp.enroll(ref_self, pcm)
    pairs = {_cnd("self"): ref_self, _cnd("decoy"): _ref("decoy")}
    result = await vp.match(tail, pairs)
    cross = await vp.match(head, {_cnd("self"): ref_self})
    return {
        "pairs": pairs,
        "result": result,
        "cross": cross,
        "model_version": (result or {}).get("model_version"),
    }


async def phase_two(
    *,
    ws_url: str,
    ws_token: str,
    device_code: str,
    device_id: str,
    session_id: str,
    wav_path: Path,
    pairs: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    """真 WebRTC 全链路：8765 → FunASR final → 8766 → speaker_match。"""
    import websockets
    from aiortc import RTCPeerConnection, RTCSessionDescription
    from aiortc.contrib.media import MediaPlayer

    frames: list[dict[str, Any]] = []
    texts: list[str] = []
    pc = RTCPeerConnection()
    player = MediaPlayer(str(wav_path), decode=True)
    if player.audio is None:
        raise SystemExit(f"{wav_path} 里没有音频轨")

    headers = {"Authorization": f"Bearer {ws_token}"} if ws_token else {}
    async with websockets.connect(ws_url, additional_headers=headers, max_size=8 << 20) as ws:

        async def pump() -> None:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                kind = msg.get("type")
                frames.append(msg)
                if kind == "call_text" and str(msg.get("kind")) == "asr_final":
                    texts.append(str(msg.get("text") or ""))
                    print(f"  [asr_final] {msg.get('text')!r}")
                elif kind not in {"call_text"}:
                    print(f"  [ws] {kind}")

        pump_task = asyncio.create_task(pump())
        await ws.send(json.dumps({"type": "login", "device_code": device_code}))
        await asyncio.sleep(0.3)
        if not any(m.get("type") == "login_ok" for m in frames):
            pump_task.cancel()
            raise SystemExit(
                "8765 没回 login_ok：检查 --token 与 device_code 是否被 --devices 拒绝"
            )

        await ws.send(
            json.dumps(
                {
                    "type": "candidates",
                    "device_id": device_id,
                    "session_id": session_id,
                    "candidates": [
                        {"token": token, "voiceprint_ref": ref} for token, ref in pairs.items()
                    ],
                }
            )
        )

        pc.addTrack(player.audio)
        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        while pc.iceGatheringState != "complete":
            await asyncio.sleep(0.05)
        local = pc.localDescription
        await ws.send(json.dumps({"type": "offer", "sdp": local.sdp if local else ""}))

        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            if any(m.get("type") == "answer" for m in frames):
                break
            await asyncio.sleep(0.1)
        answer = next((m for m in frames if m.get("type") == "answer"), None)
        if answer is None:
            pump_task.cancel()
            await pc.close()
            raise SystemExit("8765 没回 answer：SDP 协商失败")

        await pc.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type="answer"))
        print("  [rtc] answer 已应用，开始上行音频…")

        # 等 speaker_match（或超时）。音频播完 + 3 秒静默 + ASR 收尾 + 600ms 比对
        matched: dict[str, Any] | None = None
        while asyncio.get_running_loop().time() < deadline:
            matched = next((m for m in frames if m.get("type") == "speaker_match"), None)
            if matched is not None:
                break
            await asyncio.sleep(0.2)

        await ws.send(json.dumps({"type": "hangup"}))
        pump_task.cancel()
        await pc.close()

    return {"matched": matched, "finals": texts, "frames": [m.get("type") for m in frames]}


async def _run(args: argparse.Namespace) -> int:
    wav_path = Path(args.wav)
    if not wav_path.is_file():
        raise SystemExit(f"wav 不存在：{wav_path}")
    pcm = _read_pcm16k(wav_path)
    if len(pcm) < MIN_PCM_BYTES:
        raise SystemExit(f"{wav_path} 太短（{len(pcm)} 字节），至少要 {MIN_PCM_BYTES}")
    print(f"素材：{wav_path.name} {len(pcm)} 字节 ≈ {len(pcm) / 32000:.1f}s")

    vp = Voiceprint(args.vp_url, args.vp_token)
    try:
        await vp.health()
    except Exception as exc:
        print(f"8766 不可达（{args.vp_url}）：{exc}")
        return 2
    # /health 只回 {"status":"ok"}，model_version 从 match/enroll 响应里取（阶段一之后才有）
    print(f"8766 就绪（窗口 {WINDOW_SECONDS:g}s，地板 {MATCH_THRESHOLD:g}）")

    ref_self = _ref("self")
    token_self = _cnd("self")
    ok = True
    try:
        print(f"\n[阶段一] 8766 直连：整段注册（5.5s），末尾 {WINDOW_SECONDS:g} 秒比对")
        one = await phase_one(vp, pcm, ref_self)
        result = one["result"]
        model = str(one["model_version"] or "unknown")
        fixed = model.startswith("fixed")
        print(f"  后端：model_version={model}{'（无模型后端，只能验链路）' if fixed else ''}")
        if result is None:
            print("  结果：null（低于阈值或 ref 未命中）→ FAIL")
            ok = False
        else:
            sim = float(result.get("similarity") or 0.0)
            hit = result.get("candidate_token") == token_self
            verdict = "PASS" if hit and sim >= MATCH_THRESHOLD else "FAIL"
            print(
                f"  结果：token={_mask(str(result.get('candidate_token')))} "
                f"sim={sim:.4f} 命中本人={hit} → {verdict}"
            )
            ok = ok and verdict == "PASS"

        cross = one["cross"]
        if cross is None:
            print("  同人跨窗：null（换窗后没到阈值）→ 模型不稳，识人别信")
        else:
            cross_sim = float(cross.get("similarity") or 0.0)
            verdict_cross = "稳" if cross_sim >= MATCH_THRESHOLD else "偏低（同段跨窗只证一致性）"
            print(
                f"  同人跨窗（注册尾 {WINDOW_SECONDS:g} 秒、比对头 {WINDOW_SECONDS:g} 秒）："
                f"sim={cross_sim:.4f} → {verdict_cross}"
            )

        if args.skip_chain:
            print("\n[阶段二] 已按 --skip-chain 跳过")
            return 0 if ok else 1

        print("\n[阶段二] 8765 全链路：真 WebRTC 上行 → ASR final → 比对 → speaker_match")
        pairs = one["pairs"]
        chain = await phase_two(
            ws_url=args.ws_url,
            ws_token=args.ws_token,
            device_code=args.device_code,
            device_id=args.device_id,
            session_id=args.session_id,
            wav_path=wav_path,
            pairs=pairs,
            timeout=args.timeout,
        )
        print(f"  收到帧：{chain['frames']}")
        if not chain["finals"]:
            print(
                "  没有任何 asr_final：FunASR 没出结果（或 8765 没连上 FunASR）→ 无法比对，BLOCKED"
            )
            return 3
        matched = chain["matched"]
        if matched is None:
            if fixed:
                print(
                    "  无 speaker_match：fixed 后端对 opus 化音频必然 miss，属预期"
                    " → EXPECTED-MISS（链路已走到比对，换 CAMPPlus 才能识人）"
                )
                return 0 if ok else 1
            print(
                "  无 speaker_match：CAMPPlus 没到阈值，或 8765 没带 --voiceprint-token → FAIL\n"
                f"  实际分数看 8766 日志的 `score=` 行（低于 {MATCH_THRESHOLD:g} 时 8766 回 null，"
                "8765 就不发帧）"
            )
            return 1
        sim = float(matched.get("similarity") or 0.0)
        hit = matched.get("candidate_token") == pairs[_cnd("self")]
        insisted = "PASS" if hit and sim >= MATCH_THRESHOLD else "FAIL"
        print(
            f"  speaker_match：sim={sim:.4f} 命中本人={hit} "
            f"model={matched.get('model_version')} → {insisted}"
        )
        return 0 if (ok and insisted == "PASS") else 1
    finally:
        with contextlib.suppress(Exception):
            await vp.delete(ref_self)


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="U4 声纹链路联调（8766 直连 + 8765 全链路）")
    parser.add_argument(
        "--wav",
        default=str(root / "scripts" / "fixtures" / "probe_l3_zh_16k.wav"),
        help="16k/16bit/单声道 wav",
    )
    parser.add_argument(
        "--vp-url", default=os.getenv("VOICEPRINT_BASE_URL", "http://127.0.0.1:8766")
    )
    parser.add_argument("--vp-token", default=os.getenv("VOICEPRINT_INTERNAL_TOKEN", ""))
    parser.add_argument("--ws-url", default="ws://127.0.0.1:8765")
    parser.add_argument("--ws-token", default=os.getenv("SIGNALING_TOKEN", "dev-token"))
    parser.add_argument("--device-code", default="pad_demo_02")
    parser.add_argument("--device-id", default="pad_demo_02")
    parser.add_argument("--session-id", default="verify-chain-session")
    parser.add_argument("--timeout", type=float, default=40.0)
    parser.add_argument(
        "--window-seconds",
        type=float,
        default=DEFAULT_WINDOW_SECONDS,
        help="取音窗秒数，默认读 8765 源码的 PCM_TAIL_BYTES",
    )
    parser.add_argument(
        "--min-similarity",
        type=float,
        default=None,
        help="判定地板，默认读 8766 源码的 MIN_SIMILARITY",
    )
    parser.add_argument("--skip-chain", action="store_true", help="只跑阶段一，不连 8765")
    args = parser.parse_args(argv)

    global PCM_TAIL_BYTES, WINDOW_SECONDS, MATCH_THRESHOLD
    WINDOW_SECONDS = args.window_seconds
    PCM_TAIL_BYTES = int(16000 * 2 * args.window_seconds)
    if args.min_similarity is not None:
        MATCH_THRESHOLD = args.min_similarity

    if not args.vp_token:
        print("缺 --vp-token（或 VOICEPRINT_INTERNAL_TOKEN）：8766 会回 401/503")
        return 2
    return asyncio.run(_run(args))


if __name__ == "__main__":
    sys.exit(main())
