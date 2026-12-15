# 演示使用手册（成员版）· 局域网 HTTPS A 路线 ＋ 演示数据与收尾

- 适用：SentryX 颐养 MVP 演示/联调；基线 dev `46b0ae4`（#155）＋ PR #156（本指南与脚本所在分支）。
- 维护：成员4（语音域）。技术细节见 `docs/development/pad-lan-https.md`；本文只讲"怎么用最不出错"。
- 口径：本手册全部命令在**仓库根目录**、pwsh 7 下执行；`uv` 需在 PATH。

## 0. 前置（新机器一次性）

1. 安装 Git、pwsh 7、uv、Docker Desktop（**不需要 Node**：pad 静态产物由 `scripts/build_pad.py` 构建）。
2. clone 仓库后直接跑 `.\scripts\dev.ps1 -NoApp`：自动补 `.env`（随机 SECRET_KEY＋语音/声纹键）、
   `uv sync --extra dev --extra tts --extra audio`、下载权重、起容器、构建 dist、alembic、seed_teaching。
3. **手动 sync 必须三个 extra 带全**：`uv sync --extra dev --extra tts --extra audio`。
   裸 `uv sync` 或只带 `--extra dev` 会卸掉其余依赖，语音/TTS 直接残废。
4. S2 四件套（`S2_PROVIDER/S2_API_KEY/S2_BASE_URL/S2_MODEL`）可选：不填＝复杂对话走兜底话术 UX-04，演示 D1/D5 不受影响。

## 1. 日常启动与刷新

1. 启动顺序固定：FunASR 容器（10096）→ 课堂语音进程（8765，companion 看门狗自启）→ companion（8000）。
   `.\scripts\dev.ps1` 一条命令保证顺序；单独起 companion 前确认 10096 已就绪（否则 `/rtc/offer` 504）。
2. **dev 有更新＝停旧服务、按新 dev 重启**（不要热改运行中的进程）：停 companion 后台任务 → `git pull` → 重跑 `dev.ps1`。
3. 局域网演示另起 TLS 实例：`.\scripts\dev_https.ps1`（默认 8443，前台占用一个终端；演示完 Ctrl+C 停）。

## 2. A 路线：让别的设备当平板端

1. 本机起 `.\scripts\dev_https.ps1`。脚本自检证书 SAN 是否覆盖当前局域网 IP；换网络后 IP 变了报 SAN 失配＝加 `-RegenCert` 重制证。
2. 防火墙：脚本只放行**专用网络**；非管理员终端会打印手动放行命令（不阻断启动），照抄执行一次即可。
3. 平板/其他成员电脑浏览器打开：
   - 平板端：`https://<本机局域网IP>:8443/pad/`
   - 护工/医生/家属/运营 Web：`https://<本机局域网IP>:8443/`
4. **首次必须信任本地 CA**（否则麦克风被浏览器拒）：
   - Windows：双击 `deploy/dev-tls/rootCA.crt` → 安装证书 → 本地计算机 → "受信任的根证书颁发机构"。
   - iPad：AirDrop/邮件发 rootCA.crt → 设置→已下载描述文件→安装 → 设置→通用→关于本机→证书信任设置→**完全信任**。
   - Android：设置→安全→加密与凭据→安装证书→CA 证书（部分机型浏览器仍不认，见 §8 A0 说明）。
5. 登录账号（教学种子）：

   | 端 | 账号 | 密码/令牌 | 说明 |
   | --- | --- | --- | --- |
   | 平板单人间 | pad_demo_01 | reg-pad-01 | 绑定 elder_demo_a，身份 verified |
   | 平板双人间 | pad_demo_02 | reg-pad-02 | 声纹＋主动确认兜底 |
   | 平板无绑定 | pad_demo_03 | reg-pad-03 | 降级通用模式（无个人记忆） |
   | 护工 | staff_demo_a | teach-staff-a | 工单/呼叫接听 |
   | 医生 | doctor_demo_a | teach-doctor | 健康趋势/用药计划 |
   | 家属 | family_demo_a | teach-family | 每日语音日报 |
   | 运营 | operator_demo_a | teach-operator | 设备/人设配置 |

6. **同一 device_id 只能一处登录**：第二处登录会把第一处顶下线（4001）。演示时平板与驱动脚本不要同用 pad_demo_01。
7. 真人通话（D2）：护工端 Web 必须**同样 https 登录并保持开着**；桥接在服务端，平板发起→护工端响铃→接听即通。

## 3. 演示数据灌库（演示前一次性）

```powershell
uv run --frozen --extra dev python scripts/seed_care_demo.py   # 家属日报冻结三事实（幂等 merge）
uv run --frozen python scripts/demo_live_care.py               # 2 条演示用药计划，默认 inactive
# F2/F3 已合入（#169）：健康演示记录走真实路径重灌，不再需要手工补 thread：
#   POST /api/v1/health-sessions（device）→ POST /api/v1/health-records
#   （source_event_id=null、绿色正常值；2026-12-15 已重灌并移除 seed-demo-01 兜底行）
```

- 验证：医生端健康列表 200；家属日报 `business_date=2026-12-07` 返回 `status=ready`＋3 条事实＋语音摘要。
- 演示用药链路开场再激活：`uv run --frozen python scripts/demo_live_care.py --activate`
  （调度器 30s 轮询、按 schedule_times 外呼；**不激活就不会有自动外呼**，防误升级工单）。
- 灌库计划默认 inactive 是红线：没人看着的时候不要留 active 演示计划过夜。

