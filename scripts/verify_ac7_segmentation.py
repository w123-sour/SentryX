"""AC7 四类断句样例验收：慢说 / 句中停顿 / 否定词 / 数字，各 3 条。

前置：
    docker compose up -d --wait
    uv run --frozen python scripts/voice_signaling_service.py --port 8765 --token dev-token
    SPEECH_INTERNAL_TOKEN=dev-token SPEECH_SIGNALING_URL=ws://127.0.0.1:8765 \
        uv run uvicorn companion.main:app --port 8000

    .\\scripts\\make_ac7_samples.ps1
    uv run --frozen python scripts/verify_ac7_segmentation.py
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx
import websockets
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.contrib.media import MediaPlayer
from websockets.asyncio.client import ClientConnection

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "scripts" / "fixtures" / "ac7_samples.json"
WAV_DIR = ROOT / "scripts" / "fixtures" / "ac7"
OUT_DOC = ROOT / "docs" / "development" / "ac7-segmentation-evidence.md"
RESULTS_JSON = ROOT / "scripts" / "fixtures" / "ac7_results.json"


@dataclass
class Result:
    sample: dict
    partials: list[str]
    finals: list[str]
    error: str = ""

    @property
    def combined(self) -> str:
        return "".join(self.finals) or "".join(self.partials)

    @property
    def passed(self) -> bool:
        if self.error:
            return False
        text = self.combined
        for alternatives in self.sample.get("expect_any", []):
            if not any(token in text for token in alternatives):
                return False
        for token in self.sample.get("forbid_final_exact", []):
            if any(item.strip() == token for item in self.finals):
                return False
        return True


async def wait_ice_complete(pc: RTCPeerConnection, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while pc.iceGatheringState != "complete":
        if asyncio.get_running_loop().time() > deadline:
            return
        await asyncio.sleep(0.05)


async def collect(ws: ClientConnection, timeout: float) -> tuple[list[str], list[str]]:
    partials: list[str] = []
    finals: list[str] = []
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=6.0)
        except TimeoutError:
            if finals:
                break
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        if msg.get("event_type") != "speech.transcript.v1":
            continue
        payload = msg.get("payload") or {}
        text = str(payload.get("text") or "")
        if payload.get("kind") == "partial":
            partials.append(text)
        elif payload.get("kind") == "final":
            finals.append(text)
    return partials, finals


async def run_sample(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    cookie: str,
    base: str,
    origin: str,
    device: str,
    sample: dict,
    timeout: float,
) -> Result:
    wav = WAV_DIR / f"{sample['id']}.wav"
    if not wav.exists():
        return Result(sample=sample, partials=[], finals=[], error=f"缺少 {wav}")
    player = MediaPlayer(str(wav))
    if player.audio is None:
        return Result(sample=sample, partials=[], finals=[], error="无法读取 WAV")

    pc = RTCPeerConnection()
    pc.addTrack(player.audio)
    await pc.setLocalDescription(await pc.createOffer())
    await wait_ice_complete(pc)
    local = pc.localDescription
    if local is None:
        return Result(sample=sample, partials=[], finals=[], error="本地 SDP 为空")

    ws_url = base.replace("http://", "ws://").replace("https://", "wss://")
    ws_url = f"{ws_url}/ws/signaling/{device}"
    try:
        async with websockets.connect(
            ws_url,
            origin=origin,
            additional_headers={"Cookie": f"device_session={cookie}"},
        ) as ws:
            offer = await client.post(
                "/rtc/offer",
                json={"sdp": local.sdp, "type": "offer"},
                headers=auth,
            )
            if offer.status_code != 200:
                return Result(sample=sample, partials=[], finals=[], error=offer.text)
            body = offer.json()["data"]
            session_id = body["session_id"]
            await pc.setRemoteDescription(
                RTCSessionDescription(sdp=str(body["sdp"]), type="answer")
            )
            partials, finals = await collect(ws, timeout)
            await client.delete(f"/rtc/session/{session_id}", headers=auth)
            return Result(sample=sample, partials=partials, finals=finals)
    finally:
        with contextlib.suppress(Exception):
            player.audio.stop()
        await pc.close()


def load_results() -> dict[str, Result]:
    if not RESULTS_JSON.exists():
        return {}
    raw = json.loads(RESULTS_JSON.read_text(encoding="utf-8-sig"))
    return {
        item["sample"]["id"]: Result(
            sample=item["sample"],
            partials=item.get("partials", []),
            finals=item.get("finals", []),
            error=item.get("error", ""),
        )
        for item in raw
    }


def save_results(results: dict[str, Result]) -> None:
    payload = [
        {
            "sample": item.sample,
            "partials": item.partials,
            "finals": item.finals,
            "error": item.error,
        }
        for item in results.values()
    ]
    RESULTS_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def write_doc(results: list[Result], model: str) -> None:
    lines = [
        "# AC7 四类断句样例结论（2026-12-09）",
        "",
        f"- 时间：{datetime.now(UTC).isoformat(timespec='seconds')}",
        f"- 环境：companion 3.12.8 + 自建 8765 + FunASR 2pass（{model}）",
        "- 样例：慢说 / 句中停顿 / 否定词 / 数字，各 3 条；WAV 由本机中文 SAPI 生成，清单见 "
        "`scripts/fixtures/ac7_samples.json`",
        "",
        "| 类别 | 样例 | 文本 | partial | final | 结论 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for item in results:
        sample = item.sample
        state = "PASS" if item.passed else f"FAIL {item.error}".strip()
        lines.append(
            f"| {sample['category']} | {sample['id']} | {sample['text']} | "
            f"{' / '.join(item.partials)} | {' / '.join(item.finals)} | {state} |"
        )

    pauses = [item for item in results if item.sample["category"] == "pause"]
    merged = [item for item in pauses if len(item.finals) <= 1]
    lines += [
        "",
        "## 800 ms 合并阈值结论",
        "",
        f"句中停顿样例共 {len(pauses)} 条，其中 {len(merged)} 条只产生 1 个 final。",
    ]
    for item in pauses:
        lines.append(
            f"- {item.sample['id']}（停顿 {item.sample['pause_ms']} ms）："
            f"{len(item.finals)} 个 final，文本={' / '.join(item.finals) or '无'}"
        )

    lines += [
        "",
        "## 否定词判据",
        "",
        "`neg_01` 必须出现“没”且不得出现 `final=还没`；不得把“还没吃”当成已服药。"
        "本表只证明 ASR 文本，不替代 Care 的拒服判定。",
        "",
        "## 说明",
        "",
        "- 样例音频为本机 SAPI 合成，仅用于断句回归，不入库；"
        "生成脚本 `scripts/make_ac7_samples.ps1`。",
        "- 未做 TTS 播放，未验证 `speech.playback.v1`。",
    ]
    OUT_DOC.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--device", default="pad_demo_01")
    parser.add_argument("--registration", default="reg-pad-01")
    parser.add_argument("--origin", default="http://127.0.0.1:8000")
    parser.add_argument("--timeout", type=float, default=25.0)
    parser.add_argument("--model", default="funasr-runtime-sdk-online-cpu-0.1.13")
    parser.add_argument(
        "--category",
        default="",
        choices=["", "slow", "pause", "negative", "digit"],
        help="只跑某一类，空=全部",
    )
    args = parser.parse_args()

    all_samples = json.loads(MANIFEST.read_text(encoding="utf-8-sig"))["samples"]
    samples = all_samples
    if args.category:
        samples = [item for item in all_samples if item["category"] == args.category]
    results: list[Result] = []
    async with httpx.AsyncClient(base_url=args.base, timeout=30) as client:
        login = await client.post(
            "/api/v1/auth/device",
            json={"device_id": args.device, "registration_token": args.registration},
        )
        if login.status_code != 200:
            print(f"[FAIL] 登录 {login.status_code}: {login.text}")
            return 1
        token = login.json()["data"]["access_token"]
        cookie = client.cookies.get("device_session") or ""
        auth = {"Authorization": f"Bearer {token}"}

        for sample in samples:
            print(f"[RUN ] {sample['category']} / {sample['id']}：{sample['text']}", flush=True)
            result = await run_sample(
                client, auth, cookie, args.base, args.origin, args.device, sample, args.timeout
            )
            results.append(result)
            print(
                f"[{'PASS' if result.passed else 'FAIL'}] {sample['id']} "
                f"partials={result.partials} finals={result.finals} {result.error}",
                flush=True,
            )

    merged = load_results()
    for item in results:
        merged[item.sample["id"]] = item
    save_results(merged)
    ordered = [merged[item["id"]] for item in all_samples if item["id"] in merged]
    write_doc(ordered, args.model)
    failed = [item for item in results if not item.passed]
    print(f"\n本组：{len(results) - len(failed)}/{len(results)} 通过；证据：{OUT_DOC}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
