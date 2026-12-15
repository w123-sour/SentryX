# Day08 G4 · 成员 3 联调记录

## 2026-12-15 遗留缺口复验

基线为 `dev@c5070fe`，依赖成员 1 的 0015、0016 和成员 2 的 #166。先合入 [F2/F3 健康线程与历史记录兼容](day09-care-health-f2-f3.md)，再合入本次收尾。下文 12 月 14 日的缺口保留作历史对照。

| 编号 | 本次实现与证据 |
| --- | --- |
| E10-C | 平板确认求助按钮使用 `sos-` 事件号。未确认身份时仅记录设备与房间，长者为空，详情固定。设备、房间及楼栋取自会话与服务端绑定。重复提交返回原单，其他楼栋和医生列表看不到无主单。 |
| E10-D | 话语用 `turn_id`，已接听的健康外呼用业务 `call_id`，漏服继续用 `reminder_id`。手工无来源写 NULL，工单回退到 `health_{record_id}`。来源不授予写权限。 |
| E10-D 并发 | 同源请求在 PostgreSQL 事务内串行处理，用行锁协调认领和关闭。重复健康提交返回同一记录，内容冲突返回 409。红色健康告警优先于敏感事件和普通求助。关闭后迟到的红色升级重新进入待处理，保留原关闭回执。 |
| E11 | 护工通过 `GET /api/v1/health-records/pending-review` 查看负责楼栋的待办。仅返回记录、线程、长者、分级、复核状态、时间和关联工单号。护工复核回执也隐藏原始自报值。黄色可以归档或转交医生，红色由医生处理，医生选择跟进时仍留在医生队列。 |

### 浏览器与数据库

Edge 使用临时设备和护工会话连接本地服务及独立 PostgreSQL。手工问卷取消时未发起写入，提交后生成一条记录，专用线程已结束。护工页面可提交黄色复核，列表刷新后仅剩待医生处理的红色事项。

复合话语测试以语音运行时生成的定稿帧模拟平板信令输入，并向测试应用注入对应的来源核验函数。输入“快来帮我，我胸口疼”后，平板显示确认页，确认前未提交健康数据。点确认后，数据库中同一来源仅有一条红色记录和一张版本为 2 的 `health_alert` 工单。未使用实体麦克风或真实夜间调度。外呼使用模拟来电与接听、拒接回执测试来源核验。

### 复现与签收

本轮全量 pytest 802 项通过，覆盖率 92.78%，仅有 Alembic 配置弃用警告。Ruff 检查与格式、mypy、契约快照、平板构建和 6 项 Node 测试通过。平台多绑定回归使用独立测试房间，避免占用已有种子床位。

仅使用已迁移到 0016 的独立测试库。设置 `TEST_DATABASE_URL` 后执行以下命令。

```powershell
.venv/Scripts/python.exe -m pytest -q src/companion/tests/test_care_day08_gaps.py src/companion/tests/test_care_day09_health_sessions.py
.venv/Scripts/python.exe scripts/export_contracts.py --check
```

### #167 接线复验

在 `origin/dev@e3eb009` 对应的代码上运行全量 pytest，810 项通过，覆盖率 92.87%，保留一个 Alembic 配置弃用警告。Ruff 检查和格式覆盖 308 个文件，mypy 检查 215 个源文件，契约快照检查通过。

Care 已接入成员 4 的 `TurnVerifier`。带语音来源的健康写入在取得同源事务锁后核验。设备来自已授权的会话，语音会话号取自服务端当前通道，不能用健康线程号或客户端提供的前缀代替。核对设备绑定版本、定稿文本摘要后，只有 `verify(device_id, turn_id, session_id).writable` 成立才能继续。登记簿不参与长者授权，原有身份和线程归属校验继续生效。

