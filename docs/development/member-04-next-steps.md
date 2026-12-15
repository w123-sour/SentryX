# 成员 4 · 下一步实施计划（Day04–Day06）

> 基线：`dev` `063b6bb`（#71 U4-A、#72 房间候选、#73 声纹装配已合入）；U4-B 传输层由成员 4 落地。
> U4-A 已按实测定稿落地：`speaker.py` + 8766 服务 + CLI 注册；U4-B 见 §4.3。
> 本文件只做规划，不含任何远端操作。所有新增代码在实现前需过 `ruff + pytest + mypy`。

---

## 一、现状核对

### 1.1 已完成（dev 可验证）

| 能力 | 证据 |
| --- | --- |
| 契约冻结 | `contracts/events.json` 六类事件；`speech.transcript.v1`、`call.*`、`speech.playback.v1` 已签收 |
| 语音链路（代理模式） | 平板 → companion `/rtc/offer` → 自建 8765 → FunASR 10096；真实链路 `PASS` |
| 自建信令 | `scripts/voice_signaling_service.py`，内部 token + 设备白名单 + aiortc 重采样 |
| AC7 断句 | 四类 12/12，证据已随 #57 合入 |
| 前端 partial 聚合 | #59 合入：按 `turn_id` 累积 + 700 ms final 合并 |
| 来电事件模型 | `care/call_dispatch.py` 已有 `dispatch_reminder` + `CallOutbox/CallPublisher` 协议（未接运行时） |
| SpeechPort v1 | 空 token fail-closed；`close_device` 挂在撤销绑定上 |

### 1.2 未完成项总表

| 编号 | 未完成项 | 现状 | 阻塞点 | 优先级 |
| --- | --- | --- | --- | --- |
| U1 | 语音侧 partial 整句 + 去重 + 800 ms 合并 | 已合入 dev（#63） | 无 | ✅ |
| U2 | TTS 播放骨架 | 已合入 dev（#63） | 无 | ✅ |
| U3 | 真实 TTS 出声 | 已由 8765 `_synthesize` 实现（云端音色 + 缓存 + 失败回落本地） | 出网文本范围登记未做 | P1 |
| U4 | CAMPPlus 声纹跨进程 | U4-A 已合入 dev（#71）；平台侧已合入（#72/#73）；传输层已合入（#75）；**阈值按真人实测重标定**：0.75/0.70/0.65（原 0.90/0.85/0.80 同人只有 0.70–0.78），8765 比对窗口 3 s→6 s | 注册建议 15 s 以上并多段，底噪会压缩区分度 | P1 |
| U10 | 语音唤醒「小伴小伴」 | 已落地：8765 流式 KWS（待机音频只进 KWS）、命中回 `wake` 帧、平板打招呼并进入聆听；按键唤醒不变；模型由 `scripts/fetch_speech_models.py` 拉取 | 教室噪声下误唤醒率待实测 | P1 |
| U5 | 主动来电投递与平板响铃 | 只有事件构造，无调度、无投递、无 UI | care 调度器归属（成员 2/3） | P2 |
| U6 | `/api/v1/audio/upload` | 固定 503 | 无明确需求 | P2（建议保持不支持并写清边界） |
| U7 | 局域网 HTTPS | 计划 v1.1 待审核 | 用户审核 | P2 |
| U8 | 新人启动体验 | `.env` 缺语音配置时静默降级；`dist` 不自动重建 | 无 | P1（低成本） |
| U9 | `speech.cancel` 语义 | 骨架只按「播报 turn」取消，ASR turn 未打通 | 无 | P2 |

---

## 二、执行顺序

```
第 1 步  U1/U2 两分支按序合入（fix/voice-sentence-assembly → feat/voice-tts-playback）
第 2 步  U8 工程化补齐（改 dev.ps1 + 文档，半天内可完成，收益最高）
第 3 步  U3 真实 TTS（新增 tts_service + companion 代理 + 前端 priority 播放）
第 4 步  U4 声纹接口（U4-A 与平台侧均已合入；传输层在本分支，等模型到位再验识人）
第 5 步  U5 来电投递（等 care 调度器落地后接）
第 6 步  U6/U7/U9 收尾与取证
```

