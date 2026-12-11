# Day06 · 用药提醒调度与来电回执生产闭环（成员 1）

> 基线：`origin/dev` @ `1f8d824` 之后
> 范围：只补"装配"与"回执消费"，不动 care 域仓储实现，不加迁移
> 关联缺口：Day05 核对里的 ⓪′（job 未装配）；另发现并闭合文档未记的 U5 回执断点

## 一、改了什么

| 落点 | 之前 | 之后 |
|---|---|---|
| `main.py` 生产装配 | `create_app()` 未传 `care_reminder_job` → 后台永不启动 | 传 `_build_care_reminder_job`，仅 `PLATFORM_STORE=db` 且 `CARE_REMINDER_JOB_ENABLED=true` 时启用 |
| `platform/db_store.py` + `store.py` + `repository.py` | 只有 `building_of_elder`，无 eld→device 解析 | 新增 `device_of_elder`：只认 `status=active`；多台绑定返回 None 走到期转单 |
| `care/signaling_publisher.py`（新增） | 只有 `CallPublisher` 协议 + 测试 Fake | `SignalingCallPublisher` 薄封装 `SpeechRuntime.push_event`；推不出去抛 `DeviceOffline`；`OfflineCallPublisher` 供语音关闭时使用 |
| `main.py` `SpeechRuntime(...)` | 未注入 `on_call_response` | 注入 `_on_call_response`（仅 db 形态）；`call.response.v1` → `_delivery_from_response` → `consume_call_delivery` |
| `config.py` / `.env.example` | 无 | `care_reminder_job_enabled`（默认 true）、`care_reminder_poll_seconds`（默认 30） |

## 二、为什么这几处非得这么写

1. **publisher 失败必须抛**：`care_call_outbox` 的 pending 行与 `call.requested.v1` 同事务落库（`sql_reminders.py:102`）。抛异常后下一轮 `dispatch_reminder` 取回原事件重发；静默成功会让 `mark_published` 落不下去，调度侧再分不清"没发"和"发过了"。
2. **判断放在模块级而不是 lifespan**：lifespan 的 `if app.state.care_reminder_job is not None` 对测试同样生效，`test_care_day05_postgres.py:518/626` 注入 job 时 store 未必是 `db`；把 `platform_store` 判断塞进 lifespan 会把这些真库用例打回去。
3. **多台设备不猜**：`device_bindings` 只有 `(room_id, bed_no)` 唯一约束，没有 `elder_id` 唯一约束，换平板未解绑会留两条。按版本号取一台可能长期推给已收起的旧平板，长者静默漏服；返回 None 则走到期转单，让人去现场查。
4. **回执落库自己记日志**：`voice/runtime.py:638` 用 `suppress(Exception)` 包住钩子，若这里不 try/except + `LOG.exception`，PG 抖动导致的回执丢失将完全无痕。

## 三、测试与验证

| 文件 | 覆盖 |
|---|---|
| `test_platform_real.py::test_device_of_elder_*` | memory/sql 双夹具：命中、停用设备跳过、无绑定 None、多台歧义 None |
| `test_care_signaling_publisher.py` | 转发契约原文、离线抛 `DeviceOffline`、离线桩必抛 |
| `test_care_reminder_job_wiring.py` | 仓储与 outbox 同一实例、周期取自配置且 `call_validity=5min`、publisher 随语音开关切换、未装任务时不起 `care-reminders` |
| `test_care_u5_receipt_closed_loop.py` | 回执字段原样搬迁、declined 不误判为 accepted、钩子确实交给 care 仓储、畸形事件不炸不写库 |
| 真库启动验证 | `PLATFORM_STORE=db` 起 lifespan：`care-reminders` 存在，退出后消失 |

回归：全量 `pytest` 通过（含 `TEST_DATABASE_URL` 指向 `companion_test`）；`ruff check` / `ruff format --check` / `mypy` 全绿。

## 四、未闭合（如实登记）

1. **真机平板全链路未实测**：响铃、接听、拒接需成员 4 的设备窗口；本轮只验证到"任务起停 + 回执映射 + 真库落库语义"。
2. **`call.response` 的 `trace_id` 与调度侧不关联**：平板用本地随机 `trace_id`（`main.js:434`），care 侧靠 `event_id` 判重放、`call_id` 定位尝试行，功能不受影响，但跨侧链路追踪断一截。要打通需在 `call.requested.v1` 里下发 `trace_id` 并让平板回填。
3. **语音关闭时的语义**：`_speech is None` → `OfflineCallPublisher` 必抛 → 到 `escalation_deadline` 照常转单。这是有意为之（提醒发不出去必须留痕）；本地真库调试嫌吵可设 `CARE_REMINDER_JOB_ENABLED=false`。
