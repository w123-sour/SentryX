# 成员 5 · TTS 出网登记表（日报语音）

依据红线：「合成文本的出网范围——送进语音合成（含默认云端 TTS）的文本只允许脱敏后的回复与摘要，健康数值、药品剂量、身份凭证一律不得进入合成文本」（PRD §11）；「出网字段清单在成员 5 的日报文档与成员 4 的对话文档中各自登记」（PRD §11 登记义务，本表即成员 5 侧）；「不存完整病历和原始录音」（AGENTS.md §四）。
对话侧（8765 语音进程）出网登记见 `member-04-voice.md`（含 `sanitize_for_tts()` 三层脱敏）；本表只覆盖 **services 域家属日报语音** 的云端合成出网，与对话侧通道独立、范围各自封闭。

## 出网通道

| 项 | 值 |
| --- | --- |
| 通道 | Edge-TTS 云端合成（微软 Edge 在线朗读服务，edge-tts 库经 WebSocket 出网） |
| 实现 | `src/companion/infra/adapters/tts.py::EdgeTtsAdapter`（PR#152；进程内不起语音模型，硬规则 1 合规） |
| 触发点 | `services/report.py::ReportService._synthesize`（日报 ready 态生成/补音频时，单次请求内一次） |
| 配置档位 | `TTS_ADAPTER=real`（默认 `mock` 只回占位字节不出网；real 缺 edge-tts 依赖构造即拒，防静默失效） |
| 出网载荷 | **仅一条合成文本**（见下方允许清单）+ 音色参数 `DEFAULT_VOICE_ID = zh-CN-XiaoxiaoNeural` |
| 返回物 | mp3 音频字节，仅存进程内存（`ReportService._audio`），经 `/report-audio/{elder_id}?...&token=短寿命JWT` 分发；不落盘（72h 清理规则针对原始录音，合成音频无盘上足迹） |
| 失败行为 | 云端失败/超时/空音频 → `TtsError` → 日报降级纯文字（`audio_url=null`），不虚假完成、无二次重试出网 |

## 出网文本范围（允许清单，枚举封闭）

出网文本 = `build_summary(facts)` 的确定性拼接产物，只由「条数 + 固定话术」组成：

| 成分 | 字面量 |
| --- | --- |
| 前缀 | `今日有 {N} 条生活记录。` |
| 事实话术（`summary_fragment`，全枚举） | `长者自述已服。` / `用药提醒已转人工跟进。` / `已完成健康自报，部分项目缺项。` / `已完成健康自报，待工作人员复核。` / `已完成健康自报。` / `护工已完成人工跟进。` |
| 超限聚合变体 | `{话术}（{N}条）。`（同类计数聚合）；仍超限只留条数前缀 |

以上即出网文本全集：**不存在任何自由文本、原始事实字段或用户输入进入合成**。

## 禁止出网（黑名单，测试守护）

| 禁止项 | 示例 | 守护 |
| --- | --- | --- |
| 健康数值 | 血压 `165/95`、睡眠时长 | `build_summary` 零读取红线：只读条数 + `summary_fragment`，`source_id/occurred_at` 及一切原始明细不读取 |
| 药品明细 | 药名 `氨氯地平`、剂量 `5mg`、`med_plan_demo_01` | 同上（黑名单测试逐项断言不出现） |
| 身份凭证 | 姓名、`elder_id`、手机号、时间戳 | 同上；音频 URL 侧 token 只证身份不授内容权，另行端点重查绑定 |

## 守护证据（清单即测试）

| 断言 | 测试 |
| --- | --- |
| 送入 TTS 的文本 == 脱敏摘要且黑名单全不中 | `test_services_report.py::test_tts_receives_only_desensitized_summary` |
| 摘要只取条数 + 话术，原始明细零读取 | `test_services_report.py::test_report_summary_is_desensitized` |
| 云端失败降级纯文字，文字仍 ready 可读 | `test_services_report.py::test_audio_fail_keeps_text_ready` |
| 送入合成的只有脱敏摘要 + 默认音色（接真零调用面） | `test_services_report.py::test_report_synthesizes_via_edge_tts_adapter` |
| 空态零合成调用（无事实不出网） | `test_services_report.py::test_empty_day_never_calls_tts`（PR#163 待合） |
| 超限降级不泄露残片（聚合/条数两级） | `test_services_report.py::test_summary_falls_back_to_count_when_grouping_still_too_long` 等 |
| 实测取证 | 真实云端冒烟 61056B MP3（2026-12-14）；H5 联调浏览器解码实测（脱敏摘要逐字对账 `http.examples.json` 样例） |

## 备注

- 演示为云端合成；本地合成作隐私模式备选（同 PRD §13 与成员 4 口径④），切换时本表按变更记录更新。
- `edge-tts` 在 optional extra `tts`（CI 不安装）；部署启用 `TTS_ADAPTER=real` 须 `uv sync --extra tts`。
- 合成缓存仅按 `(elder_id, business_date)` 留进程内最新字节；「补音频不升版」口径下重合成文本不变，出网文本仍为同一脱敏摘要。

## 变更记录

| 日期 | 变更 | 经手 |
| --- | --- | --- |
| 2026-12-15 | 首次登记：日报语音 Edge-TTS 出网通道、允许清单全枚举、黑名单与守护证据（PRD §11 成员 5 侧登记义务兑现，PR#152 实现） | 成员 5 |