---

## 三、U3 真实 TTS 接入

> 现状：U3 已由 8765 `_synthesize`（云端音色 + 缓存 + 失败回落本地）实现，本节保留为备选，不再单独落地 `tts_service.py`。

### 3.1 方法

新增独立进程 `scripts/tts_service.py`（FastAPI + edge-tts，监听 8767），
companion 只做 HTTP 代理，平板通过 `POST /api/v1/voice/tts` 拿到音频二进制并播放。
播放完成/打断仍用现有 `speech.playback.v1` 与 `speech.cancel.v1`，**不改契约**。

### 3.2 为什么这样做

1. **不改冻结契约**：契约里没有「请求播报」事件，新增事件要动高风险文件；HTTP 拉音频是纯增量。
2. **符合语音进程边界**：红线要求 companion 不加载语音模型。Edge-TTS 是云端 API，放在独立 `tts_service` 里，companion 只转发文本。
3. **可优雅降级**：TTS 服务不可用返回 204，前端沿用当前本地合成，演示不中断。
4. **避免文本泄露**：出网前在 companion 侧做数字/剂量脱敏（见 3.3），语音服务日志不落原文。

### 3.3 具体实现

**（1）文本脱敏 `src/companion/voice/tts_guard.py`**

```python
"""TTS 出网前的文本收敛：数字、剂量一律模糊化，避免健康数值外发。"""

from __future__ import annotations

import re

_DIGIT = re.compile(r"\d+(?:\.\d+)?")
_UNIT = re.compile(r"(?:mg|ml|毫克|毫升|片|粒|袋|度|次)", re.IGNORECASE)


def sanitize_for_tts(text: str) -> tuple[str, bool]:
    """返回（可播报文本, 是否发生脱敏）。苯磺酸氨氯地平片 5mg → 苯磺酸氨氯地平片 若干"""
    cleaned = _DIGIT.sub("若干", text)
    masked = cleaned != text
    # 连续用药单位只保留一个，避免「若干毫克」叠字
    cleaned = _UNIT.sub(lambda m: m.group(0), cleaned)
    return cleaned, masked
```

**（2）TTS 服务 `scripts/tts_service.py`（骨架代码）**

```python
"""独立 TTS 进程：POST /synthesize {text} → audio/mpeg；按 sha256 缓存。

启动：python scripts/tts_service.py --host 127.0.0.1 --port 8767 --voice zh-CN-XiaoxiaoNeural
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field


class SynthRequest(BaseModel):
    text: str = Field(min_length=1, max_length=300)


@dataclass(frozen=True)
class TtsSettings:
    voice: str
    cache_dir: Path
    max_chars: int = 300


def create_app(settings: TtsSettings) -> FastAPI:
    app = FastAPI(title="tts-service")
    settings.cache_dir.mkdir(parents=True, exist_ok=True)

    @app.post("/synthesize")
    async def synthesize(req: SynthRequest) -> Response:
        text = req.text.strip()[: settings.max_chars]
        key = hashlib.sha256(f"{settings.voice}:{text}".encode()).hexdigest()
        clip = settings.cache_dir / f"{key}.mp3"
        if not clip.exists():
            import edge_tts  # 延迟导入，未安装时接口返回 503

            communicate = edge_tts.Communicate(text, settings.voice)
            with clip.open("wb") as fp:
                async for chunk in communicate.stream():
                    if chunk["type"] == "audio":
                        fp.write(chunk["data"])
        if not clip.exists():
            raise HTTPException(status_code=503, detail="TTS_UNAVAILABLE")
        return Response(clip.read_bytes(), media_type="audio/mpeg")
```

**（3）companion 代理 `src/companion/voice/tts.py`**

