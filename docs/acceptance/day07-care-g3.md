# Day07 G3 · 成员 3 联调记录

## 阶段一 · 2026-12-13

基线为 `dev@03e571b`，包含 #127 契约、#129 Care 快照和 #130 平板消费。此处记录 FR-03 的联调前置检查，E06–E09 和 E25 尚未完成现场验收。

| 检查 | 本机结果 |
| --- | --- |
| 数据库与缓存 | PostgreSQL 开发库和独立测试库迁移均到 0013，Redis 返回 PONG |
| 开发库教学绑定 | 单人间教学设备绑定目标长者，长者、房间、设备均启用，有医生负责该长者且有护工覆盖该楼栋 |
| 调度 | 当前配置为数据库模式，提醒任务启用，扫描间隔 30 秒。测试直接调用调度轮次，未测量常驻任务的实际延迟 |
| 语音 | FunASR 10096 使用仓库教学样本，默认 3 秒等待超时，延长到 20 秒后收到定稿，探针报告 6764 ms。独立信令 8765、声纹 8766 补启后，companion 的 `/health/voice` 和声纹 `/health` 均返回 ok |
| 平板 | 旧构建缺少 call-log.js。执行 `scripts/build_pad.py` 后，8000 端口通过 HTTPS 返回 main.js 和 call-log.js，均为 200 且包含 planFromCall |

## 自动化证据与复现

使用 Python 3.12、已迁移的独立 PostgreSQL 测试库和项目开发依赖。将 `TEST_DATABASE_URL` 指向测试库，避免指向业务库。

```powershell
.venv/Scripts/python.exe -m pytest -q src/companion/tests/test_care_day07_integration.py
.venv/Scripts/python.exe -m pytest -q -k "care or elder_scope"
```

本次 Care 与授权范围回归 142 项通过。新增用例使用独立事务创建临时教学长者、单人间设备、护工和医生绑定，结束时回滚。医生角色通过 SqlPlans 创建 08:00、20:00 教学计划。假时钟在上海时间 07:59:59 扫描零来电，08:00 连续扫描两次仅形成一个待确认实例和一次投递。校验设备、提醒 ID、计划快照、Outbox 事件及发布标记。

测试在信令发送边界截获事件并模拟成功回执。另用 Node 24 将这条序列化事件交给 #130 的 planFromCall，三字段一致，只有提醒 ID 的旧事件返回 null。未向真实设备推送，未验证设备接听、按钮提交或口头确认。

## 阶段一复验 · 2026-12-14

本地 `dev`、`origin/dev` 和 `codex/care-day07-g3-integration` 均为 `9d62e1d`，已包含 #132 日报事实和 #133 来电验收。上方 142 项是 12 月 13 日的历史结果。

- PostgreSQL 两库均为 0013。开发库的单人间教学设备、长者、房间均启用，医生及同楼栋护工绑定有效。测试库同名教学房间处于停用状态，集成用例另建回滚数据。Redis 返回 PONG。
- FunASR 教学样本探针使用 20 秒等待上限，收到定稿，耗时 6017 ms。此值不用于判定唤醒至开口的 P95。
- 信令和声纹就绪后从当前分支启动 companion，仅监听本机 HTTPS。语音、声纹健康检查均为 ok。后台和单人间平板入口返回 200。实际提供的 main.js、call-log.js 与源码逐字节一致。数据库提醒调度已配置开启，扫描间隔 30 秒。
- 隔离 PostgreSQL 上执行 `python -m pytest -p no:cacheprovider -o addopts='' -q -k "care or elder_scope"`，146 项通过，494 项未选中。G3 集成测试文件通过 Ruff 与 Mypy。

## 复用成员 4 的来电证据

依据 [Day06 来电六样例验收](day06-voice-call.md)（#133，2026-12-13，取证提交 `d1fdadd`），以下 6 项由成员 4 在真实服务和模拟平板 WS 客户端上验证。本次核对原记录，未重跑这六项。

| 样例 | 已证实的行为 |
| --- | --- |
| `call_offline` | 投递保留 pending，提醒仍等待，未记拒服 |
| `call_decline` | 计划快照匹配，拒接已落库，没有立即转单 |
| `call_expired` | 过期来电未迟到上屏，未误记拒接 |
| `call_replay_terminal` | 接听回执已落库，重连未重响，只有一条 Outbox 记录 |
| `call_replay_ringing` | 响铃中重连沿用原 call_id |
| `call_three_attempts` | 同一提醒有三个不同 call_id，T+15 仅一张漏服工单，状态为 escalated |

## 阶段二 E06 · 2026-12-14

基于 `9d62e1d` 的本地 G3 改动。首次来电没有持久化会话，隔离数据库复现 403。调度器按设备绑定建立来电会话后，同一用例通过。

| 验证层 | 结果与边界 |
| --- | --- |
| PostgreSQL + ASGI HTTP | 医生建计划，假时钟调度。未登记、错误或结束的会话及通用身份被拒。本人确认 200，同键重放一份回执，改载荷 409。T+5、T+10 无重拨，T+15 无工单。家属日报仅一条“长者自述已服” |
| 前端 | 4 项通过，覆盖语义、归属、按钮与语音互斥、网络重试、空定稿和上下文切换 |
| 本机无头 Edge | 两次独立事务使用真实登录、平板页面、HTTP、数据库，模拟 WS 来电和唤醒、ASR 帧。按钮与“我已经吃了。”各提交一次并返回 200。临时转写后空定稿、含糊回答均未提交。两轮分别核对停止重试和家属摘要，结束回滚 |
| 本机服务 | 重新构建平板并启动当前代码，8000 返回的 main.js、voice.js、api.js 和 medication.js 与源码一致，语音及声纹健康检查正常 |

设置隔离库 TEST_DATABASE_URL 后执行 `python -m pytest -q src/companion/tests/test_care_day07_integration.py` 和 `node --test scripts/test_pad_medication.mjs`。全量 Python 回归 640 项通过，覆盖率 92.79%，一条 Alembic 配置弃用警告。Ruff、Mypy、契约快照检查通过。

## 下一轮联调

E06 现场仍需用单人间教学设备接收真实来电，唤醒后由真人通过麦克风回答。核对转写、确认、实际时间窗口及家属 H5，模拟帧不计入真实口头确认率。双人间另验身份未定或错人时隐藏药名且无确认写入。测试后停用教学计划。

E07 仍需补“还没吃”和重启不顺延。E08、E09、E25 继续验证明确拒服、实际看板并发认领和关闭、迟到确认及用药审批。记录候选提交、脱敏标识与时间，区分模拟时钟和正常时限。
