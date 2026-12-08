## 一、项目需求
### 1.1 我们要做的产品

连锁 CCRC 康养社区（一个社区 800–1500 位长者）面临四个结构性痛点：

1. **用药差错与漏服**，夜间无人核对；
2. **情感孤独**，护工配比 1:8 到 1:12，无法满足陪伴；
3. **健康数据断档**，医生一周才查房一次；
4. **异地子女信息不对称**，每周电话只得到"挺好的"。

我们要做的是部署在长者卧室 10 寸平板上的 **3D 数字人**，通过语音对话承担五类职责：

- 1.用药提醒：根据护工、医生的用药计划，定时提醒长者用药。漏服时提醒护工前往提醒
- 2.健康采集：根据医生的需求，采集长者的健康数据。有异常情况及时汇报
- 3.情感陪伴：根据长者的情感状态和需求，配置不同的人设(孙女/老同事/老兵),为长者24小时提供情感陪伴，。
- 4.戏曲/影视娱乐：根据长者的需求，提供戏曲/影视娱乐服务。
- 5.信息查询：
- 6.定时汇报：根据长者的状态，定时向家属汇报，用微信进行推送。

记住一句话：**谁付钱、谁使用、谁最痛**。

- 付钱的是康养机构（B 端）；
- 每天使用的是长者（C 端，75–95 岁）；
- 最痛的是护工（漏服担责）和异地子女（信息不对称）。


## 二、项目目标与成功指标

### 2.1 业务目标
单人间长者用药提醒口头确认率 ≥ 85%，漏服工单 15 分钟内到达护工端。
长者日均主动对话次数 ≥ 3 次，每次时长 ≥ 2 分钟。
每日健康采集完成率 ≥ 90%，结构化字段完整率 ≥ 80%。
家属日报推送打开率 ≥ 60%。
​
### 2.2 工程目标
从"喊一声小伴"到数字人开口应答，端到端延迟 ≤ 2 秒（P95）。
System One 快决策层（Chinese-Jev/laya）意图分类延迟 ≤ 200ms，分类准确率 ≥ 90%，敏感意图（急症/情绪危机）召回率 ≥ 95%
简单意图（查天气、听戏、查用药）经快决策层直接路由，无需调用大模型；目标 ≥ 60% 的请求在快决策层闭环。
身份识别准确率：单人间 ≥ 99%（设备绑定），双人间 ≥ 90%（声纹 + 主动确认兜底）。
接口自动化测试覆盖率 ≥ 70%，核心 Tool 和权限场景 100% 覆盖。


## 三、核心功能范围（MVP）

### 3.1 功能模块清单

```mermaid
flowchart TB
    subgraph 长者端[长者端 10寸平板]
        F1[语音对话<br/>WebRTC 全双工]
        F2[3D 形象<br/>VRM/Live2D 口型同步]
        F3[唤醒与一键呼叫]
    end

    subgraph Agent能力[数字人 Agent 能力]
        G0[System One 快决策层<br/>Chinese-Jev/laya 意图分类/敏感拦截]
        G1[陪伴对话<br/>人设/性格/称呼]
        G2[长期记忆<br/>偏好/病史/家庭/喜好]
        G3[用药提醒<br/>定时外呼+口头确认]
        G4[健康采集<br/>每日问答结构化落档]
        G5[娱乐点播<br/>听戏曲/看老电影]
        G6[信息搜集<br/>天气/新闻/家属日程]
    end

    subgraph 后台[后台端]
        H1[护工看板<br/>异常工单/漏服升级]
        H2[医生视图<br/>健康趋势/异常告警]
        H3[家属 H5<br/>每日语音日报]
        H4[运营后台<br/>设备/人设/长者档案配置]
    end

    F1 --> G0
    G0 --> G1 & G2 & G3 & G4 & G5 & G6
    G3 --> H1
    G4 --> H2
    G2 --> H3
    H4 -.配置.-> G1 & F2
```

### 3.2 关键业务流