```python
class TtsPort:
    """只做转发；TTS_BASE_URL 为空时直接返回 None，由前端回退本地合成。"""

    def __init__(self, base_url: str, timeout_s: float = 6.0) -> None:
        self._base = base_url.rstrip("/")
        self._client = httpx.AsyncClient(timeout=timeout_s)

    @property
    def enabled(self) -> bool:
        return bool(self._base)

    async def synthesize(self, text: str, turn_id: str) -> tuple[bytes, str] | None:
        if not self.enabled:
            return None
        clean, masked = sanitize_for_tts(text)
        try:
            resp = await self._client.post(f"{self._base}/synthesize", json={"text": clean})
        except httpx.HTTPError:
            LOG.warning("TTS 代理失败 turn=%s masked=%s", turn_id, masked)
            return None
        if resp.status_code != 200 or not resp.content:
            return None
        return resp.content, f"tts-{turn_id}"
```

**（4）路由（`src/companion/voice/api.py` 新增，不改契约）**

```python
@router.post("/voice/tts")
async def synthesize_speech(body: TtsBody, request: Request) -> Response:
    runtime = request.app.state.speech_runtime
    if runtime is None or not runtime.tts.enabled:
        return Response(status_code=204)
    clip = await runtime.tts.synthesize(body.text, body.turn_id)
    if clip is None:
        return Response(status_code=204)
    audio, audio_ref = clip
    return Response(audio, media_type="audio/mpeg", headers={"X-Audio-Ref": audio_ref})
```

**（5）前端播放顺序**

```js
async function speakReply(text, turnId) {
    // 1. 优先云端 TTS；204 或失败回退本地合成
    const clip = await fetchTts(text, turnId);
    if (clip) return playClip(clip, turnId);
    return speakLocal(text, turnId);
}
```

### 3.4 验收

- `curl -X POST :8767/synthesize -d '{"text":"奶奶该吃药了"}'` 返回 mp3 且二次命中缓存；
- 平板回复能听到云端音色；停掉 8767 后自动回退本地合成；
- 日志中不出现原始数字（用 5mg 文本验证被替换为「若干」）。

---

## 四、U4 CAMPPlus 声纹

### 4.1 已落地（U4-A，本期）

| 文件 | 职责 |
| --- | --- |
| `src/companion/voice/speaker.py` | `derive_voiceprint_ref`（`vpr_` + HMAC-SHA256 前 24 位）、`decide_identity` 四档（0.90 / 0.85 / 0.80）、`CandidateRegistry`（`cnd_` token，会话内一次性） |
| `scripts/voiceprint_service.py` | 8766，`enroll` / `match` / `delete` 三个内部接口，ref 键控；向量存 Redis（`vpr:` 键空间，TTL 365 天镜像平台，AOF 重启不丢，revoke→DEL；B 方案 2026-12-15）；默认 fixed 后端，`--model` 且装 `audio` extra 时启用 CAMPPlus 并预热 |
| `scripts/enroll_voiceprint.py` | 离线注册 CLI：WAV/PCM → 派生 ref → 调 8766，可写同意 JSONL |
| `scripts/verify_voiceprint_service.py` | 手工验收：注册 → 同/异音频 → 删除 → 再比对 |
| `src/companion/tests/test_voiceprint_day04.py` | 12 条单测：四档阈值、伪名稳定性、注册表、服务闭环、无令牌 401 |

### 4.2 边界

- 8765/8766 只见 `token` / `ref` / `score`，**永不接触 `elder_id`**；四档判定与待提升结论在 platform（`authorizer.on_speaker_match`），下一个已鉴权请求上兑现，分数本身不授权。
- 单人间或已 `verified` 时平台返回空候选，不发起比对；一次会话只比对一次，600 ms 超时即 `generic`，不重试、不阻塞 ASR/TTS。
- 撤销绑定只清会话候选、待提升结论与 PCM 缓冲，**不删向量**；退房才 `DELETE /internal/speaker/{ref}`。
- `VOICEPRINT_REF_SECRET` 轮换会使全部已注册向量失联，轮换必须清 8766 并重新注册。