默认重试窗口为单调时钟 600 秒。超过 128 句不再提前淘汰窗口内的定稿摘要。过期、被取消、跨会话、换绑或伪造的来源返回 403，不回退到手工写入。手工无来源仍可按原授权流程提交。健康外呼单独校验当前设备已接听的业务来电号。成员 2 负责对话入口。

复验使用 Edge、应用装配入口、模拟语音定稿帧和独立 PostgreSQL。平板确认后仍只有一条红色记录和一张版本为 2 的工单。运行以下命令复验登记簿和 Care 接口。

```powershell
.venv/Scripts/python.exe -m pytest -q src/companion/tests/test_voice_turn_registry.py src/companion/tests/test_care_day08_gaps.py
```

本次改动涉及 `main.py`、语音运行时、平板、护工看板和 OpenAPI。合入前由成员 1 与相关域负责人共同确认。未变更事件信封、共享 ORM 或迁移。另见 [0015/0016 真库往返记录](day08-care-0015-0016-roundtrip.md)。0014 通话索引名差异待成员 1 处理。演示库重灌并复验前继续保留 `seed-demo-01` 兜底说明。

## 起点与环境

本地分支 `codex/care-day07-g4-e25`，基线 `7e6ce1a`（第四阶段 E25 收尾）。执行期间 GitHub 连接多次中断，恢复后确认 [PR #150](https://github.com/w123-sour/SentryX/pull/150) 已于 2026-12-14 合入，`origin/dev` 前进到 `d8cb651`；本分支已合并最新 `dev`。[PR #154](https://github.com/w123-sour/SentryX/pull/154) 为阶段五草稿 PR，同时带入未随 #150 合入的 E25 收尾提交 `7e6ce1a`。

| 检查 | 本机结果 |
| --- | --- |
| 迁移 | 开发库 `companion` 与独立测试库 `companion_test` 均为 `0014_call_records`，`alembic heads` 单头 |
| 服务 | 本机 8100 以当前代码重启，`CARE_REMINDER_JOB_ENABLED=false`，平板与后台入口均返回 200 |
| 账号 | 设备 `pad_demo_01`、护工 `staff_demo_a`（building_a）、医生 `doctor_demo_a`（绑定 `elder_demo_a`）、对照护工 `staff_demo_b`（building_b）、家属与运营教学账号 |
| 测试库 | `TEST_DATABASE_URL` 指向 `companion_test`，真库用例独立事务建临时教学长者、单人间设备、同楼栋护工与仅绑定该长者的医生 |

## 本阶段改动的规则

| 位置 | 行为 |
| --- | --- |
| [sql_health.py](../../src/companion/care/sql_health.py) | 缺项按 `systolic/diastolic/sleep_hours/mood/chief_complaint` 全量登记；主诉优先判定前先排除“没有胸痛”“无明显的呼吸困难”等否定表达；黄/红记录在同一事务内建一张 `health_alert` 工单，业务事件号 `health_{record_id}` |
| 同上 · 复核 | 黄色 `pending_staff` 只允许负责楼栋的护工首审；红色 `pending_doctor` 只允许绑定医生。同键重放先校验当前资源授权再回放；同键改内容返回 409，办结后同键重试取回原结果 |
| 同上 · 模拟医院 | 仅“红色 + 医生确认”调用；以 `record_id` 为稳定业务事件在回执表占位，重复/并发确认最多一次请求；调用失败回滚复核状态并返回 502，不写成成功 |
| [hospital.py](../../src/companion/care/hospital.py) | 新增模拟医院端口与可计数实现，不连接真实医院 |
| [api.py](../../src/companion/care/api.py) | `HealthRecord` 增加只读派生字段 `order_id`、`hospital_receipt`；`contracts/openapi.json` 同步新增两字段，属附加变更 |
| [doctor.js](../../frontend/web/js/pages/doctor.js) | 列表增加关联工单与模拟医院回执列；提交复核后只在后端返回回执时提示回执号 |
| [staff.js](../../frontend/web/js/pages/staff.js) | 关闭健康告警工单时提示“关闭工单不改变复核状态” |

## 自动化证据

```powershell
.venv/Scripts/python.exe -m pytest -q -rs src/companion/tests/test_care_day08_phase5_postgres.py
.venv/Scripts/python.exe -m pytest -q -rs -k "care or elder_scope or health"
.venv/Scripts/python.exe -m pytest -q src/companion/tests
node --test scripts/test_pad_medication.mjs scripts/test_web_plan_retry.mjs
.venv/Scripts/python.exe scripts/export_contracts.py --check
```

- 新增真库用例 [test_care_day08_phase5_postgres.py](../../src/companion/tests/test_care_day08_phase5_postgres.py) 通过：E15 十组边界、E11 角色/状态/幂等/并发/失败恢复、E10 求助建单与去重。
- Care 与授权范围相关 164 项通过；合并最新 `dev`（`d8cb651`）后全量 Python 700 项收集，运行退出码 0。Ruff、Mypy（196 个源文件）、契约快照检查通过；Node 6 项通过。

### E15 分级边界（实际代码计算，非夹具预设）

| 输入 | 分级 | 待办 | 缺项 | 命中规则 | 工单 |
| --- | --- | --- | --- | --- | --- |
| 159/90，其余齐全 | green | none | 无 | 无 | 0 |
| 160/90 | yellow | pending_staff | 无 | `systolic_160_179` | 1 |
| 179/95 | yellow | pending_staff | 无 | `systolic_160_179` | 1 |
| 180/100 | red | pending_doctor | 无 | `systolic_ge_180` | 1 |
| 无血压，有睡眠/情绪 | undetermined | none | systolic、diastolic、chief_complaint | 无 | 0 |
| 无血压 + 胸痛 | red | pending_doctor | systolic、diastolic、sleep_hours、mood | `red_complaint` | 1 |
| 159/90 + 胸痛 | red | pending_doctor | sleep_hours、mood | `red_complaint` | 1 |
| 159/90 + “没有胸痛” | green | none | 无 | 无 | 0 |
| 160/90 + “没有明显的胸痛” | yellow | pending_staff | 无 | `systolic_160_179` | 1 |
| 159/90 + “没有好转，还是胸痛” | red | pending_doctor | 无 | `red_complaint` | 1 |

HTTP 复验：设备 `pad_demo_01` 提交“没有明显的胸痛”+160 返回 `yellow`、`pending_staff`、工单 `wo_ec18…`，未因关键词误判红色。多传 `grade`/`elder_id` 的请求被 422 拒绝，客户端无法改变分级或冒用身份。

### E11 复核与模拟医院

| 场景 | 结果 |
| --- | --- |
| 医生复核黄色首审 | 403，状态仍 `pending_staff` |
| 跨楼栋护工、未绑定医生、家属、运营复核 | 403，工单、回执、调用次数均无变化 |
| 护工确认红色 | 403，状态仍 `pending_doctor`，模拟医院 0 次 |
| 黄色护工归档 | `resolved`，模拟医院 0 次 |
| 黄色转医生后医生确认 | `resolved`，保留黄色分级，模拟医院 0 次 |
| 红色医生确认 | `resolved`，模拟医院 1 次，回执落回执表 |
| 同键同内容重放 | 返回原结果，仍 1 次 |
| 同键改内容 | 409 `IDEMPOTENCY_CONFLICT`，仍 1 次 |
| 办结后换键 | 409 `STATE_CONFLICT`，仍 1 次 |
| 同线程先后两条记录，旧键重放 | 返回第一条原结果，第二条保持 `pending_doctor` |
| 两个医生并发确认 | 一个成功、一个 409，模拟医院 1 次 |
| 注入医院失败 | 502 `HOSPITAL_UNAVAILABLE`，记录保持 `pending_doctor`；恢复后重试成功且仅 1 次 |
| 撤销医生绑定后按原键重放 | 403，未读到原结果 |
| 缺少 `Idempotency-Key` | 422 `VALIDATION_ERROR`，无写入 |

### E10 通用求助

| 场景 | 结果 |
| --- | --- |
| 同一 `source_event_id` 重复建单 | 返回同一 `order_id`，库中 1 条 |
| 并发两次建单 | 两请求同一 `order_id`，库中 1 条 |
| 未确认身份设备建单 | 403，库中 0 条（见缺口一） |
| 黄/红健康记录建单 | 每条记录 1 张 `health_alert`，楼栋来自设备房间，业务事件号为 `health_{record_id}` |
| 关闭健康工单后复核状态 | 黄色记录仍 `pending_staff`；关闭工单不代替复核 |

## 三端联调

| 入口 | 证据层 | 结果 |
| --- | --- | --- |
| 医生 `/#/doctor/health` | 浏览器 + HTTP + 数据库 | 红色记录 `hr_2653…` 复核确认后，页面提示“复核已记录，模拟医院回执 SIMHOSP-EA93D8B6EB594646”，列表“复核状态”变为已复核，“模拟医院回执”列显示同一回执；复查接口返回 `resolved` 与同一回执，回执表仅一条 `sent` |
| 护工 `/#/staff/orders` | 浏览器 + HTTP + 数据库 | 黄色健康工单可认领并关闭；关闭后健康记录仍 `pending_staff`，证明关闭工单不改变复核。红色工单可查看，护工无复核入口 |
| 平板 `/pad/` | HTTP | 页面与健康弹窗资源 200；本轮没有真实设备与麦克风，未现场提交语音采集 |
| 关闭工单提示 | 静态资源 + 源码 | 服务端下发的 `staff.js` 含提示文案；浏览器会话仍执行缓存中的旧模块，运行时未复现，列入待现场验证 |

## 2026-12-14 当时的缺口与待处理

1. **E10-C 身份未定求助（需迁移，成员 1）**：`work_orders.elder_id` 非空且 `WorkOrderCreatePort` 要求已验证身份，未确认身份按呼叫键当前返回 403。PRD 要求“记录房间与设备、不代填长者身份”，需要把工单长者列改为可空并补设备/房间关联列，再由成员 1 基于最新 `origin/dev` 追加迁移。
2. **E10-D 求助与红色同时命中（需契约，成员 2/4）**：求助工单用对话 `turn_id` 作业务事件，健康记录只有 `thread_id`，两者没有共同事件号，同一事件会落两张单。需要给健康采集请求增加来源事件字段（或由语音侧复用同一事件号）后再验“只建一单”。
3. **E11 护工黄色复核入口（需契约与授权，成员 1）**：健康记录列表仅医生可用；护工没有可见的待复核清单，只有工单。需要新增护工可读的待复核查询（仅返回处理所需字段）并在授权器登记新 operation，不能放宽医生健康历史接口。
4. **契约附加字段签收**：`HealthRecord.order_id`、`hospital_receipt` 与 `contracts/openapi.json` 为附加变更，合入前需成员 1 确认。
5. **现场项**：真实平板语音采集、迟到确认、双人房身份未定、第三端缓存后的提示复现，均未在本轮实测。

## 清理与复现

本轮创建的 3 条健康记录、2 张健康工单、1 条模拟医院回执与 3 个临时会话已从开发库删除；验证期间认领/关闭的工单随记录一并清理。教学用药计划保持 `inactive`，未新增迁移，未连接真实医院或微信。

```powershell
$env:TEST_DATABASE_URL="postgresql+asyncpg://<测试库>"
.venv/Scripts/python.exe -m pytest -q -rs src/companion/tests/test_care_day08_phase5_postgres.py
.venv/Scripts/python.exe -m pytest -q -rs -k "care or elder_scope or health"
node --test scripts/test_pad_medication.mjs scripts/test_web_plan_retry.mjs
.venv/Scripts/python.exe scripts/export_contracts.py --check
```
