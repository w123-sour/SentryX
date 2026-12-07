# Companion — 语音陪伴工单智能体

> 部署在 CCRC 康养社区长者卧室 10 寸平板上的 3D 数字人后端 **FastAPI 骨架**。
> 骨架已落地：HTTP API、JWT 三身份鉴权、三道隔离闸门、14 张表 + pgvector 迁移、
> WebRTC 信令、LangGraph 主控 Agent、System One 可替换 mock 分类器、外部依赖 mock adapter。

## 一、业务目标

**谁付钱、谁使用、谁最痛**：付钱的是康养机构（B 端），每天使用的是 75–95 岁长者（C 端），
最痛的是护工（漏服担责）和异地子女（信息不对称）。

- 单人间用药提醒口头确认率 ≥ 85%，漏服工单 15 分钟内到达护工端
- 长者日均主动对话 ≥ 3 次，每次 ≥ 2 分钟
- 每日健康采集完成率 ≥ 90%，结构化字段完整率 ≥ 80%
- 家属日报推送打开率 ≥ 60%
- 端到端延迟 ≤ 2 秒（P95）；System One 分类 ≤ 200ms、准确率 ≥ 90%、敏感召回 ≥ 95%
- ≥ 60% 请求在快决策层闭环；单人间身份识别 ≥ 99%，双人间 ≥ 90%
- 接口自动化测试覆盖率 ≥ 70%，核心 Tool 与权限场景 100%

## 二、架构

```mermaid
flowchart LR
    PAD[长者平板 WebRTC+3D] --> RTC[WebRTC 信令 / aiortc]
    NURSE[护工看板] --> API[FastAPI HTTP API]
    FAMILY[家属 H5] --> API
    API --> S1[System One 快决策<br/>mock 分类器]
    S1 -->|简单意图| AGENT[LangGraph Supervisor<br/>+ 5 个子 Agent]
    S1 -->|敏感告警| HIS[护工工单 / HIS]
    AGENT --> ADAPTER[mock adapter<br/>ASR/TTS/推送/片库]
    API --> PG[(PostgreSQL + pgvector)]
    API --> REDIS[(Redis 会话/限流)]
```

三层分工：高频确定意图走快决策直接路由，复杂多步进受约束主控 Agent，
高危副作用（建工单/通知陪护）走 HITL 子图，不自动越级。

## 三、业务边界（非目标）

- 不做医疗诊断：只记录和提醒，异常值统一走"建议问医生"话术并告警人工
- 不替代 SOS 紧急呼叫：红色按钮直连护士站
- 不做高精度 3D 建模和动捕：现成 VRM + 文本驱动口型
- 不做 AI 歌曲生成/演唱，不用盗版曲库/影库
- 不依赖商业 Jev API：System One 用开源中文权重，可本地部署
- 不接支付、采购、门禁等物业系统
- 不存完整病历和原始录音：只存结构化摘要与脱敏文本，原始音频 72 小时删除
- 不做移动端原生 App：家属侧只做最简 H5
- 不做多租户 SaaS：MVP 单社区部署
- 不做完整 diarization：重叠语音时主动问"谁在说话"

## 四、环境准备

- **uv**（本项目包管理器，已验证 0.12.17）
- **Python 3.12.8**：写在 `.python-version`，`uv sync` 会自动拉取
- **PostgreSQL 15+ 并启用 pgvector 扩展**（迁移脚本会自动 `CREATE EXTENSION`）
- **Redis 6+**（会话状态与限流，骨架阶段延迟连接、不阻塞启动）
- **Git ≥ 2.29**：本仓库使用 SHA-256 对象格式（提交哈希是 64 位），低于该版本的 Git 无法正确读写

### 克隆仓库的注意事项

```bash
git --version        # 必须 ≥ 2.29
git clone https://github.com/w123-sour/SentryX.git
```

- **只能用 `git clone`**。不要在本地 `git init` + `git remote add` 再 push：本地 init 默认建的是 SHA-1 仓库，推送会报
  `fatal: mismatched algorithms: client sha1; server sha256`。
- 上面这个坑在 CI 里也踩过一次：`actions/checkout` 会按 SHA 拉 PR 的 merge ref，GitHub 对这个仓库返回
  `couldn't find remote ref`，四个 job 全挂在第一步。现在工作流改成 `git init --object-format=sha256` 后显式拉
  `refs/pull/N/head`，已经修好并进了 `dev`，个人不需要做任何额外配置。

## 五、本地启动

### 方式一：一键脚本（推荐）

前置：先在 Windows 启动 **Docker Desktop**，等托盘图标变绿（脚本会检测 daemon，没起来会直接报错退出）。

```powershell
cd "项目所在路径"
.\scripts\dev.ps1          # Windows（PowerShell）
```

```bash
cd "项目所在路径"
bash scripts/dev.sh        # Linux / macOS / Git Bash
```

两个脚本逻辑一致：`docker compose up -d` 起 PostgreSQL + Redis 容器 → 等数据库就绪 →
`alembic upgrade head` 建 14 张表 + 两个 HNSW 向量索引 → 启动 FastAPI。
首次运行会拉取镜像，数据存在 Docker 卷里，重复运行不会重复建表。

> 本机已装 PostgreSQL / Redis 导致 5432 / 6379 被占用时，在 `.env` 里设 `PG_PORT=15432`、`REDIS_PORT=16379`，
> 并同步修改 `DATABASE_URL` / `REDIS_URL` 的端口，再跑脚本。

