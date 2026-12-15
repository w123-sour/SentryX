# 成员 3｜Day09 第五阶段 · Care G4 签收记录

2026-12-15，基线 `4de1740` 加本地工作区。成员 3 已完成本地材料与专项回归，团队签收待确认。本次仅更新文档，未改变运行开关、调度时序或数据库结构。

## 5.1 人工确认与证据

[SECURITY.md 第四之四节](../../SECURITY.md) 列出自动建单与人工处理的边界。复核时按[验收矩阵](../acceptance/day09-care-g4.md)定位业务场景，按[测试索引](../evidence/day09-care-g4/phase4-test-index.json)定位测试函数。对账使用教学数据，分享时遮盖设备、住户、房间、凭据与语音原文。

| 场景 | 复核时应看到的结果 | 证据 |
|---|---|---|
| E06–E09 | 自述和人工核验分开。拒绝与超时竞争只生成一单，认领唯一，迟到确认不自动关闭 | [数据库时序与权限](../../src/companion/tests/test_care_day07_phase3_postgres.py)、[M-08 复测](../evidence/day09-care-g4/m08-deadline-priority.json) |
| E10、E11、E15 | 纯求助不发医院请求。黄色转医生仍保留黄色。红色在绑定医生确认前无模拟医院请求，确认重放只产生一份有效回执 | [健康复核测试](../../src/companion/tests/test_care_day08_phase5_postgres.py)、[页面检查](../../scripts/care_phase4_browser.cjs) |
| E24 | 提交前不可用和回执丢失均先显示 UX-08。同源恢复取得原单或补建成功后才显示 UX-09。重启后无原单且丢失证明则停止 | [恢复记录](../evidence/day09-care-g4/e24-durable-recovery.json)、[独立进程测试](../../src/companion/tests/test_care_day09_durable_recovery.py) |
| E25 | 变更申请、医生决定与版本对应，拒绝不生效，批准重放不重复生效，历史快照不变 | [计划审批测试](../../src/companion/tests/test_care_day07_phase4_postgres.py) |
| E26 工单 | 协议调用号用于审计，业务来源用于幂等。跨身份拒绝，超时不伪造成功 | [历史 MCP 联调](../evidence/day09-care-g4/e26-mcp-work-order.json)、[本轮浏览器与数据库断言](../../scripts/care_phase4_browser.py) |

第四阶段全量 Python 906 项、前端 11 项通过。第五阶段在本机独立 PostgreSQL 库追加专项复验，95 项通过，811 项未选中，耗时 11.39 秒。两轮测试有重叠。已配置迁移完成的本机 `TEST_DATABASE_URL` 后，在仓库根目录复跑。

```powershell
$temp = ".cache/phase5-$([guid]::NewGuid().ToString('N'))"
.venv/Scripts/python.exe -m pytest -ra --tb=short --basetemp=$temp -k "e08 or e09 or e25 or test_care_day08_health_help_and_review or test_care_day09_durable_recovery or test_care_day09_recovery or test_mcp_care_tool or test_care_day09_mcp"
```

## 5.2 M-08 双口径复核

成员 3 采用 [Day07](../acceptance/day07-care-g3.md#L129) 的 50 毫秒工程容差。等待期满转单须在 T+900 秒至 T+900.050 秒之间，含两端。严格 PRD 结果另列。该判定限于应用创建工单时刻，未测量护工看板可见时间。两轮均一单，分别超出 33.405 和 8.687 毫秒，工程通过、严格超限。以下命令从两份原始记录重新计算，不修改证据。

```powershell
@'
from datetime import datetime, timedelta
from pathlib import Path
import json

root = Path("docs/evidence/day09-care-g4")
deadline = timedelta(minutes=15)
for name in ("m08-phase4-wall-clock.json", "m08-deadline-priority.json"):
    row = json.loads((root / name).read_text(encoding="utf-8"))
    start = datetime.fromisoformat(row["scheduled_at"])
    elapsed = datetime.fromisoformat(row["created_at"]) - start
    assert elapsed.total_seconds() == row["elapsed_seconds"]
    assert row["within_limit"] == (elapsed <= deadline)
    assert row["early"] == (elapsed < deadline)
    assert row["orders"] == 1 and len(row["calls"]) == 3
    print(name, elapsed, "strict", elapsed == deadline)
    assert deadline <= elapsed <= deadline + timedelta(milliseconds=50)
'@ | .venv/Scripts/python.exe -
```

## 5.3 合入与现场签收

| 状态 | 责任人 | 签收内容 |
|---|---|---|
| 本地已完成 | 成员 3 | 人工确认材料、十项证据、两轮计时复核、专项回归 |
| 待确认 | 成员 1 | 是否同意 Day09 沿用 Day07 的 50 毫秒工程判定，保留严格结果 |
| 待共同复核 | 成员 1 和受影响域负责人 | 核对 SECURITY.md、应用生命周期、会话指纹与查询权限、OpenAPI 快照。确认默认开关关闭，原会话以外无恢复状态泄露，未增加迁移 |
| 待现场验证 | 成员 3、4 | 实体平板和真实麦克风验证含糊语音零写入、故障先提示失败、同源恢复成功后才反馈、换人后不播报原结果。单列看板可见时间 |
| 待跨域汇总 | 成员 2、5 | E26 天气与模拟微信证据由对应负责人签收。此处仅验工单 |

现场补录设备类型、构建提交、日期、场景、预期与实测、脱敏证据路径和确认人。成员 1 与相关负责人确认前保持待签收。

## 5.4 给成员 1 的确认稿

> Day09 Care 已补齐 SECURITY.md 人工确认说明和 G4 本地证据。M-08 两轮从计划到工单创建分别为 900.033405 秒和 900.008687 秒，各生成一单，无提前转单。请确认本轮是否沿用 Day07 的 50 毫秒工程容差，同时保留 PRD 严格超限记录。请一并复核入口装配、恢复查询权限和 OpenAPI 变更。实体平板与麦克风仍待现场验证。
