# 成员 3｜Day10 第五阶段 · G5 收尾与交接

2026-12-16 · 分支 `codex/care-day10-g5` · 业务候选 `fd7edab`

**本地工作已完成。** [最终报告](../acceptance/day10-care-g5.md)按 Day01–Day10 逐项核验，列出状态流转、验收证据和待签收项。第五阶段没有改动生产代码、契约、迁移和开关。

## 五阶段交付索引

| 阶段 | 执行记录 | 复核结果 |
|---|---|---|
| 1 | [版本和环境](member-03-day10-phase-1.md) | 同步 origin/dev 后业务候选未变化。单头迁移 0017 |
| 2 | [用药与漏服](member-03-day10-phase-2.md) | E06–E09 有本地证据。双分支补验与正常时钟分开，M-08 严格超限 |
| 3 | [护工、健康和审批](member-03-day10-phase-3.md) | E08–E11、E15、E25 的本地验证完成。已校正分级样本和回执用例引用 |
| 4 | [设备和故障联调](member-03-day10-phase-4.md) | E24、E26 工单本地验证通过。语音探针和浏览器分段验收，实体平板未验 |
| 5 | [本轮数字及审计](../evidence/day10-care-g5/g5-final.json) | 独立空库回归 974 项通过，Node 17 项通过。已核实模拟医院确认重放返回原回执 |

## 最终复跑

在候选根目录使用已锁定的开发环境。先准备一次性本机 PostgreSQL 空库，让当前进程 DATABASE_URL 和 TEST_DATABASE_URL 指向同一空库。平台用例会清理表数据，不得在开发库、共享演示库或需要保留的数据上执行。以下按顺序检查每步退出码。

```powershell
if (-not $env:TEST_DATABASE_URL -or $env:DATABASE_URL -ne $env:TEST_DATABASE_URL) { throw "请核对专用测试库" }
New-Item -ItemType Directory -Force .cache | Out-Null
$run = [guid]::NewGuid().ToString('N')
.venv/Scripts/ruff.exe check .
.venv/Scripts/ruff.exe format --check .
.venv/Scripts/python.exe -m mypy
.venv/Scripts/python.exe scripts/export_contracts.py --check
.venv/Scripts/python.exe -m alembic heads
.venv/Scripts/python.exe -m alembic upgrade head --sql > $null
.venv/Scripts/python.exe -m alembic upgrade head
.venv/Scripts/python.exe -m alembic current
.venv/Scripts/python.exe -m pytest -ra --tb=short --basetemp=".cache/g5-final-$run" --cov=companion --cov-fail-under=70 --cov-report=term
.venv/Scripts/python.exe -m coverage report --omit="*/tests/*" --precision=2
.venv/Scripts/python.exe -m coverage report --include="*/companion/care/*" --precision=2
node --test scripts/test_pad_medication.mjs scripts/test_pad_bargein.mjs scripts/test_web_plan_retry.mjs
```

浏览器脚本另用本机 companion_test 回滚事务，步骤见[第四阶段](member-03-day10-phase-4.md)。先由绑定医生在页面确认，随后按原身份、原幂等键、原载荷重放一次。比较模拟回执并仅输出摘要。页面用例使用合成定稿和模拟播报完成事件。

## 签收顺序

1. 成员 1 核对 PR 检查及最终候选，记录 M-08 书面裁决。未确认前保留严格超限。
2. 成员 3、4 按第四阶段清单补现场验证。独立信令转写成功不能替代指定平板整链路。
3. 成员 2、5 在团队 G5 报告补充天气与模拟微信 MCP 证据。成员 3 提供工单审计，不代签其他域。