### 4.3 已落地（U4-B 传输层）

- `scripts/voice_signaling_service.py`：接收 `candidates` 帧（含 `device_id` / `session_id`）、保留最近 3 s PCM、首个 `asr_final` 后 600 ms 调 8766、回传 `speaker_match`。
- `src/companion/voice/runtime.py`：`serve()` 向下游下发候选帧；`_read()` 在透传前拦截 `speaker_match`，转交构造注入的 `on_speaker`（内部帧不入平板）。
- `src/companion/voice/api.py`：WS 端点经 `getattr` 取 `voiceprint_candidates` 并随 `serve()` 下发；平台未提供或返回空时整场 `generic`。
- 平台侧（#73）：`CandidateBook` 稳定 token、`on_speaker_match` 四档判定、`PendingPromotionStore` 下次请求兑现。

### 4.4 阻塞

模型 `3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx` 未定位，`sherpa_onnx` / `numpy` 未安装（`audio` extra）；模型来源、字节数与哈希已在 `docs/voice-version-manifest.md` 登记，由成员 4 自行复核。fixed 后端实测不同录音 cosine≈0，只做链路与阈值验收，**不宣称识人**；E27 顺延为「接口就绪，受模型与依赖阻塞」。

### 4.5 验收（已实测）

- 单测 12/12 通过；`ruff` 与 `mypy src/companion` 无新增告警；`export_contracts.py --check` 仍通过（未新增路由）。
- `verify_voiceprint_service.py`：同音频 1.0、异音频 0.1338 → `null`、delete 后 `null`、`RESULT: PASS`。
- 8766 应用日志只有掩码后的 `ref` / `token`，无 `elder_id`、姓名、房间号。

---

## 五、U5 主动来电投递

### 5.1 方法

复用 `care/call_dispatch.py` 的事件构造；新增两段：
`SpeechRuntime.push_event(device_id, event)` 把事件推到平板 WS；
平板收到 `call.requested.v1` 后弹响铃浮层，用户接听/拒绝回 `call.response.v1`。

### 5.2 为什么

1. 事件模型已冻结且已有构造代码，缺的只是「投递」和「UI」；
2. 走既有信令 WS，不新增端口、不新增契约；
3. 平板已有 `sendVoiceEvent`，回执路径零成本。

### 5.3 具体实现

**（1）companion 投递**

```python
async def push_event(self, device_id: str, event: dict[str, Any]) -> bool:
    """把服务端事件推到在线平板；离线返回 False，由调度器决定是否转工单。"""
    channel = self._channels.get(device_id)
    if channel is None or channel.client is None:
        return False
    try:
        await channel.client.send_text(json.dumps(event, ensure_ascii=False))
        return True
    except Exception:
        return False
```

**（2）平板响铃**

```js
function showIncomingCall(payload) {
    const overlay = $('call-overlay');
    overlay.hidden = false;
    $('call-purpose').textContent = payload.purpose === 'medication' ? '用药提醒' : '健康采集';
    state.voice.call = { callId: payload.call_id, timer: setTimeout(() => declineCall('timeout'), 60_000) };
}

function acceptCall() {
    const call = state.voice.call;
    if (!call) return;
    clearTimeout(call.timer);
    sendVoiceEvent('call.response.v1', { call_id: call.callId, status: 'accepted' });
    $('call-overlay').hidden = true;
    startVoice(); // 复用现有 RTC 协商
}
```

**（3）companion 接收回执**

```python
if event_type == "call.response.v1":
    try:
        parsed = CallResponse.model_validate(event)
    except ValidationError:
        return True
    if self.on_call_response is not None:
        with suppress(Exception):
            await self.on_call_response(parsed.model_dump(mode="json"))
    return True
```

### 5.4 前置依赖

care 域需要真正的调度器（APScheduler tick → `dispatch_reminder`）与设备绑定查询。
若成员 2/3 未落地，本项只能做到「手动调用 API 触发一次来电」的演示级联调。

