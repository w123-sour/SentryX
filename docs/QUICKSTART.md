# 快速启动（Windows + PowerShell）

## 前置依赖（一次性装）

| 依赖 | 最低版本 | 用途 |
| --- | --- | --- |
| [Docker Desktop](https://www.docker.com/products/docker-desktop/) | ≥ 4.x | 跑 PostgreSQL / Redis / FunASR 容器 |
| [Git](https://git-scm.com/download/win) | 任意 | clone + pull |
| [uv](https://docs.astral.sh/uv/) | 最新 | Python 包管理与运行（替代 pip/venv/poetry，一个二进制搞定） |

装 uv：

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

---

## 四步启动

### 第 1 步：clone + 装依赖 + 配 `.env`

```powershell
# clone + 切主干
git clone https://github.com/w123-sour/SentryX.git
cd SentryX
git switch dev

# 装 Python 依赖（严格按 uv.lock 锁文件）
uv sync

# 模板 → 自己的 .env
Copy-Item .env.example .env
```

**打开 `.env`，只改这 1 行，其余一律不动（语音 token 模板已填 dev 默认值）：**

```dotenv
# 🔴 必须改：JWT 签名密钥（32 字节以上，跑下面命令生成）
#    python -c "import secrets; print(secrets.token_urlsafe(48))"
SECRET_KEY=（你的随机串）
```

其余字段已在模板里写好开发默认值：

| 变量 | 模板值 | 说明 |
| --- | --- | --- |
| `SPEECH_SIGNALING_URL` | `ws://127.0.0.1:8765` | 成员 4 Day03 自建信令服务地址 |
| `SPEECH_INTERNAL_TOKEN` | `dev-token` | 信令服务默认 token；生产换成随机串，留空=语音关闭 |
| `STREAM_JWT_SECRET` | `dev-only-stream-secret-change-me` | /stream 端点 JWT；生产要换 |
| `DIALOGUE_PORT` | `real` | 对话链路完整模式 |

> ⚠️ **不要把真实 Key 提交到 Git**。`.env` 已在 `.gitignore`，永远不会被 track。

### 第 2 步：起基础设施

```powershell
docker compose up -d db redis funasr
```

等 1 分钟，确认三个容器 healthy：

```powershell
docker ps --format "table {{.Names}}\t{{.Status}}"
# companion-pg        Up ... (healthy)
# companion-redis     Up ... (healthy)
# funasr              Up ... (healthy)
```

### 第 3 步：一键起全链

```powershell
.\scripts\dev.ps1
```

输出顺序：

```
→ docker compose up -d db redis      ✅
→ 数据库 L3 门禁                     ✅
→ FunASR L3 门禁                     ✅
→ 段② 自建信令 8765（成员 4 交付）     ✅
→ Alembic 迁移 + 种子入库             ✅
→ 起 FastAPI http://127.0.0.1:8000    ✅
```

> 💡 **如果 PowerShell 拦脚本执行**，先跑：
> ```powershell
> Set-ExecutionPolicy -Scope Process Bypass
> ```
> （临时，只当前窗口生效）

### 第 4 步：验证

```powershell
# 全链路验收（companion → 信令 → FunASR → 真实转写）
uv run python scripts/verify_voice_chain_real.py
# 应看到：PASS companion → 自建信令 → FunASR 全链路真实转写通过。

# 种子入库（幂等，dev.ps1 已自动跑过，再次跑也安全）
uv run python scripts/seed_teaching.py
```

浏览器打开：

| 地址 | 说明 |
| --- | --- |
| http://127.0.0.1:8000/ | 前端 SPA 登录页（运营后台 / 护工看板 / 医生视图 / 家属日报 / 平板） |
| http://127.0.0.1:8000/docs | FastAPI Swagger 文档 |

---

## 种子账号

| 账号 | 密码 | 角色 |
| --- | --- | --- |
| `operator_demo_a` | `teach-operator` | operator（运营后台：房间/设备/人设/权限） |
| `staff_demo_a` | `teach-staff-a` | staff（护工看板：工单认领/关闭/用药变更） |
| `doctor_demo_a` | `teach-doctor` | doctor（医生视图：健康趋势/审批） |
| `family_demo_a` | `teach-family` | family（家属日报 H5） |
| `pad_demo_01` | `reg-pad-01` | device（平板：语音对话页） |

---

## 常见坑

| 坑 | 原因 | 解决 |
| --- | --- | --- |
| `error while attempting to bind on address ('127.0.0.1', 8000)` | 8000 被旧进程占 | `netstat -ano \| findstr :8000` 找 PID → `taskkill /PID <pid> /F` |
| FunASR 不健康 | 首次拉镜像慢（~2GB） | 等 2–3 分钟；`docker logs funasr` 看有没有报错 |
| 信令 8765 端口已有 listener | 上次 dev.ps1 没关 | dev.ps1 自动复用（黄色提示），不用管 |
| `/ws/signaling` 返回 403 | `Origin` 没匹配 | `.env` 里 `SIGNALING_ORIGINS` 默认 `http://127.0.0.1:8000`；只有 companion 跑在其他端口时才改 |
| PowerShell 拦 `dev.ps1` | 执行策略 | 见第 3 步的临时绕过 |
| Windows 容器首次 build voice-signaling 失败 | aiortc 需要 ffmpeg 系统库 | Dockerfile.voice_signaling 已写好 apt-get ffmpeg，等镜像构建完即可 |

---

## 手动拆分启动（调试用）

如果想分段看日志，可以拆开跑：

```powershell
# 只起 db + redis
docker compose up -d db redis

# 单独跑自建信令（8765）
uv run python scripts/voice_signaling_service.py --host 127.0.0.1 --port 8765 `
    --funasr-url wss://127.0.0.1:10096 --funasr-insecure --token dev-token

# companion（reload 模式，改 Python 文件自动重载）
uv run uvicorn companion.main:app --host 127.0.0.1 --port 8000 --reload

# 验证直连信令
uv run python scripts/verify_voice_signaling_service.py --url ws://127.0.0.1:8765
```

---

## 语音链路条件说明

voice 域是**条件挂载**的：

| `.env` 配置 | voice 域状态 | 行为 |
| --- | --- | --- |
| `SPEECH_INTERNAL_TOKEN` **有值** | ✅ 挂载 | `/rtc/*` 200、WS /ws/signaling 101 可达 |
| `SPEECH_INTERNAL_TOKEN` **空** | ❌ 不挂载 | `/rtc/*` 全部 503、WS close code 1013 |

fail-closed 设计（AGENTS.md 硬规则 1）：companion 进程内绝对不启动 FunASR，必须通过独立信令服务调用。
