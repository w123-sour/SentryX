# 语音服务（FunASR 2pass）

本目录只放配置样例、模型清单与故障排查说明，不含 Compose 服务定义（由成员 1 独占）。
自研实现统一 Python 3.12.8；课堂 `asr` 工程仅作参考，不由我们执行。
companion 只连 `SPEECH_SIGNALING_URL`；`SPEECH_ASR_URL` 仅给 `scripts/voice_l3_probe.py` 做 L3 探针。
不在此目录放业务代码。

## 1. 准备模型

模型不入库，从课程提供的模型资源目录复制一次：

```powershell
$env:FUNASR_MODELS_SRC='<课程模型资源目录>'
New-Item -ItemType Directory -Force deploy\voice\models | Out-Null
Copy-Item "$env:FUNASR_MODELS_SRC\*" deploy\voice\models -Recurse
```

模型也可留在原目录，启动时用绝对路径：

```powershell
$env:FUNASR_MODELS_DIR='<课程模型资源目录>'
```

## 2. 启动

Compose 服务定义与启动编排归成员 1；本目录 overlay 只是
`docs/proposals/voice-deploy-proposal.md` 里的提案，不参与启动。
成员 1 的 Compose 合入后，在仓库根目录启动 FunASR 服务：

```powershell
docker compose up -d --wait
docker compose ps
```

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