1. **快决策路由流（System One）**：ASR 输出一句话后，先送入 Chinese-Jev/laya 快决策层（≤200ms），一次性返回四个判断：
   - **意图分类**：闲聊 / 用药查询 / 听戏 / 看电影 / 天气 / 健康采集 / 其他；
   - **是否敏感**：是否提及急症、跌倒、情绪低落、走失——命中即直接转护工告警，不送大模型；
   - **是否需要升级**：置信度 ≥ 阈值 直接路由到对应子 Agent 或确定性逻辑；<阈值 才升级到 System 2 大模型；
   - **是否涉及隐私话题**：双人间场景下决定是否收敛。
     这一层对应卡尼曼"系统一快思考"，目标是让 60% 以上的简单请求不调用大模型。
2. **被动对话流（System 2）**：快决策层置信度不足或判定为复杂对话 → WebRTC 建连 → LLM 带人设+记忆 → Tool 调用（如需）→ TTS 流式合成 → 3D 形象口型同步播放。
3. **主动提醒流**：定时调度器到点 → 创建 WebRTC 外呼 → 数字人主动开口 → 长者口头确认 → 确认写入档案；否认或无应答 5 分钟后重试，三次失败派护工工单。
4. **娱乐点播流**：长者表达意图（"我想听越剧""放个老电影"）→ 快决策层识别为娱乐意图 → 从记忆取偏好（王奶奶喜欢越剧《红楼梦》选段、李爷爷喜欢《地道战》那年代的片子）→ 从戏曲/影视库按剧种、年代、题材检索 → 平板流式播放；长者说"换一个"或"太大声"时实时响应。本次互动写入长期记忆，下次推荐更准。
5. **健康采集流**：每晚定时外呼 5 个问题 → Pydantic 结构化输出 `{血压自报, 睡眠时长, 情绪自评, 主诉}` → 异常阈值触发医生告警 → 正常数据入库 → 次日生成家属语音摘要。

***

## 四、业务边界（非目标，必须写进 README）

**MVP 不做**：

- ❌ **不做医疗诊断**。数字人只记录和提醒，绝不说"您这是高血压"，所有异常值走"建议问医生"话术并告警人工。
- ❌ **不替代 SOS 紧急呼叫**。红色按钮直连护士站，数字人不承担急救责任。
- ❌ **不做高精度 3D 建模和动捕**。使用现成 VRM 模型 + 文本驱动口型，学生不写图形学。
- ❌ **不做 AI 歌曲生成/演唱**。原方案的 yue2 创作歌曲只作技术演示，商业价值低，本版删除；娱乐内容只走已授权戏曲和老电影片库。
- ❌ **不依赖商业 Jev API**。System One 快决策层使用开源中文模型（Chinese-Jev 或 Laya 开源权重），学生可本地部署，不向第三方付费推理 API 发敏感语音文本。
- ❌ **不做盗版曲库/影库**。戏曲和电影只使用教学模拟数据、已授权片段或公有领域老影片；MVP 阶段曲库/影库由教师提供 20–30 条脱敏样例，学生不爬取、不抓取版权内容。
- ❌ **不接支付、采购、门禁**等物业系统。
- ❌ **不存完整病历和原始录音**。只存结构化摘要和脱敏文本，原始音频 72 小时自动删除。
- ❌ **不做移动端原生 App**。家属侧只做最简 H5，不引前端框架。
- ❌ **不做多租户 SaaS 平台**。MVP 单社区部署，多租户演进留作答辩讨论。
- ❌ **不做完整 diarization（多人同时说话分离）**。重叠语音时数字人主动询问"谁在说话"，不硬猜。



## 五、系统架构

### 5.1 总体架构

