# SentryX_颐养

项目需求和各成员开发手册见 [项目文档索引](./docs/README.md)。

Python 包为 `companion`，开发分支为 `dev`。这是 PRD v1.6 和《五人并行开发实现与契约手册》的实现基线。课程使用教学档案和模拟外部业务接口，核心业务待各模块实现并取证。

> **当前进度（2026-12-10，dev `331687b`，Day05 集成版本日）**：T1 HTTPS 启动 + cookie/Origin 收敛、T3① `close_device` 失败重试已合入；T4 200 条冻结评测集已由成员 1 复核签字、T2 RTC/HTTP 权限语义核对 + 9/9 跨设备/过期会话拒绝实测已出（证据见 `docs/development/day05-t*.md`）；0008/0009 迁移经真库验收；U4 声纹全链路与唤醒词已合入 dev。**未闭合**：直连 vs 代理耗时对比缺成员 4 的 P50/P95 数据、跨设备（真机平板 / 局域网 IP）HTTPS 未实测。**2026-12-11 更新**：T3② 在**单进程单实例**部署下已闭合（撤销后旧设备每请求 401、进程重启由 8765 自行释放会话；多进程需额外机制，见 [SECURITY.md](./SECURITY.md) 第五节第 1 条）、原始音频 72h 自动删除已落地（`scripts/cleanup_audio.py` + compose 定时）、本机 HTTPS 一键可用（证书文件存在守卫 + `.env` 自动回填，见第五节第 3 条）。详见 [SECURITY.md](./SECURITY.md) 与 `docs/development/member-01-platform.md` §13.6。

## 项目边界

不做医疗诊断、不取代紧急呼叫，不连接真实 HIS 或微信业务数据。核心健康、提醒和工单在后续域内实际实现，医院与微信联调使用模拟接口。测试录音只使用课程允许的来源。真实测试向量默认临时本地使用；日志不保存原始录音、凭证或完整健康文本。

## 运行

需要 Python 3.12（`>=3.12.8,<3.13`）、uv、Docker Desktop。Windows 上从仓库根目录执行：

```powershell
.\scripts\dev.ps1
```

`GET /healthz` 验证进程启动；`/docs`、`/openapi.json` 展示现行 HTTP 合同。一键启动用 `.\scripts/dev.ps1`。脚本会依次自检并补齐 `.env`（含语音变量与 TLS 证书路径）、本地 CA 证书、Python 依赖、平板 `dist`、数据库迁移与种子，最后启动 FastAPI；不要只用 `uv run uvicorn companion.main:app`，不生成 `.env` 时 voice 域不会挂载（`/rtc/*` 全部 503），缺少 `frontend/pad/dist` 时 `/pad` 也会 404。`uv sync --extra dev --extra audio --locked` 用于语音开发者，已有 `scripts/bench_audio.py` 是组件基准，用于复测配置，不是实际端到端验收。

## 配置档位

所有环境变量集中在 `src/companion/config.py` 的 `Settings` 读取，业务代码不直接读 `os.environ`。`scripts/dev.ps1` 会自检并补齐 `.env`，本地演示开箱即用；**下列默认值仅为教学演示态，生产部署必须显式覆盖**，不要把默认值当成已接线。

| 配置项 | 默认值 | 含义 / 生产要求 |
| --- | --- | --- |
| `app_env` | `dev` | 部署档位；生产设 `prod` |
| `secret_key` / `stream_jwt_secret` | `dev-only-…` 明文串 | 演示用固定密钥；生产必须换成随机的 32 字节以上密钥 |
| `platform_store` | `memory` | 平台仓储走进程内；生产设 `db` 接 PostgreSQL |
| `database_url` | 本地 `postgres/postgres` | 生产指向实际库并改凭据 |
| `tls_certfile` / `tls_keyfile` | 空 | 两字段都非空且文件存在才以 HTTPS 启动，否则退回 HTTP；生产必须配齐 |
| `system_one_provider` | `mock` | S1 走关键词表；真指标须设 `chinese-jev` / `laya` 并配好端点（默认仍非真权重） |
| `dialogue_port` | `real` | 对话端口形态；`mock` 为无依赖演示模式 |
| `s2_provider` | 空 | 空=未接通（回退兜底话术）；接真模型须设 provider 并配齐 key/base_url/model |
| `asr_adapter` / `tts_adapter` | `mock` | 语音走 WebRTC 经 8765 信令，不经 upload；`audio/upload` 固定 503 是已知合同项 |
| `notification_adapter` / `his_adapter` / `media_adapter` | `mock` | **real 分支未接线**，选 `real` 会启动即报 NotImplementedError；见下 |
| `embedding_adapter` | `mock` | real 分支已接线（OpenAI 兼容 embedding，须 1024 维模型） |
| `speech_internal_token` / `voiceprint_internal_token` | 空 | 空=对应能力显式关闭；各自独立，不互相回落 |

