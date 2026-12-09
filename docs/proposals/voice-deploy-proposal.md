# 语音服务部署提案（proposal）

状态：**提案，未被任何启动脚本引用，不随 PR 合入启动编排。**
归属：Compose overlay 服务定义与三段启动编排由成员 1 独占；本文件只记录成员 4 的建议形状，
供成员 1 签收后并入 `docker-compose.yml` 与 `scripts/dev.ps1`。

## 1. Compose overlay 建议

```yaml
services:
  funasr:
    image: registry.cn-hangzhou.aliyuncs.com/funasr_repo/funasr:funasr-runtime-sdk-online-cpu-0.1.13
    container_name: sentryx-funasr
    platform: linux/amd64
    privileged: true
    init: true
    restart: unless-stopped
    ports:
      - "${FUNASR_PORT:-10096}:10095"
    # 路线 A：ASR 模型已烤进镜像只读层 /workspace/models，运行时无模型挂载
    working_dir: /workspace/FunASR/runtime/websocket/build/bin
    entrypoint: ["/workspace/FunASR/runtime/websocket/build/bin/funasr-wss-server-2pass"]
    command:
      - --download-model-dir
      - /workspace/models
      - --vad-dir
      - damo/speech_fsmn_vad_zh-cn-16k-common-onnx
      - --model-dir
      - damo/speech_paraformer-large-vad-punc_asr_nat-zh-cn-16k-common-vocab8404-onnx
      - --online-model-dir
      - damo/speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-online-onnx
      - --punc-dir
      - damo/punc_ct-transformer_zh-cn-common-vad_realtime-vocab272727-onnx
      - --lm-dir
      - damo/speech_ngram_lm_zh-cn-ai-wesp-fst
      - --itn-dir
      - thuduj12/fst_itn_zh
      - --hotword
      - /workspace/models/hotwords.txt
      - --port
      - "10095"
      - --decoder-thread-num
      - "${FUNASR_DECODER_THREADS:-4}"
      - --model-thread-num
      - "1"
      - --io-thread-num
      - "1"
      - --certfile
      - /workspace/FunASR/runtime/ssl_key/server.crt
      - --keyfile
      - /workspace/FunASR/runtime/ssl_key/server.key
    healthcheck:
      test:
        - CMD
        - python3
        - -c
        - >-
          import socket, ssl;
          c = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT);
          c.check_hostname = False;
          c.verify_mode = ssl.CERT_NONE;
          s = socket.create_connection(('127.0.0.1', 10095), timeout=5);
          t = c.wrap_socket(s, server_hostname='localhost');
          t.close()
      start_period: 600s
      interval: 15s
      timeout: 8s
      retries: 5
    stop_grace_period: 30s
    logging:
      driver: json-file
      options:
        max-size: "20m"
        max-file: "3"
```

要点：

- `platform: linux/amd64`：课堂镜像只有 amd64。
- `start_period: 600s`：模型加载慢，180 秒会在冷启动时误判 unhealthy。
- 路线 A：`damo/`、`thuduj12/`、`hotwords.txt` 由 `Dockerfile.funasr` 在构建期 COPY 进镜像只读层；
  镜像 tar 由成员 1 交付，新人 `docker load` 后直接 `compose up`。
- 不写 Redis：课堂信令的 token 存储由课堂进程负责。

## 2. 启动与就绪门禁建议

```powershell
# 启动语音服务并等到 L3 就绪；失败返回非 0，不把“容器起了”当成功。
$ErrorActionPreference = 'Stop'
$port = if ($env:FUNASR_PORT) { [int]$env:FUNASR_PORT } else { 10096 }
$probe = 'scripts\voice_l3_probe.py'

$own = docker ps --filter 'name=sentryx-funasr' --filter 'status=running' -q
$listener = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if (-not $own -and $listener) {
    Write-Host "端口 $port 已有服务，优先复用；若不是课堂 FunASR，请先确认归属" -ForegroundColor Yellow
    docker ps --filter "publish=$port" --format '{{.Names}} {{.Ports}}'
} elseif (-not $own) {
    docker compose up -d --wait
    if ($LASTEXITCODE -ne 0) { throw 'compose up 失败，查看 docker compose logs funasr' }
}

$deadline = (Get-Date).AddSeconds(180)
while ((Get-Date) -lt $deadline) {
    uv run --frozen --extra dev python $probe --url "wss://127.0.0.1:$port" --insecure --expect-text '欢迎大家'
    if ($LASTEXITCODE -eq 0) { Write-Host 'L3 READY'; exit 0 }
    Start-Sleep -Seconds 5
}
throw "180 秒内 L3 未通过，查看 docker compose logs funasr"
```

## 3. 与成员 1 的边界

- 本文件不进入启动脚本，不改 `docker-compose.yml`、`scripts/dev.ps1`。
- 10096 若已被课堂 FunASR 占用，只复用，不 `docker run` 另起容器。
- 镜像 tag、模型只读层、健康检查、证书口径由成员 1 在 Compose 锁定。