打开 <http://127.0.0.1:8000/docs> 查看全部路由；健康检查 `GET /healthz`。
不用库时执行 `docker compose down` 收掉容器（数据卷保留）。

### 方式二：手工步骤（不使用 Docker）

先自行准备 PostgreSQL 15+（含 pgvector 扩展）与 Redis 6+，再执行：

```bash
uv sync --extra dev
cp .env.example .env          # 按需修改数据库/Redis/JWT 密钥
uv run alembic upgrade head   # 建 14 张表 + 两个 HNSW 向量索引
uv run uvicorn companion.main:app --reload --port 8000
```

项目路径按你的实际位置调整；`.env` 里的 `DATABASE_URL` / `REDIS_URL` 要指向你自己的服务。

## 六、验证

```bash
uv run --extra dev pytest                      # 鉴权 / 三道闸门 / adapter / 敏感告警 / WebRTC 用例
uv run --extra dev pytest --cov=companion --cov-report=term-missing

uv run --extra dev ruff check .                # 静态检查
uv run --extra dev ruff format --check .       # 格式
uv run --extra dev mypy                        # 类型检查
```

首次 `uv sync --extra dev` 后执行一次 `uv run --extra dev pre-commit install`，
之后每次 commit 会自动跑 ruff 与 mypy。CI（`.github/workflows/ci.yml`）会重复这四项，
结果作为合并前的必需检查，口径见 `CONTRIBUTING.md`。

提交 PR 后还需要 **1 位协作者 Approve**，且 `lint / typecheck / test / migrations` 四项全绿、分支保持最新才能 squash 合并；
不能自批自合。外部 fork 提的 PR，首次 CI 要在 Actions 页面点一次 **Approve and run workflows**，否则检查会一直停在 pending。

### 语音链路性能自测（选型前每人跑一次）

本地 ASR / TTS 能否跑动，靠实测而不是猜。脚本会打印机器信息 + 三项 RTF：

```powershell
uv sync --extra dev --extra audio
uv run --extra audio python scripts/bench_audio.py
```

首次运行自动从 hf-mirror.com 下载约 350MB 模型到 `.cache/audio-models/`（已 gitignore，
**不要提交模型**）；之后复用缓存，加 `--skip-download` 可离线跑。

判定口径：`RTF = 处理耗时 / 音频时长`，**≤ 0.5 可用**，0.5~1.0 只能分段识别，> 1.0 本机承载不了。

参考实测（i5-11260H / 32GB / RTX 3050，纯 CPU 4 线程，显卡未参与）：

| 方案 | RTF | 说明 |
|---|---|---|
| 流式 ASR zipformer-zh-14M | 0.03~0.05 | 边说边出字 |
| 分段 ASR SenseVoice-small int8 | 0.04~0.05 | 识别更完整，带语气词 |
| TTS matcha-icefall-zh-baker + hifigan_v2 | 0.08~0.10 | 首块出声约 180ms |

**两个坑**（已实测，别重复踩）：

- **VITS 类 TTS 不要用 int8 量化版**。melo-tts int8 实测 RTF 2.88，比 fp32 慢 6 倍，加线程无效；
  ASR 的 int8 则正常，两者不能一概而论。
- **线程数不是越多越好**。6 核 12 线程机器上最佳点是 4 线程，开到 12 反而更慢，脚本已固定为 4。

测的时候请保持 Docker 与浏览器开着，空机数据不作数。把输出连同机器信息发群，作为选型依据。

## 七、目录结构

```
src/companion/
  main.py                 应用装配、lifespan、异常处理
  config.py               pydantic-settings 配置
  api/                    路由与依赖注入（deps.py 集中注入身份）
  schemas/                Pydantic 请求/响应契约
  domain/models.py        SQLAlchemy 14 张表 + pgvector
  infra/                  数据库、Redis、外部依赖 mock adapter
  security/               JWT 三身份、RBAC、三道隔离闸门
  system_one/             快决策接口 + 可替换 mock 分类器
  agents/                 LangGraph Supervisor + 5 个子 Agent 骨架
  rtc/                    WebRTC 信令 + aiortc PeerConnection
  tests/                  鉴权、闸门、adapter、WebRTC 用例
migrations/versions/0001_initial.py   初始迁移
scripts/dev.sh / dev.ps1              一键启动（Linux/macOS 与 Windows）
scripts/bench_audio.py                本地 ASR/TTS 性能基准（模型自动下载到 .cache/）
.github/workflows/ci.yml               lint / typecheck / test / migrations 四个 job
.pre-commit-config.yaml                ruff + mypy 本地钩子
CONTRIBUTING.md                        分支策略、提交前必跑命令、PR 流程
```

## 八、骨架边界（后续迭代点）

- System One 当前是确定性关键词 mock；接真模型只需实现 `SystemOneClassifier` 并在工厂注册
- 外部依赖全部是 mock adapter；上线实现接口后改配置即可，业务代码不动
- 业务 CRUD 目前返回占位数据；真实落库逻辑按路由注释逐条替换
- 微信推送形态锁定公众号模板消息，DB 与接口已预留 `channel` 字段便于多渠道切换
- 护工 token 由 `/api/v1/auth/staff` 签发时必须携带 `elder_ids`（按排班授权负责的长者），
  服务端自动生成 `elder:<id>` scope，不接受调用方手写通配；骨架阶段由调用方传入，
  后续接真排班系统时需在服务端补一层校验
