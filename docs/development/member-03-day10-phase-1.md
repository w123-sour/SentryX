# 成员 3｜Day10 第一阶段 · G5 集成基线工作计划（执行记录）

2026-12-16 · Care · P0 · **本地基线通过；远端 CI 与真机联调待补**

**阶段结论**　候选 `fd7edab` 在独立测试库完成静态门禁、迁移 0017、专项 317 项、Node 17 项与全量 974 项（覆盖率 93.37%），用药、工单、健康复核与权限未出现失败或漏跑。本阶段未修改业务代码，只交付基线与记录；远端 CI 需 PR 创建后补，真机与语音现场联调留第四阶段。

本阶段要回答一个问题：同一份候选代码能否在独立测试库上稳定运行用药、工单及健康复核流程？依据[交付计划](../delivery-plan.md)和[成员 3 手册](member-03-care.md)，Day10 只合入阻塞验收的修复。第二阶段开始前交付候选提交号、迁移版本、测试结果和遗留风险。

## 1. 预检与实测记录

| 项目 | 实测结果 | 说明 |
|---|---|---|
| 远端基线 | `fd7edab2e61707b308d49b5eefc96d5d1bab27e5c136621339d7ca9d6568c55b` | 含 #188 `92f6058`、#189 `f75d4e3`、#190 `f17a29f`、#191 `362315d`、#192 `fd7edab`；本次 `git fetch` 网络超时，但本地 `origin/dev` 与该 SHA 一致 |
| 分支与工作树 | `codex/care-day10-g5`，独立工作树（本机临时目录） | 从候选提交直接创建，不带 Day09 分支提交；主工作区未重置 |
| 主工作区状态 | 仍在 `codex/care-day09-recovery@8ca2fb0` | `contracts/events.json` 只有换行差异（工作区 CRLF、索引 LF），未提交 |
| 工具 | Python 3.12.8（uv 环境）、uv 0.12.17、Node 24.21.0、Docker 29.9.3 | 系统 Python 3.14.6 未参与；依赖按锁文件同步 |
| 数据库 | PostgreSQL 16.16（pgvector）、Redis PONG | `companion_test` 由 0016 升级到 0017；开发库 `companion` 保持 0014，未改动 |
| 迁移 | 唯一 head `0017_voiceprint_consent_operator_role` | 0017 只重建声纹同意审计的 `actor_role` CHECK，未触碰 Care 表与权限 |
| 执行时间 | 2026-12-16 15:50（Asia/Shanghai） | 本地结果；远端 CI 结果待 PR 后补 |

## 2. 执行记录

### A. 固定候选提交

工作树从候选 SHA 创建后，逐项执行计划命令：

| 命令 | 结果 |
|---|---|
| `uv sync --extra dev --locked` | 通过，依赖按锁文件安装 |
| `uv run --locked --extra dev ruff check .` | 通过（All checks passed） |
| `uv run --locked --extra dev ruff format --check .` | 通过（348 files already formatted） |
| `uv run --locked --extra dev mypy` | 通过（239 source files，无问题） |
| `uv run --locked --extra dev python scripts/export_contracts.py --check` | 通过，快照未重导出 |
| `uv run --locked --extra dev alembic heads` | 单 head `0017_voiceprint_consent_operator_role` |
| `uv run --locked --extra dev alembic upgrade head --sql` | 生成离线 SQL 通过（exit 0） |

### B. 基础服务与迁移核对

- Docker Desktop 引擎起初未运行：`com.docker.service` 无法直接启动，改为启动 Docker Desktop 进程后引擎就绪（29.9.3）。
- `companion-pg`、`companion-redis` 健康；`pg_isready` 接受连接、`redis-cli ping` 返回 `PONG`。funasr 与语音链路留第四阶段现场联调。
- 独立子进程把 `DATABASE_URL` 指向 `companion_test` 后执行 `alembic upgrade head`：`0016 → 0017` 成功；`alembic current` 为 0017（head）；库内 `SELECT current_database(), version_num` 核对为 `companion_test | 0017`。
- 未新增 revision，未出现双 head；开发库未被迁移。

### C. 验证结果