外部适配器的真实实现状态（`src/companion/infra/adapters/__init__.py`）：`tts_adapter=real` → `EdgeTtsAdapter` 已接线，`embedding_adapter=real` → `OpenAICompatibleEmbeddingAdapter` 已接线；`notification` / `asr` / `his` / `media` 四个的 `real` 分支仍是占位（`raise NotImplementedError`），生产要接须先实现对应适配器并注册进工厂。语音上行走 WebRTC，不走 `audio/upload`。

`api/v1/` 与 `rtc/` 两个包标记为 DEPRECATED，仅为历史回归测试基座，生产 app 刻意不挂载；新端点写进对应域的 `api.py`，不要加到 `main.py` 的 `include_router`。

## 并行开发入口

| 模块 | 路径 | 主要责任 |
| --- | --- | --- |
| 成员 1 | `src/companion/platform/` | 装配、认证、授权、房间/设备/人设与公共 HTTP |
| 成员 2 | `src/companion/dialogue/` | 对话、S1/S2、MCP 与评测 |
| 成员 3 | `src/companion/care/` | 提醒、计划审批、健康复核、工单 |
| 成员 4 | `src/companion/voice/` | RTC、来电 WS、语音服务、CAM++ |
| 成员 5 | `src/companion/services/` | 教学片库、记忆、日报与模拟通知 |

`src/companion/contracts/` 保存共享 DTO、端口和版本化事件。`create_app()` 接受 `authorizer`、`domain_ports` 与 `signaling_port`，测试时注入确定性实现；模块不得导入其他领域的实现。授权端口必须同时验证登录凭证、当前授权和资源归属。角色粗筛在 HTTP 实现，不取代资源级校验。

默认启动未装配认证和领域实现。缺少凭证的受保护请求返回 401；登录及已获授权但尚未接入的操作返回 503，不签发演示 token，不返回假工单或假语音成功回执。旧三身份签发和旧业务路由只保留在历史模块及测试，不注册到正式应用。数据库已有 `0001_initial` 保持不变；各域新表和数据迁移由成员 1 审查后追加。前端全员共建；如果 `frontend/pad/dist` 已构建，应用将其挂在 `/pad`，四端页面仍由前端和平台的联调任务交付。

## 契约与检查

```powershell
uv run --extra dev python scripts/export_contracts.py --check
uv run --extra dev pytest --cov=companion --cov-fail-under=70
uv run --extra dev ruff check .
uv run --extra dev mypy
```

修改公共模型后用 `uv run --extra dev python scripts/export_contracts.py` 更新快照，并由提供方与消费方一起评审。业务 JSON 统一 `data/error/trace_id`；WS 使用独立版本化事件，不计入 OpenAPI 的 48 个 HTTP 操作。当前验证是骨架及契约验证，不能代替 G5 的实库、平板与模型验收。G5 覆盖率目标为 70%。

## 语音部署（路线 A）

ASR 采用路线 A：模型在构建期烤进镜像只读层，运行时无模型挂载。

```powershell
# 构建上下文 = 已校验模型目录（含 damo/、thuduj12/、hotwords.txt）
docker build -f Dockerfile.funasr -t sentryx-funasr:0.1.13-routeA <models-dir>
# 新人交付：save 成 tar → load → compose up，不需要模型源文件
docker save sentryx-funasr:0.1.13-routeA -o sentryx-funasr-routeA.tar
docker load -i sentryx-funasr-routeA.tar
```

已产出交付件：`deploy/voice/sentryx-funasr-0.1.13-routeA.tar`（2.17GB，sha256 `529b921658ddf26271a4967fbc3407b02533b2d622b34939d7e198734e223dba`，已 `docker load` 回验）。该 tar 被 gitignore 排除、不入库，随交付带外传递；新人 `docker load -i` 后 `compose up` 即可，无需模型源文件。

镜像亦已推送阿里云 ACR（个人版实例域名，公开）：`crpi-92xazalt3x5pqy0z.cn-hangzhou.personal.cr.aliyuncs.com/sentryx/sentryx-funasr:0.1.13-routeA`。`docker-compose.yml` 的 funasr 已指向该地址，新人 clone 后 `compose up` 自动 pull，无需 tar 或模型源文件；tar 仅作离线兜底。镜像 manifest digest `sha256:b7b10d9ebf31c3f9df4d3408857644294e3c51fc93998a3641f85115e6b2f9e9`。重建/推送注意：damo 按子目录拆 COPY 层；build 加 `--provenance=false --sbom=false`（个人版 ACR 不认 OCI attestation manifest）；大层上传建议 daemon `max-concurrent-uploads: 1`。

`docker-compose.yml` 的 `funasr` 服务引用该镜像（10096→10095，无模型挂载）。`scripts/dev.ps1` 按三段启动：① FunASR 容器（10096 已被课堂 FunASR 占用时复用、不另起）→ L3 探针门禁 → ③ companion；②自建信令 8765 与 ②.5 声纹 8766 夹在 L3 门禁之后、companion 之前。迁移与建表在中间执行。声纹/VAD（sherpa-onnx/）不进镜像，随外部语音服务目录分发。

**端口登记表（本机开发）**

