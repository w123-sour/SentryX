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

### 第 1 步：clone 即可，环境交给 `dev.ps1` 自检

```powershell
# clone + 切主干
git clone https://github.com/w123-sour/SentryX.git
cd SentryX
git switch dev

# 可选：想提前装依赖就手动跑（第 3 步的 dev.ps1 也会自动补）
# --extra tts 让 8765 可用云端合成；不加则回复走浏览器本地合成，功能不中断
uv sync --extra dev --extra tts
```

**`.env` 不用手工复制**：`dev.ps1` 发现缺失会自动生成并随机 `SECRET_KEY`；沿用旧 `.env` 的成员，缺 `SPEECH_*` 四项也会被自动补全。想自己控制时才执行 `Copy-Item .env.example .env`，然后按下表改密钥：

```dotenv
# 只有手工复制模板时才需要改：JWT 签名密钥（32 字节以上）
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
→ 环境自检（.env / 语音变量 / dev+tts 依赖） ✅
→ docker compose up -d db redis      ✅
→ 数据库 L3 门禁                     ✅
→ FunASR L3 门禁（拉不到镜像时自动尝试 deploy 镜像包） ✅
→ 段② 自建信令 8765（成员 4 交付）     ✅
→ 平板 dist 自动构建（源码比产物新时）  ✅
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

## 大模型（System Two）配置

不配也能启动，但复杂对话会走兜底话术「我在听，您慢慢说。」——这是 `UnavailableS2` 的 fail-closed 行为，不是故障。要用真实大模型回复，在 `.env` 里补四项后重启 companion：

```dotenv
S2_PROVIDER=qwen
S2_API_KEY=<你自己的 DashScope Key，不要提交>
S2_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
S2_MODEL=qwen-plus
S2_TIMEOUT_MS=1500
```

四项任一为空都会保持兜底；`S2_BASE_URL` 只写到 `/compatible-mode/v1`，代码会自动补 `/chat/completions`。`get_settings()` 有缓存，改完必须重启进程。

---

## 平板（局域网）接入

本机 127.0.0.1 演示可以跳过这一节。用 10 寸平板时必须走 HTTPS：非安全上下文拿不到麦克风权限，且 `/ws/signaling` 会因 Origin 不匹配返回 403。

1. 生成开发证书（含本机局域网 IP SAN）：

```powershell
uv run python scripts/make_dev_cert.py
# 需要指定地址时：uv run python scripts/make_dev_cert.py --ip 10.55.50.146
```

2. 在 `.env` 里启用 TLS 并放行平板访问地址：

```dotenv
TLS_CERTFILE=deploy/dev-tls/cert.pem
TLS_KEYFILE=deploy/dev-tls/key.pem
SIGNALING_ORIGINS=http://127.0.0.1:8000,https://127.0.0.1:8000,https://<平板访问IP>:8000
```

3. 把 `deploy/dev-tls/ca.pem` 传到平板，安装为受信任根证书，然后访问 `https://<平板访问IP>:8000/pad/`。

注意：重新运行 `make_dev_cert.py` 会换一张 CA，已装过 `ca.pem` 的平板需要重装；改 `.env` 后必须重启 companion。

---

## 常见坑

| 坑 | 原因 | 解决 |
| --- | --- | --- |
| `error while attempting to bind on address ('127.0.0.1', 8000)` | 8000 被旧进程占 | `netstat -ano \| findstr :8000` 找 PID → `taskkill /PID <pid> /F` |
| FunASR 不健康 | 首次拉镜像慢（~8GB） | 等几分钟；`docker logs funasr` 看有没有报错 |
| 信令 8765 端口已有 listener | 上次 dev.ps1 没关 | dev.ps1 自动复用（黄色提示），不用管 |
| `/ws/signaling` 返回 403 | `Origin` 没匹配 | `.env` 里 `SIGNALING_ORIGINS` 默认 `http://127.0.0.1:8000`；只有 companion 跑在其他端口时才改 |
| PowerShell 拦 `dev.ps1` | 执行策略 | 见第 3 步的临时绕过 |
| Windows 容器首次 build voice-signaling 失败 | aiortc 需要 ffmpeg 系统库 | Dockerfile.voice_signaling 已写好 apt-get ffmpeg，等镜像构建完即可 |
| 点「说话」提示「语音不可用，已切换为文字输入」 | 多数不是麦克风问题，是语音链路未就绪 | 按下方「语音不可用三步排查」定位 |
| `/pad` 返回 JSON 404 | companion 启动时 `frontend/pad/dist` 不存在 | 重跑 `dev.ps1`（已自动构建），或手动 `python scripts/build_pad.py` 后重启 |
| 前端改了页面没变化 | 看的是旧 dist 产物 | `dev.ps1` 会自动检测重建；手动启动时先跑 `scripts/build_pad.py` |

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

---

## 语音不可用三步排查

「语音不可用，已切换为文字输入」是前端的兜底提示，**所有失败都长这样**，不能据此判断是麦克风坏了。按顺序查：

**第 1 步：查配置**（最常见）

```powershell
Select-String -Path .env -Pattern "SPEECH_|SIGNALING_ORIGINS"
```

`:8000` 的 companion 必须读到 `SPEECH_INTERNAL_TOKEN`（非空）和 `SPEECH_SIGNALING_URL`，改完 `.env` 必须重启 companion。

**第 2 步：查进程**

```powershell
foreach ($p in 8765,10096) { Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue }
```

两个端口都要有 LISTEN；8765 没起时 `dev.ps1` 会自动拉起，FunASR 没起则先 `docker compose up -d funasr`。

**第 3 步：查浏览器**

F12 → Console，找 `[voice]` 开头的报错，对照处理：

| 报错关键词 | 含义 | 处理 |
| --- | --- | --- |
| `NotAllowedError` / `Permission denied` | 浏览器拒绝麦克风 | 地址栏权限图标里允许麦克风；必须用 `localhost` 或 HTTPS 访问 |
| `NotFoundError` | 没有可用输入设备 | 插麦克风或换默认输入设备 |
| `SPEECH_UNAVAILABLE` / 503 | companion 未挂载 voice 域 | 回到第 1 步查 token，重启 companion |
| `RTC_BUSY` | 上一次会话没关干净 | 刷新页面重试 |
| WS 403 | Origin 未放行 | 把当前访问地址加进 `SIGNALING_ORIGINS` |

顺带确认 8765 是否真的在工作：

```powershell
uv run python scripts/verify_voice_signaling_service.py --url ws://127.0.0.1:8765
```
