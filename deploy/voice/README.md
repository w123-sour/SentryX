# 语音服务（FunASR 2pass）

本目录只放配置样例、模型清单与故障排查说明，不含 Compose 服务定义（由成员 1 独占）。
自研实现统一 Python 3.12.8；课堂 `asr` 工程仅作参考，不由我们执行。
companion 只连 `SPEECH_SIGNALING_URL`；`SPEECH_ASR_URL` 仅给 `scripts/voice_l3_probe.py` 做 L3 探针。
不在此目录放业务代码。

## 1. 模型分发（路线 A）

ASR 模型由成员 1 在构建期烤进 FunASR 镜像只读层（`/workspace/models`），新人不需要模型源文件，
也不需要 `deploy/voice/models`。镜像以 tar 交付：

```powershell
docker load -i <funasr-asr-image>.tar
```

声纹/VAD（`sherpa-onnx/`）不随镜像走，随外部语音服务目录分发；companion 仓库不存模型。

## 2. 启动

成员 1 的 Compose 合入后，在仓库根目录启动 FunASR 服务：

```powershell
docker compose up -d --wait
docker compose ps
```

就绪以第 3 节 L3 探针为准，不以容器 healthy 为准。

## 3. 验证

```powershell
uv run --frozen --extra dev python scripts/voice_l3_probe.py --url wss://127.0.0.1:10096 --insecure --expect-text 欢迎大家
```

看到 `PASS` 才算就绪；容器 healthy 但探针失败，通常是模型目录不对或模型未加载。

## 4. 常见故障

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| healthy 但探针超时 | 模型未加载或目录错 | `docker compose logs --tail=200 funasr` |
| 端口占用 | 10096 被旧容器占用 | `docker ps` 找到旧容器并停止，或改 `FUNASR_PORT` |
| TLS 握手失败 | 自签名证书 | 探针加 `--insecure`，仅限本地 |
| 拉镜像失败 | 网络/代理 | 用课堂 tar 离线导入，或检查 Docker 代理 |

## 5. 自建信令服务（8765，Python 3.12.8）

课堂 8765 不再作为依赖；全组统一使用自建服务，定义见
`docs/proposals/voice-signaling-service.md`。

```powershell
uv run --frozen python scripts/voice_signaling_service.py `
  --host 127.0.0.1 --port 8765 `
  --funasr-url wss://127.0.0.1:10096 `
  --token dev-token --devices pad_demo_01
```

companion 设置 `SPEECH_SIGNALING_URL=ws://127.0.0.1:8765`、`SPEECH_INTERNAL_TOKEN=dev-token`。
真实 WebRTC 验收：

```powershell
uv run --frozen python scripts/verify_voice_signaling_service.py
uv run --frozen python scripts/verify_voice_chain_real.py
```

服务只做信令 + ASR，不做 TTS；连续 3 秒无音频视为本轮结束。
Compose 服务定义仍由成员 1 独占，合入前用上述命令启动。