## 4. 演示话术预生成（开场前跑一遍）

```powershell
uv run --frozen --extra tts python scripts/pregen_tts.py            # 41 条固定句（含 #157 片库口径）
uv run --frozen --extra tts python scripts/pregen_tts.py 王奶奶 李爷爷  # 补认领句
uv run --frozen --extra tts python scripts/pregen_tts.py --text 动态句  # 药名/时间等动态句
```

- 缓存键＝sha256(音色:脱敏后文本)，与 8765 运行时逐字对齐；命中首包毫秒级（实测 0–46ms）。
- 输出 `masked=1` 是**设计行为**：剂量"1 片"出网脱敏为"若干"（TTS 出网脱敏三层规则），不是错误。
- 未预生成的动态句走实时 edge-tts，方差 2.2–19.7s＝演示慢段唯一来源；台词尽量落在固定句库内。

## 5. 收尾清理（演示后必做，红线）

```powershell
uv run --frozen python scripts/demo_live_care.py --cleanup                          # 清演示链＋六样例 active 归 inactive
uv run --frozen python scripts/demo_live_care.py --cleanup --include-six --purge-frozen  # 彻底回到教学种子态
```

- 清理链按外键顺序：decision_logs → conversation_threads(med-) → care_call_outbox → reminder_call_attempts
  → missed_dose 工单 → reminder_instances → medication_plan_changes → medication_plans；`--purge-frozen` 再清冻结四行。
- 脚本自带验零输出（`演示计划残留=0 冻结计划残留=0`）；复核 SQL：

  ```sql
  select count(*) from medication_plans where medication_label like '演示%' or plan_id='med_plan_demo_01';
  select count(*) from health_records where record_id='health_demo_01';
  select count(*) from medication_plans where medication_label like '六样例%' and status='active';
  ```

- **不清**：call_records 与 help_request 工单（通话审计按保留规则留存）；教学种子账号/设备/人设。
- 停 8443 实例（Ctrl+C）；companion/8765 是否停按团队约定，dev 更新时必重启。

## 6. 演示剧本速览（D1–D6）

| # | 演什么 | 操作要点 | 当前就绪度 |
| --- | --- | --- | --- |
| D1 | 唤醒＋闲聊/天气 | 平板说"小伴小伴，今天天气怎么样" | 注入级 PASS；真机待真机批 |
| D2 | 真人呼叫帮助通话 | 平板发起→护工 Web 接听（双真浏览器） | 需真机双浏览器 |
| D3 | 用药外呼＋口头确认 | --activate 后等外呼；说"吃了/还没吃/不想吃" | 全链 PASS（含确认收口） |
| D4 | 健康口述 | 口述血压/睡眠→健康采集落档 | F2/F3 已合入（#169）：专用健康线程写入可用（E2E 已验）；注意健康线程一次性消费 |
| D5 | 戏曲点播 | "我想听京剧"→播放京剧·武生亮相；"我想听越剧"→诚实澄清（#157 片库无越剧） | 注入级 PASS |
| D6 | 家属日报 | 家属 H5 打开 2026-12-07 日报＋语音摘要 | 200 ready |

## 7. 故障速查

| 现象 | 归因 | 处置 |
| --- | --- | --- |
| `/rtc/offer` 504 | FunASR 容器未就绪/刚重启 | 等 10096 WS 握手成功再试 |
| 确认/健康提交 403 | thread_id 与设备自有活跃线程不匹配；或 sess_* 来源未定稿/已取消/跨会话 | 用药确认必须用 `med-<call_id>`；健康写入来源须为已定稿未取消 turn（登记簿核验），人工采集留 source=NULL |
| 医生端健康列表 500 | 历史 F3 缺陷（NULL thread_id 读路径） | 已修复（#169），空线程原样返回 null；§3 兜底 SQL 已退役 |
| 登录被顶下线 4001 | 同 device_id 双登录 | 关掉另一处 |
| 麦克风不可用 | 非安全上下文/CA 未信任 | 走 https＋§2 信任步骤 |
| 回复慢 2–20s | 动态句未预生成走实时 edge-tts | §4 预生成；或容忍（生产口径不改） |
| 外呼后 15 分钟出工单 | 提醒三次未确认升级 | 演示内及时口头确认；收尾 --cleanup |
| 平板行为像旧版本（任何说话都打断回复、新策略不生效） | `/pad` 挂载的是 `frontend/pad/dist` 静态副本，改完源码未重建；或浏览器模块缓存 | `python scripts/build_pad.py` 重建后强刷平板（Ctrl+F5）。2026-12-15 起 dist 引用带 `?v=` 内容指纹，重建后缓存必然失效；手动 uvicorn 启动不会自动重建 dist（dev.ps1 才会） |

## 8. 路线与参数口径（裁决留痕）

- **A0（Android USB adb reverse）未沉淀**：本机无 adb、无 Android 真机，无法真测；按裁决规则"双沉淀需真测零影响"不成立，故只沉淀 A。今后要 USB 演示先真测再补文档。
- **T10 裁决：VAD 尾静音保持 800ms**。800/500 对照（16 条注入样本）：500ms 定稿段 21→30（+43% 碎句），慢速语速与 400ms 停顿均被切碎、唤醒词与主句分离；时延收益仅 200–450ms，得不偿失。证据：workspace `vad_ab_800.json` / `vad_ab_500.json`。
- 真机录音批（2B/M-02/M-10/提醒录像/T9）按裁决继续挂起；本手册不含真机录音步骤。