| 端口 | 归属 | 协议 | 启动者 | 不可用时的行为 |
| --- | --- | --- | --- | --- |
| 10096 | FunASR（容器 `sentryx-funasr`，课堂容器可复用） | wss | `dev.ps1` 段① | 语音全链路不可用，`/pad` 降级文字 |
| 8765 | 自建语音信令 `scripts/voice_signaling_service.py` | ws/wss | `dev.ps1` 段② | `/rtc/*` 503、`/ws/signaling` 1013 |
| 8766 | 声纹服务 `scripts/voiceprint_service.py`（**宿主进程，不进 docker-compose**） | http | `dev.ps1` 段②.5（`VOICEPRINT_INTERNAL_TOKEN` 为空则跳过） | 双人间保持 generic，ASR/TTS 与主链路不受影响 |
| 8000 | companion（FastAPI） | http/https（**条件启用**：`TLS_CERTFILE`/`TLS_KEYFILE` 有成对值、且两个证书文件都真实存在才以 TLS 起，未配或文件缺失均退回明文，见 `main.py:1100` 的 `_tls_files_ready`） | `dev.ps1` 段③ | — |

声纹服务的 token 必须独立：`VOICEPRINT_INTERNAL_TOKEN` 不回落 `SPEECH_INTERNAL_TOKEN`，语音服务无权调声纹服务；`VOICEPRINT_REF_SECRET` 为空时 companion 不下发候选（fail-closed）。8766 只接收 `voiceprint_ref` 与 `candidate_token`，不接收 `elder_id`；向量只存内存、72 h TTL、不落盘。

**声纹联调取证**：`uv run python scripts/verify_voiceprint_chain.py`（先 `scripts/dev.ps1` 把 8765/8766/FunASR 起好）。

- 阶段一（8766 直连）：整段注册 → 末尾音频窗比对，验 enroll / ref / token 链路，并额外出一个「同人跨窗」分数；
- 阶段二（8765 全链路）：把 wav 当平板麦克风走真 WebRTC → ASR final → 8765 取末尾音频窗 → 8766 → `speaker_match`；
- fixed 后端在两段上分别表现为「同字节 1.0」与「opus 化后必然 miss（判 EXPECTED-MISS，不算失败）」；
- 只想验接口、不连 8765 时加 `--skip-chain`；
- 窗口秒数与判定地板**默认从服务端源码读**（`voice_signaling_service.PCM_TAIL_BYTES`、`voiceprint_service.MIN_SIMILARITY`），服务端调了脚本自动跟上；`--window-seconds`/`--min-similarity` 只用于复现别的口径。`/health` 现在只回 `{"status":"ok"}`，`model_version` 从 match 响应里取。

数字口径（别混用）：同段录音内部跨窗（整段 vs 头/尾）只能证明模型对同信道同内容稳定，CAMPPlus 上通常 0.91–0.95，**不能当跨会话识人依据**；真人跨会话实测同人 6 s 0.70–0.78、15 s 注册 0.76–0.78、3 s 窗 0.60–0.66，异人 0.53–0.67。所以「3 秒窗 + 0.80 地板」在真人身上必然 miss，是窗长与信道问题，不是链路 bug；定档要先凑 ≥5 同人 + ≥5 异人样本出分布与误识率。

**CAMPPlus 权重（clone 后不用手工拷）**：`uv run python scripts/fetch_speech_models.py --what speaker`（`--check` 只校验），落 `.cache/audio-models/campplus/`（`.cache/` 已 gitignore）。地址与 sha256 固定写在脚本里、**不从台账读**——台账可改就等于可下任意文件；校验不过脚本自己删半成品并退出 2。`dev.ps1`/`dev.sh` 先按 `.cache/audio-models` → `.cache/models` → `var/models` 找，找不到就调这个脚本下，再找不到才回落 fixed 并提示「只验链路、不能识人」。跑 CAMPPlus 要 `uv sync --extra dev --extra tts --extra audio`（uv 只装本次指定的 extra，漏 `--extra dev` 会把 ruff/pytest 卸掉）。台账唯一口径见 `docs/voice-models.md` 第 2 节。

**信令上游 8765 为 repo 自建服务**：`scripts/voice_signaling_service.py`（成员 4，Python 3.12.8，aiortc；媒体直连本机 FunASR 10096，课堂 asr 进程仅作参考、不纳入启动链路）。默认 `ws://127.0.0.1:8765`（加 `--certfile/--keyfile` 可启 wss；`--token` 建议与 `SPEECH_INTERNAL_TOKEN` 一致）；companion `SPEECH_SIGNALING_URL` 须与协议一致（默认 ws 时设 `ws://127.0.0.1:8765/ws`）。登记：执行人 成员 1（部署拉起）／时间 2026-12-09；`scripts/verify_voice_signaling_service.py` 实测 PASS（真实 WebRTC 音频→转写）。

**AC6/AC7 当前状态：通过。** 路线 A 镜像 L3 PASS；`dev.ps1` 全链路（复用 10096 + L3 门禁 + 迁移）实跑 PASS；8765 改由 repo 自建信令提供并实测 PASS；成员 4 语音侧 WS／端到端复验见 #40、#46、#49（含 AC7 断句样例 `scripts/fixtures/ac7_samples.json` 与校验脚本）。