```mermaid
flowchart LR
    subgraph 前端
        PAD[长者平板<br/>WebRTC Client + 3D 形象]
        NURSE[护工看板 Web]
        FAMILY[家属 H5]
        ADMIN[运营后台]
    end

    subgraph 接入层
        RTC[WebRTC 网关<br/>FastAPI + aiortc]
        HTTP[HTTPS / Nginx]
    end

    subgraph 智能层
        S1[System One 快决策层<br/>Chinese-Jev / Laya<br/>意图分类+敏感拦截]
        COMPANION[陪伴 Agent]
        REMIND[提醒 Agent]
        HEALTH[健康采集 Agent]
        ENTERTAIN[娱乐 Agent<br/>戏曲/老电影]
        INFO[信息 Agent]
        SUP[Supervisor<br/>System 2 大模型]
    end

    subgraph 能力层
        ASR[ASR 流式]
        TTS[TTS 流式]
        VPR[声纹识别<br/>3D-Speaker CAM++]
        MEDIA[戏曲/影视片库<br/>本地授权资源]
        SCHED[定时调度<br/>APScheduler]
    end

    subgraph 数据层
        PG[(PostgreSQL<br/>+ pgvector)]
        REDIS[(Redis<br/>会话/限流)]
    end

    subgraph 外部
        WECHAT[微信推送]
        HIS[医院 HIS / 护工工单]
    end

    PAD <--> RTC
    NURSE & FAMILY & ADMIN --> HTTP
    RTC --> S1
    S1 -->|简单意图直接路由| ENTERTAIN & INFO
    S1 -->|敏感意图| HIS
    S1 -->|低置信度升级| SUP
    SUP --> COMPANION & REMIND & HEALTH
    RTC <--> ASR & TTS & VPR
    ENTERTAIN --> MEDIA
    REMIND --> SCHED
    REMIND --> HIS
    HEALTH --> WECHAT
    COMPANION & REMIND & HEALTH & S1 --> PG
    RTC --> REDIS
```

总体架构：确定性路由骨架 + 主控 Agent

对话主线不是"一个大 ReAct 包揽一切"，也不是"纯分类路由"，而是**三层分工**：
高频确定的走规则/分类器直接执行，复杂多步的才进入一个**受约束的主控 Agent**。

**主控 Agent 的约束**：

- `elder_id` 由设备/声纹确定后**强制注入**，不接受模型传入；
- 全局 `MAX_TOOL_CALLS` + 重复检测，防止死循环；
- 高危副作用（通知陪护、对接医院、建工单）走 LangGraph 子图 + HITL，不自动越级；
- 用药、健康子图统一由主控 Agent 调用。

### 5.2 Agent Harness 组成

| Harness 组件         | 在本项目中的实现                                                              |
| ------------------ | --------------------------------------------------------------------- |
| Context            | 注入 `elder_id / room_id / device_id / persona_config / time / weather` |
| System One 快决策     | Chinese-Jev/Laya 本地推理，一次返回意图分类、敏感标记、升级建议、隐私收敛信号                       |
| Tool               | 用药查询、健康记录、戏曲/电影检索、信息搜集、工单创建、家属通知                                      |
| State / Checkpoint | LangGraph Checkpointer，按 `thread_id` 持久化到 PostgreSQL                  |
| Memory             | 短期=对话历史；长期=pgvector 按 `elder_id` 隔离的记忆库；画像=关系型表                       |
| Loop               | 每个 Agent 独立运行循环，Supervisor 负责分发和汇总；System One 命中时直接短路，不进入大模型 Loop     |
| Policy             | 调用预算（单次对话 ≤ 8 次 Tool）、敏感操作人工确认、越权拒绝；快决策置信度 < 0.85 必须升级                |
| Recovery           | Tool 失败重试 2 次后降级话术；Checkpoint 恢复断线会话；快决策模型加载失败时降级为"全部走大模型"            |
| Observability      | 每次对话记录 Trace（System One 分类结果、置信度、是否升级、Tool、耗时），敏感字段脱敏                 |
| Evaluation         | 固定 200 个长者场景测试集，回归对话质量、权限正确性和快决策准确率                                   |

***

## 六、身份识别与权限体系

### 6.1 四层身份锚点

```mermaid
flowchart TB
    L1["第1层·设备绑定<br/>device_id → room_id → bed_id<br/>后台运营配置"]
    L2["第2层·房间默认住户<br/>单人间直接锁定<br/>双人间给出候选列表"]
    L3["第3层·声纹识别<br/>3D-Speaker CAM++<br/>cosine ≥ 0.85 锁定"]
    L4["第4层·主动确认兜底<br/>数字人开口问'是王奶奶吗？'<br/>护工刷工牌临时 token"]
    L1 --> L2 --> L3 --> L4
    L4 -->|通过| OK["Runtime Context 注入<br/>elder_id + confidence + source"]
    L4 -->|失败| DOWNGRADE["降级通用模式<br/>不带任何个人记忆"]
```

