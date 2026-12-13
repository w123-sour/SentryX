# Day06 来电六样例联调验收（成员 4）

- 提交号：`d1fdaddfcbccf5660de2c80bc31dd9114522ab46e61645988b881b6aa6a4adcc`
- 设备：`pad_demo_01`（单人间演示设备，绑定 elder_demo_a）
- 环境：companion db 形态 + 8765 信令 + 8766 声纹 + FunASR 容器 + PostgreSQL/Redis
- 生成时间：2026-12-13T22:17:25+08:00

## 方法

- 平板侧用 WS 客户端模拟（与真实平板同协议：device 登录 cookie + /ws/signaling），
  收发 call.requested.v1 / call.response.v1 真实契约帧；
- 数据库断言走 docker exec psql（reminder_instances / reminder_call_attempts /
  care_call_outbox / work_orders）；
- call_three_attempts 在数据库层取样：离线时调度照常按 T/T+5/T+10 预留尝试，
  push 失败留 pending，T+15 转单；三项断言不依赖平板在线；
- 平板 JS 幂等（call-log.js）与计划快照消费（planFromCall）另有 Node 单测
  15/15 与 9/9 覆盖，本验收聚焦服务端全链路。

## 结果

| 样例 | 结果 | 时间 |
| --- | --- | --- |
| call_offline | 通过 | 2026-12-13T22:01:30+08:00 |
| call_decline | 通过 | 2026-12-13T21:56:37+08:00 |
| call_expired | 通过 | 2026-12-13T22:07:50+08:00 |
| call_replay_terminal | 通过 | 2026-12-13T22:00:13+08:00 |
| call_replay_ringing | 通过 | 2026-12-13T21:57:35+08:00 |
| call_three_attempts | 通过 | 2026-12-13T22:17:22+08:00 |

### call_offline

- outbox pending=1（下轮重发）
- reminder state=waiting（宽限不顺延）
- 无 refused：last_outcome=
- 工单数=0

### call_decline

- 收到来电 call_id=7300d98bccf54d6c8c8570c6c4941174
- G1 快照：plan_id 匹配=True label=六样例-拒接 times=['21:56']
- 投递回执 declined=True；last_outcome=（非 refused）
- 未立即建单：orders=0

### call_expired

- 过期 call_id=38edd41485564b1eb5ddfef208575045 迟到上屏 0 条（期望 0）
- 同期收到后续重试来电 0 条（新 call_id，属正常重试阶梯）
- 无 declined=True

### call_replay_terminal

- accepted 回执落库=True
- 重连后未重响：收到 0 条来电
- 台账一条：outbox=1

### call_replay_ringing

- 首次来电 call_id=2fadd65364084e7795fdacba21a0d768
- 断线重连后回放 call_id=2fadd65364084e7795fdacba21a0d768
- call_id 不变=True

### call_three_attempts

- 尝试行数=3（期望 3），call_id 去重=3
- reference_id 唯一=3362632400904f309805625aeef78b38
- 工单数=1（期望 1），type=missed_dose
- reminder state=escalated（期望 escalated）

## 结论

六样例全部通过。
证据只含演示设备/计划/提醒 ID 与时间戳，不含长者姓名与房间号。
