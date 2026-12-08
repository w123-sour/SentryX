# 成员 4 Day02 环境接入与 L3 取证

- 日期：2026-12-08
- 执行人：成员 4
- 分支：`feat/voice-day02-l3-probe`
- 状态：**代码与文档完成；门禁 1 未通过（镜像未落地、D1 未启动）**；真实 L3 挂 Day03 入口

## 1. 环境与版本

| 项 | 实际值 | 取证方式 |
| --- | --- | --- |
| Docker | `29.9.3` | `docker info --format '{{.ServerVersion}}'` |
| 课堂 asr 工程 | `D:\2605\14.项目实战\kangban\asr`，HEAD `5184adb` | `git rev-parse HEAD` |
| 课堂工程工作区 | **不干净**：4 个已修改、8 个未跟踪 | `git status --porcelain` |
| FunASR 镜像 | 本机不存在 | `docker images` 无 funasr 条目 |
| 宿主端口 10095 / 10096 | 均未监听 | `Test-NetConnection` |
| companion Python | 3.12.8 | `.venv\Scripts\python.exe --version` |
| `websockets` | 17.4 | 由 `uvicorn[standard]` 传递引入 |
| 探针音频 | `probe_l3_zh_16k.wav`，177572 字节，5.55 秒 | `Get-FileHash` + `wave` |

## 2. 启动步骤（待现场补全）

课堂工程与镜像到位后按 Day02 计划第 6 节步骤 1 执行，并在此补实际命令、截图与端口映射。

## 3. 唤醒词「小伴」

- 结论：**无独立 KWS**。
- 依据：课堂信令在前端 VAD 触发后送 3 秒 16 kHz 单声道 PCM 校验，通过即自动 invite `agent001`（`signaling.py:1044`）。
- 影响：E01「喊一声小伴」验收口径需与组长、成员 2/3 同步改为“直接说话触发”。

## 4. 信令标识结论

- 课堂信令按**设备 UID** 呼叫；`signaling.py` 中 `call_id`、`custom`、`metadata` 均为 0 次，`uid` 77 次。
- 设计文档 70、72 行：设备码登录换取 `device_code → elder/room` 与设备级 token。
- 结论：`call_id` 由 companion 持有；Day03 代理层维护 `device_id → UID` 映射，不向课堂协议塞自定义字段。

## 5. 服务间鉴权事实

- 课堂服务使用**设备级 token**：Redis `kb:token:{device_id}`，原生 TTL；Redis 不可用回退内存。
- 不是 HTTP Bearer。
- 结论：companion 代理层必须补内部鉴权，不能把设备 token 当服务间凭据。

## 6. 端口图

| 组件 | 端口 | 协议 |
| --- | --- | --- |
| FunASR 容器（宿主） | 10096 | `wss`（自签名，探针用 `--insecure`） |
| 信令服务 | 8765 | `wss` |
| 网页后端 | **18765** | `http`（浏览器开这个，不是 8765） |
| Redis | 6379 | token 存储；与 `companion-redis` 冲突时设 `REDIS_PORT=6380` |

## 7. 识别置信度

- 本镜像 `confidence` 恒为 `0.0`（接口文档 218、421 行），不得用于低置信兜底或自动工单。
- 已列入与成员 2 的同步项。

## 8. L3 探针

### 8.1 假服务端回归（已完成）

8 个场景全部符合预期，零 Traceback：

| 场景 | 结果 |
| --- | --- |
| 正常回显 | `PASS 13 ms` |
| 正常 + `--expect-text` | `PASS 12 ms` |
| VAD 两段，第二段命中 | `PASS` |
| 两段都不含关键词 | `FAIL 收到 2 段文本均不含预期…` |
| `wav_name="-"` | `FAIL 丢弃了 1 条…实际值 '-'` |
| 不带 `wav_name` | `PASS` |
| 完全不回包 | `FAIL 1.5 秒内未收到…` |
| 死端口 | `FAIL 连接或读取失败`，无 Traceback |

帧结构断言：初始化帧 10 个字段；收尾帧 `{"is_speaking": false, "is_end": true}`。

### 8.2 真实 FunASR（待现场）

```text
<镜像落地后补 PASS 输出与耗时>
```

预期文本：`欢迎大家来体验达摩院推出的语音识别模型`；探针用 `--expect-text 欢迎大家`。

## 9. 未决与风险

| 项 | 影响 | 下一步 |
| --- | --- | --- |
| FunASR 镜像未落地 | 真实 L3 未跑 | 拉镜像后执行，纳入 Day03 入口 |
| D1 三进程未启动 | 门禁 1 未通过 | 镜像就绪后启动并截图 |
| 课堂工程工作区不干净 | commit 与实际运行不一致 | 记录警告；实际运行版本以本机副本为准 |
| 唤醒词口径变化 | E01 验收争议 | 同步组长与成员 2/3 |
| `confidence=0.0` | 成员 2 低置信逻辑失效 | 书面同步，禁止用于判据 |

## 10. 静态检查覆盖范围

- `ruff check` / `ruff format --check` 覆盖全仓库，包含 `scripts/voice_l3_probe.py`。
- `pyproject.toml` 的 `[tool.mypy] files = ["src/companion"]`，**不覆盖 `scripts/`**；不得表述为“探针通过 mypy”。
- 探针的质量证据是 ruff + 8 场景实跑 + 帧断言；mypy 结论只适用于 `src/companion`（109 files）。

## 11. Day03 继续项（2026-12-09）

| # | 任务 | 命令 / 判据 | 完成标志 |
| --- | --- | --- | --- |
| 1 | 拉取 FunASR 镜像 | `docker pull registry.cn-hangzhou.aliyuncs.com/funasr_repo/funasr:funasr-runtime-sdk-online-cpu-0.1.13` | `docker images` 可见 |
| 2 | 起三个进程 | FunASR 容器（宿主 10096）、信令 8765、网页 18765；Redis 冲突时 `REDIS_PORT=6380` | 三端口可连 |
| 3 | D1 双向呼叫 | 浏览器开 `http://127.0.0.1:18765`，完成一轮双向语音 | 截图 + 记录耗时 |
| 4 | 真实 L3 | `uv run --frozen --extra dev python scripts/voice_l3_probe.py --url wss://127.0.0.1:10096 --insecure --expect-text 欢迎大家` | `PASS` 且文本含预期 |
| 5 | 回填清单 | 镜像 digest、Python 补丁号、CAMPPlus/ten-vad 哈希 | 清单状态改“已实测” |
| 6 | 口径同步 | E01 改为“直接说话触发”；`confidence=0.0` 告知成员 2 | 书面确认 |
| 7 | 门禁 1 取证 | D1 + 真实 L3 + 版本清单 | 本文件第 2、8.2 节补实测值 |

**纪律**：以上任一项未完成时保持“待测”，不得用假端口、假 digest 或假 PASS 关闭门禁。