### 6.2 角色权限矩阵

| 动作         | 长者本人    | 同房间另一人  | 护工      | 医生 | 家属    | 管理员   |
| ---------- | ------- | ------- | ------- | -- | ----- | ----- |
| 个性化对话（带记忆） | ✅       | ❌（收敛隐私） | ✅（工作模式） | ❌  | ❌     | ❌     |
| 查看本人健康记录   | ✅（语音播报） | ❌       | ✅       | ✅  | 仅日报摘要 | ❌     |
| 修改用药计划     | ❌       | ❌       | ✅（需确认）  | ✅  | ❌     | ❌     |
| 创建护工工单     | ✅（自动）   | ✅       | ✅       | ✅  | ❌     | ❌     |
| 配置人设/形象    | ❌       | ❌       | ❌       | ❌  | ❌     | ✅     |
| 删除声纹/记忆    | ✅（申请）   | ❌       | ✅（退房流程） | ❌  | ❌     | ✅（审计） |

### 6.3 三道隔离闸门（必须写测试）

1. **会话隔离**：`thread_id` 按 `(elder_id, session_seq)` 生成，伪造他人 thread\_id 返回 403。
2. **记忆隔离**：pgvector 查询强制带 `WHERE elder_id = :runtime.elder_id`。
3. **工具授权**：Tool 函数从 `runtime_context.elder_id` 读身份，不信任客户端或模型生成的 elder\_id 参数。

***

## 七、数据模型概要

核心表（使用 SQLAlchemy 2.x + Alembic 管理迁移）：

| 表                      | 关键字段                                                                                                                           | 说明                          |
| ---------------------- | ------------------------------------------------------------------------------------------------------------------------------ | --------------------------- |
| `devices`              | device\_id, room\_id, device\_jwt, status                                                                                      | 平板设备与房间绑定                   |
| `rooms`                | room\_id, bed\_count, occupant\_ids\[]                                                                                         | 房间信息                        |
| `elders`               | elder\_id, name, birth\_date, gender, persona\_id, status                                                                      | 长者档案                        |
| `voiceprints`          | elder\_id, embedding(vector), sample\_url, created\_at, expires\_at                                                            | 声纹注册库                       |
| `personas`             | persona\_id, name, avatar\_url, personality, greeting, voice\_id                                                               | 人设模板                        |
| `medication_plans`     | plan\_id, elder\_id, drug\_name, dose, schedule, start\_date, end\_date                                                        | 用药计划                        |
| `health_records`       | record\_id, elder\_id, recorded\_at, bp, sleep, mood, chief\_complaint                                                         | 每日健康采集                      |
| `conversation_threads` | thread\_id, elder\_id, device\_id, started\_at, ended\_at, identity\_source                                                    | 会话索引                        |
| `memory_chunks`        | chunk\_id, elder\_id, content, embedding(vector), category, created\_at                                                        | 长期记忆向量                      |
| `work_orders`          | order\_id, elder\_id, type, status, assignee\_id, created\_at                                                                  | 护工工单                        |
| `decision_logs`        | log\_id, thread\_id, elder\_id, input\_text, intent, confidence, is\_sensitive, escalated\_to\_s2, latency\_ms, model\_version | System One 快决策日志（用于评测和误判分析） |
| `media_library`        | media\_id, type(opera/movie), title, genre, era, artist, media\_url, duration, copyright\_status                               | 戏曲/电影素材库（教学模拟）              |
| `media_history`        | history\_id, elder\_id, media\_id, started\_at, finished\_at, completion\_rate                                                 | 点播记录与偏好学习                   |
| `staff_tokens`         | token, staff\_id, device\_id, expires\_at                                                                                      | 护工临时访问                      |

***

## 八、技术栈映射（对应课程周次）

