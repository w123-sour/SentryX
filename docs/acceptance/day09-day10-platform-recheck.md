# D9 / D10 平台复核留痕（成员 1）

> 基线 `3708255`（dev，2026-12-15 拉取）。本文只记**实测结论**，过程追溯与历史台账不重复。
> 环境：Python 3.13 + uv venv（pytest 9.2.0 / ruff 0.17.6 / mypy 2.4.1 / alembic 1.20.1）、
> Docker Compose v5.7.1、本机 PostgreSQL 5432 可达。

## D9 · 迁移与配置复核

| 复核项 | 结论 | 证据 |
| --- | --- | --- |
| `alembic check` 无漂移 | ✅ 通过 | `No new upgrade operations detected`，退出码 0。0014 四索引名与 ORM 的不一致**已由 PR #171（`a6e8305`，2026-12-15）修复**——`domain/models.py:792-795` 已是显式 `Index("ix_call_records_room/elder/staff/building", ...)`，与 0014 迁移同名。成员3 `day08-care-0015-0016-roundtrip.md` 里"给成员一的复核项"据此关闭 |
| 迁移链单头 | ✅ | `alembic heads` → `0016_health_records_source_event (head)`，单一 head |
| dev 库当前版本 | ✅ | `alembic current` = `0016`（head） |
| 空库 `upgrade head` | ✅ | 独立临时库 `member01_verify_tmp` 从空库跑 `0001→0016` 全链成功，current=0016 |
| `0006↔0007` 回退往返 | ✅ | 同库 `head→0007→head`：`downgrade 0007` 到 `0007_platform_room_status`，再 `upgrade head` 回 0016，全程无错 |
| `0004` downgrade 守卫（真库实测） | ✅ | 回退到 0004 后插入 1 条 `devices.room_id IS NULL` 的行，`downgrade 0003` 被守卫拦下并抛 `RuntimeError: downgrade blocked: devices.room_id has 1 NULL rows; clean or backfill before reverting 0004`；回退后 `current` 仍停在 0004，未被破坏。另 `test_downgrade_guard_0004.py` 6/6 通过（假 conn 覆盖四列） |
| compose 全流程 | ✅（配置层） | `docker compose config -q` 退出码 0。容器级端到端演练未在本机起全栈，登记为"配置校验通过、运行态未演练" |
| `SECURITY.md` 逐条回写 | ✅ 已核对 | 第五节未闭合项 1/3 仍如实登记（E13 跨进程多实例、跨设备 HTTPS），第 2/4 项标已闭合且证据完整；本次无新增代码缺陷，无需改写未闭合口径 |

临时库 `member01_verify_tmp` 已在复核结束后删除；全程未改动 dev 库 `companion`。

## D10 · 冻结候选最终检查

| 检查项 | 结论 | 证据 |
| --- | --- | --- |
| `pytest` 全量 | ✅ | `uv run pytest -q` 退出码 0，**745 passed / 114 skipped / 0 failed**（按进度行精确计数，与基线一致）；1 warning 为 alembic `path_separator` 弃用提示，非功能问题 |
| `ruff check .` | ✅ | `All checks passed!` |
| `mypy` | ✅ | `Success: no issues found in 226 source files` |
| 覆盖率门禁 | ✅ 已统一为 70 | `ci.yml:105` 为 `--cov-fail-under=70`；`README.md:64` 原写 `50` 属真实配置漂移，已改为 `70`，两处口径一致 |
| 契约快照 | ✅ | `python scripts/export_contracts.py --check` 退出码 0 |
| E01–E27 证据勾对 | ⏸ | 逐条证据链由各域验收文档承载（`docs/acceptance/*.md`），本次未重新逐条勾对，登记为待答辩前统一核对 |

## 本次同时落地（P2-2 / P2-3）

- **P2-2**：`api/v1/` 与 `rtc/` 加 DEPRECATED 包级/模块级标记，注明"历史回归测试基座、生产不挂载、勿新增业务"。原因：生产各域 `api.py` 已自带 `/api/v1` 前缀，legacy router 若挂进 `main.py` 会路由冲突，故"接进生产"不可行，按既定方案"加废弃标记"处理。未删代码、未改路由、未动 `peer.py` 的 `elder_id` 日志（N-7 不在本次范围）。
- **P2-3**：`README.md` 新增"配置档位"一节，逐项列出 dev 默认值、生产须覆盖项、以及五个外部适配器的 real 分支接线状态（`tts`/`embedding` 已接线，`notification`/`asr`/`his`/`media` 未接线）。未改 `config.py` 默认值。

改动文件：`README.md`、`src/companion/api/v1/__init__.py`、`src/companion/api/v1/router.py`、`src/companion/rtc/__init__.py`、`src/companion/rtc/peer.py`、`src/companion/rtc/signaling.py`。
