# 声纹向量 Redis 持久化（B 方案裁决与验收，2026-12-15）

面向：成员 1/2/3 评审与联调参考。语音域（成员 4）维护。
关联：`scripts/voiceprint_service.py`、`docker-compose.yml`（redis 段）、`scripts/dev.ps1`（段0.2）、
`.env.example`（声纹段）、`src/companion/platform/voiceprint_api.py`、
`src/companion/tests/test_voiceprint_redis_store.py`。

## 1. 需求与旧现状

- 需求：双人间声纹识别要"一次录入、长期可用"，重启/崩溃不丢；平台侧设计为
  **revoke 才失效**（同意审计＋软删除＋`vector_delete_pending` 补删闭环），PG 有效期镜像 365 天。
- 旧现状（取证）：8766 向量存**进程内存 dict**，72h TTL（monotonic），不落盘
  （旧 `voiceprint_service.py` 模块注释与 `VectorStore`）。重启即全丢 → 双人间全员降级
  通用模式、每位长者重录；且 72h 自动过期与平台"长期有效"意图矛盾。
- 文档偏差：`voiceprint_api.py` 旧 docstring 称"#79 起向量长期落盘"——不实
  （#79 对该文件仅 6 行阈值改动），本次一并修正。

## 2. 裁决（用户，2026-12-15）

对比 A 维持内存 / B Redis / C 本机文件 / D 业务库 pgvector 后选 **B**：
Redis 已在栈内、ref 键控不碰身份、TTL 原生、revoke→DEL 接上平台补删闭环；
D 违背 0005"真实向量不落业务库"隐私裁决，不取。TTL 口径随 B 推荐：
**365 天镜像平台 `expires_at`，revoke 才是失效入口**（不再 72h 重录）。

## 3. 实现要点

| 项 | 内容 |
| --- | --- |
| 存储 | `RedisVectorStore`：键 `vpr:<voiceprint_ref>`（不含 elder_id/姓名/房间），值 JSON 向量，`SET EX 365d`；同 ref 覆盖写=重注册 |
| 比对 | `MGET` 候选（≤8）＋本地余弦，本机往返 <1ms，对 2s 预算无感；地板 0.55 不变 |
| 擦除 | `DELETE` → `DEL`；失败回 503，平台 `vector_delete_pending` 留待运维补删 |
| fail-closed | Redis 不可用：enroll/delete 503 `VOICEPRINT_STORE_UNAVAILABLE`；match 回 null 降级通用模式（主动确认兜底），不硬猜 |
| 持久化 | compose redis 段 `--appendonly yes --appendfsync everysec`（崩溃最多丢 1s）；命名卷 `/data` 原有 |
| 接线 | `--redis-url` / `VOICEPRINT_REDIS_URL` → 回落 `REDIS_URL` → 本机默认；dev.ps1 段0.2 导出到环境（自定义 REDIS_PORT 成员可对上） |
| 内存版保留 | `VectorStore` 仅供测试注入与离线链路验证，注释明示不得用于生产 |
| 不变 | 阈值/窗口、ref 派生、候选下发、同意审计、契约快照零变更；`/health` 仍只回 `{"status":"ok"}` |

## 4. 验收证据（live，真实 Redis）

| 步骤 | 结果 |
| --- | --- |
| enroll（fixed 后端，1.5s PCM） | 200，`vpr:vpr_31aedb…` 入 Redis |
| 注册后 match | similarity 1.0 |
| Redis TTL | 31535985s ≈ 365 天（镜像平台） |
| **重启 Redis 容器** | 键仍在（AOF 恢复，`aof_enabled:1`） |
| **重启 8766 进程** | match 仍 1.0（向量不丢） |
| DELETE | `deleted:true`，键清空，match 回 null |

回归：`test_voiceprint_redis_store.py` 6 例（键空间/TTL 镜像/覆盖写/缺失候选/擦除/
fail-closed 三态/跨 app 重启复用）＋ day04 既有 12 例改注入内存存储后全绿。
脚本留存成员 4 workspace：`vp_redis_live.py`（phase1/phase2）。

## 5. 风险与缓解

| 风险 | 缓解 |
| --- | --- |
| 生物特征落盘（Redis RDB/AOF 在命名卷） | 本机部署＋容器端口仅映射宿主；撤销即 DEL＋审计闭环；**生产化必须加 Redis 认证/加密与卷保护**（MVP 边界外，答辩口径） |
| Redis 成声纹硬依赖 | fail-closed 三态（见 §3）；双人间降级通用模式＋主动确认，主链路 ASR/TTS 不受影响 |
| AOF everysec 崩溃窗口 | 最多丢 1s 写入；丢的向量表现为 match null → 重录，不会误认身份 |
| 伪名密钥轮换 | 旧 ref 全部失联：清 Redis `vpr:*` 键＋重新注册（.env.example 注释已更新） |
| 多实例共写 | 同 ref 覆盖写幂等；键空间 `vpr:` 与会话/限流键隔离 |

## 6. 对其他成员的影响（高风险文件会审点）

- `docker-compose.yml`、`scripts/dev.ps1`、`.env.example` 属高风险清单：
  改动分别为 redis 段 AOF 命令、段0.2 导出 `VOICEPRINT_REDIS_URL`、声纹段新增一行配置。
  **请成员 1 会审**；旧 `.env` 无新键也兼容（回落 REDIS_URL）。
- 已起的服务要吃到 AOF：`docker compose up -d redis` 重建容器（数据在卷里不丢）。
- platform 仅 docstring 修正（`voiceprint_api.py`），无行为变化；care/dialogue/services 零影响。
- 8766 重启不再需要全员重录；演示/联调中断恢复成本显著下降。