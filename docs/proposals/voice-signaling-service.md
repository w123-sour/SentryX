# 自建语音信令服务（8765）立项说明

- 负责人：成员 4（实时语音与设备接入）
- 运行时：Python 3.12.8（与 companion 一致）
- 状态：已在本机跑通真实 WebRTC 音频 → FunASR → 转写；供全组统一使用
- 代码：`scripts/voice_signaling_service.py`；验收：`scripts/verify_voice_signaling_service.py`、`scripts/verify_voice_chain_real.py`

## 1. 为什么自建

课堂 `asr` 工程是 Python 3.13，仅作参考，不纳入我们的启动链路；课堂 8765 也未在本机稳定提供。
自建服务用 3.12.8 复刻 companion 需要的信令协议，并把音频直接接到本机 FunASR，避免依赖课堂进程。

## 2. 链路

```text
平板 / 验收客户端
   │ WebRTC 媒体（Opus）
   ▼
companion /rtc/* + /ws/signaling        ← 只代理 SDP/ICE 与转写事件
   │ WS 信令（Bearer）
   ▼
自建 8765 服务（aiortc）
   │ 16 kHz 单声道 PCM，60 ms/块
   ▼
FunASR 2pass 10096
   │ online / offline
   ▼
call_text(asr_partial / asr_final) → companion → speech.transcript.v1
```

companion 不直连 10096，也不处理媒体；媒体终点是本服务。

## 3. 协议

与 companion `SpeechRuntime` 保持同形：

| 方向 | 帧 | 说明 |
| --- | --- | --- |
| 客户端 → 服务 | `{"type":"login","device_code":"pad_demo_01"}` | 服务回 `login_ok` |
| 客户端 → 服务 | `{"type":"invite","from":...,"to":"agent001"}` | 兼容课堂协议，服务忽略 |
| 客户端 → 服务 | `{"type":"offer","sdp":"..."}` | 服务创建 aiortc 连接并回 `answer` |
| 客户端 → 服务 | `{"type":"candidate",...}` | 可选；answer SDP 已带本机候选 |
| 客户端 → 服务 | `{"type":"hangup"}` | 关闭会话 |
| 服务 → 客户端 | `{"type":"answer","sdp":"..."}` | 含 ICE 候选 |
| 服务 → 客户端 | `{"type":"call_text","kind":"asr_partial\|asr_final","text":"..."}` | 转写结果 |

## 4. 启动

```powershell
# 1) FunASR 先就绪（10096）
docker compose up -d --wait

# 2) 自建信令（8765）
uv run --frozen python scripts/voice_signaling_service.py `
  --host 127.0.0.1 --port 8765 `
  --funasr-url wss://127.0.0.1:10096 `
  --token dev-token `
  --devices pad_demo_01
```

companion 侧：

```powershell
$env:SPEECH_SIGNALING_URL='ws://127.0.0.1:8765'
$env:SPEECH_INTERNAL_TOKEN='dev-token'
$env:SIGNALING_ORIGINS='http://127.0.0.1:8000'
uv run uvicorn companion.main:app --host 127.0.0.1 --port 8000
```

需要 TLS 时加 `--certfile`、`--keyfile`，并把 `SPEECH_SIGNALING_URL` 改成 `wss://...`。

## 5. 验收

```powershell
# 直连服务：真实 WebRTC → FunASR
uv run --frozen python scripts/verify_voice_signaling_service.py

# 经 companion：登录 → offer → 转写 → 关闭
uv run --frozen python scripts/verify_voice_chain_real.py
```

2026-12-09 本机结果：

```text
partial=['欢迎','大家','来体','验达摩','院推','出的','语音','识别模']
final=欢迎大家来体验达摩院推出的语音识别模型。
PASS companion → 自建信令 → FunASR 全链路真实转写通过。
```

## 6. 边界

- 只做信令 + ASR，不做 TTS；播放仍由后续 TTS 服务负责。
- 连续 3 秒无音频视为本轮说话结束并触发 FunASR 收尾；长静默后需重新建立一轮。
- 不做多人分离；同一 `device_code` 新 offer 会替换旧会话。
- 尚未写入 Compose；在成员 1 把服务定义合入前，用上面的命令启动。
- 不读取、不修改课堂工程目录。