| 课程能力                                     | 在本项目中的落点                                                      |
| ---------------------------------------- | ------------------------------------------------------------- |
| Python / 异步编程（Week 1–3）                  | WebRTC 异步流处理、并发会话管理                                           |
| MySQL / SQLAlchemy / Alembic（Week 4, 16） | 业务表 CRUD、事务、迁移                                                |
| LLM API / 流式 / 结构化输出（Week 8）             | 多轮对话、Pydantic 健康记录、Token 成本控制                                 |
| Tool Calling（Week 9）                     | 用药查询、戏曲/电影检索、工单、信息搜集等 Tool                                    |
| RAG / pgvector（Week 10–13）               | 长期记忆检索、家属日报引用、权限 metadata 过滤                                  |
| LangGraph 工作流（Week 12, 14）               | Supervisor + 子 Agent、Checkpoint、Interrupt 人工确认                |
| Agent Harness（Week 14）                   | 上下文注入、预算、恢复、Trace、评测集；System One/System 2 双路由与降级              |
| 多 Agent / Skills / MCP（Week 15）          | 五个子 Agent 拆分；HIS/微信封装为 MCP Server                             |
| FastAPI / SSE / JWT / pytest（Week 16）    | HTTP API、WebRTC 信令、角色鉴权、自动化测试                                 |
| Docker / CI / 可观测性（Week 17）              | Compose 部署、HTTPS、日志/Trace、回滚演练                                |
| **新增：System One 决策模型**（业界新方向，课堂扩展）       | 接入 Chinese-Jev / Laya 开源权重，实现意图分类、敏感拦截、置信度升级，对比"全量调大模型"的延迟与成本 |

## 九、高风险文件清单与硬规则

改到下表任一文件（或新增同类文件），PR 必须写清影响面、附回归测试，并由成员 1 与受影响的域 Owner 共同确认后才能合入。只改文档、只加测试的 PR 不受此限。

| 高风险对象 | 位置 | 改动会波及什么 |
| --- | --- | --- |
| 应用装配与入口 | `src/companion/main.py` | 六组路由挂载、`create_app()` 的 fail-closed 行为；一处装配错就是全链路 503 或越权 |
| 鉴权与资源判定 | `src/companion/platform/http.py`、`authorizer.py`、`store.py`、`port.py` | Bearer 解析、角色粗筛、资源级判定、绑定版本与旧会话失效 |
| 数据模型与迁移 | `src/companion/domain/models.py`、`migrations/versions/*`、`migrations/env.py` | `Base.metadata` 与迁移一旦漂移，全组无法建库；`revision` 只能由成员 1 追加 |
| 契约与快照 | `src/companion/contracts/*`、`contracts/openapi.json`、`contracts/events.json`、`scripts/export_contracts.py` | 一次导出就改掉前端与其他四域的消费面，`--check` 门禁直接失败 |
| 共享夹具与配置 | `src/companion/tests/conftest.py` 及共享 fixtures、`.env.example` | 并行开发时最容易被多个 PR 同时改写，冲突会静默改变别人用例的前提 |
| 构建与部署 | `.github/workflows/*`、`Dockerfile`、`docker-compose.yml`、`scripts/dev.ps1` | CI 门禁、三段启动顺序、新同学 clone 后能否一次跑通 |
| 安全说明 | `SECURITY.md` | 威胁模型、保留规则与人工确认点的对外口径 |

**硬规则三条（违反即视为阻断缺陷，不按"小改动"放过）**

1. **语音进程边界。** companion 进程内不得启动 FunASR 或任何语音模型、不得自行加载音频/声纹权重；只能通过 `SpeechPort` 调用独立运行的语音服务，地址、超时、重试、健康检查端点全部经环境变量注入。启动顺序固定为 FunASR 容器 → 课堂语音进程 → companion，由 `scripts/dev.ps1` 与 `docker-compose.yml` 保证。
2. **`partial` 结果不触发任何写操作。** ASR 的未定稿结果、声纹的低置信或候选冲突、多人重叠语音，一律只能继续澄清或转入通用模式；不得据此写入长期记忆、健康记录、用药确认、工单或任何家属推送。写操作只接受已定稿文本 + 已确定的 `elder_id`。
3. **语音服务不授权。** `elder_id` 只由 companion 授权层依据"设备—房间—声纹—主动确认"四层锚点确定；语音服务只返回 `candidate_token` 与分数，不得返回可直接授权的凭证，语音侧日志不得出现 `elder_id`、姓名或房间号。

迁移另有一条硬门禁：任何新 revision 必须基于当时的 `origin/dev` 追加，不得自建并行文件；出现双 head 视为阻断，先修链再谈功能。

***