专项（`-k "test_care or test_human_call_day07 or test_migration_contract or test_mcp_care_tool or test_dialogue_s2_tools or test_voice_reply_gate"`，`TEST_DATABASE_URL` 与 `DATABASE_URL` 均指向 `companion_test`）：

| 项目 | 结果 |
|---|---|
| 专项 pytest | **317 passed**，0 failed，0 skipped，657 deselected（36.80s） |
| Node 平板回归 | **17 passed**（`test_pad_medication.mjs`、`test_pad_bargein.mjs`、`test_web_plan_retry.mjs`） |
| 全量 pytest | **974 passed**，0 failed，0 skipped，覆盖率 **93.37%**（门槛 70%），1 条既有警告，159.68s，exit 0 |

跨域变更核对：

| 优先检查 | 结果 | 依据 |
|---|---|---|
| #188 工单恢复与会话权限 | 通过 | `test_care_day09_recovery.py`、`test_care_day09_recovery_postgres.py`、`test_care_day09_durable_recovery.py`、`test_mcp_care_tool.py` 全绿；回执丢失同源唯一、撤权与证明失效不补写由既有用例覆盖 |
| #189 用药读取 | 通过 | `test_dialogue_s2_tools.py` 中本人范围读取与工具循环用例通过 |
| #190 真人通话兜底 | 通过 | `test_human_call_day07.py` 全绿；忙线/无人接听按通话来源建单，重复结束不重复建单 |
| #191 语音改动 | 通过 | `test_voice_reply_gate.py`、`test_reply_gate_memory.py` 通过；partial 不写入、打断未播部分不入记忆 |
| #192 迁移与角色 | 通过 | `test_migration_contract.py` 真库 CHECK 断言通过；声纹同意与运营角色用例通过，Care 计划审批与医生复核权限未变化 |

环境前置与首次失败说明（均非候选代码缺陷，已排除后重跑通过）：

1. 首次专项有 1 项失败（`test_database_voiceprint_consent_role_check_allows_operator`）：`db_engine` 走 `get_settings()` 的 `DATABASE_URL`，当时仍指向开发库 0014。按计划把 `DATABASE_URL` 与 `TEST_DATABASE_URL` 一并指向 `companion_test` 后通过。
2. 独立工作树初始没有 `.cache`，pytest `--basetemp=".cache/..."` 只建末级目录、不建父目录，导致 22 项 `tmp_path` setup 报 `FileNotFoundError`。先创建 `.cache` 后重跑，全量 974 项通过。

## 3. 第一阶段交付与放行

| 放行条件 | 结果 |
|---|---|
| 候选 SHA、迁移版本与工具版本 | `fd7edab`；`0017_voiceprint_consent_operator_role`（单 head）；Python 3.12.8 / uv 0.12.17 / Node 24.21.0 / Docker 29.9.3 |
| 静态检查与契约一致 | Ruff、格式、Mypy、`export_contracts.py --check` 全部通过 |
| 迁移单 head 且真库到位 | 测试库 `companion_test` 已到 0017；开发库保持 0014 |
| 全量覆盖率 ≥ 70% | 93.37% |
| 核心流程与权限无失败或漏跑 | 专项与全量 0 failed / 0 skipped |
| 远端 CI | **待补**：本地无 `gh` CLI 与令牌，推送后由 PR 触发，链接补记在交付说明 |
| 第二阶段用药实测 | **可进入**：待成员 1 指定 G5 候选并创建 PR 后，按正常时钟周期执行 M-08 三次投递与看板核对，加速演示单列 |

遗留风险与跟踪：

- 远端 CI 未运行，本地结果不能替代远端门禁；候选变化时需重跑迁移与受影响用例。
- 平板与麦克风、发声现场验证未做，需与成员 4 约定时间；语音服务（funasr 等）未在本阶段启动。
- [Day09 交接](member-03-day09-phase-5.md)两项继续跟踪：50 毫秒工程容差由成员 1 确认并并列 PRD 严格结果；实体设备验证与成员 4 排期。
- Docker Desktop 在本机需人工拉起（服务无法直接启动），后续阶段开工前先确认引擎与容器状态。