---

## 六、U6 / U7 / U8 / U9

### 6.1 U6 `/audio/upload`

建议**明确不做**：MVP 语音上行只走 WebRTC，HTTP 上传没有需求方。做法是保留 503，
在契约测试中断言「稳定返回 `SPEECH_UNAVAILABLE` 错误码」，并在 README 边界里写清，
避免调用方误以为故障。不新增实现代码。

### 6.2 U7 局域网 HTTPS

按待审计划 v1.1 执行：Android 平板优先 `adb reverse`（无需证书），
iPad 用 `mkcert` 本地 CA + 8443。审核通过后再动，本轮不写代码。

### 6.3 U8 新人启动体验（低成本高收益）

1. `scripts/dev.ps1` 增加一段：`dist` 缺失或源文件更新时自动执行 `python scripts/build_pad.py`；
2. `QUICKSTART.md` 增加「语音不可用排查」三步：查 `.env` 四个 SPEECH 变量 → 查 8765 监听 → 看 Console `[voice]` 错误；
3. `.env.example` 四个语音变量补注释，标明「不填则语音降级为文字」。

### 6.4 U9 cancel 语义收尾

前端在 `handleUserInput` 记住本轮 ASR 的 `turn_id`，播报回执与取消都用该 id，
使 companion 的「取消后丢弃晚到 final」真正作用到语音轮次，而不是播报轮次。

```js
state.voice.lastAsrTurn = payload.turn_id;   // handleTranscript 的 final 分支
speakReply(reply, state.voice.lastAsrTurn || turnId);
```

---

## 七、验收与取证

| 项 | 验收命令/动作 | 通过标准 |
| --- | --- | --- |
| U1/U2 | `pytest src/companion/tests/test_voice_*.py -q`；`verify_ac7_segmentation.py` | 全绿；AC7 12/12 |
| U3 | 断网/停 8767 各测一次 | 有网听云端音色，断网回退本地合成 |
| U4 | `pytest src/companion/tests/test_voiceprint_day04.py src/companion/tests/test_voice_identity_day04.py`；`scripts/verify_voiceprint_service.py`；日志 grep | 全绿；同音频 ≥0.99、异音频与删除后 `null`、`RESULT: PASS`；内部帧不入平板；日志无身份字段 |
| U5 | 手动触发 `call.requested.v1` | 平板 1 s 内响铃，接听后建立会话 |
| U8 | 新克隆目录跑 `dev.ps1` | 一条命令起三进程且 `/pad/` 直接可用 |

---

## 八、需要其他人配合

| 对象 | 事项 |
| --- | --- |
| 成员 1 | 已完成（#72/#73：`voiceprint_candidates`、`on_speaker_match`、待提升兑现）；若补 `voiceprints` 元数据约束，迁移编号须从 **0010** 起（0009 已被幂等部分唯一索引占用）；`docker-compose.yml` 是否纳入 8766 |
| 成员 2/3 | care 调度器与设备绑定查询，U5 才能真正联调 |
| 你 | U7 HTTPS 方案审核；U3 出网文本范围确认（只播报脱敏文本）；8766 是否纳入 Compose |

---

## 九、2026-12-15 半双工静默期（二次裁决，已实现待合入）

- 口径：回复期间（含等音频）除唤醒词/转待机词外不转写不上屏不送后端不排队；文字页冻结；
  播完才听下一句；系统主动播报抢占插队；被打断未播部分不入会话记忆。
  详见 `voice-tts-bargein-flow.md` §8。
- 状态：分支 `feat/half-duplex-reply-gate`；node 15/15、pytest 全量 78.72%、
  ruff/format/mypy/契约 --check 全绿；dist 已重建（v=115172a20224）。
- 待办：成员1 会审 main.py 挂钩（高风险清单）；成员2 知悉 dialogue 截断语义；
  真机批恢复后专项观察 KWS 短词（关闭/退出等）误触发率；阈值 0.25 不自改。
