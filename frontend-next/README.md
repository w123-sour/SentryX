# frontend-next · 新版前端（已完成使命，现为历史参考副本）

> **状态更新（2026-12-11）**：新版已正式覆盖 `frontend/`（commit `856782c`）并推送远程。
> 本目录保留作历史参考，以及 `preview.py` / `smoke-test.mjs` 工具载体；**日常开发请直接改 `frontend/`**。
> 下文「快速预览」「切换方案」等章节为覆盖前的原始说明，仅作存档。
>
> 原始说明：本目录是**全新一版前端**，与 `frontend/` 完全隔离：原版文件一个都没动。
> 你确认满意后，再决定如何切换（见文末「切换方案」）。
>
> 设计方向（已确认）：平板端 + 四端后台全做 · 原生 HTML/CSS/JS 零构建 · 温暖亲和浅色风格。
> 接口纪律：**所有请求/响应字段严格对齐 `contracts/openapi.json` 与 `contracts/events.json`；
> 失败渲染错误态/空态，绝不回退假数据**（原版 MOCK 兜底已全部移除）。

## 一、快速预览（不碰后端代码）

```powershell
# 1. 先正常启动后端（原方式，8000 端口）
.\scripts\dev.ps1

# 2. 另开终端，启动新版前端预览（默认 8010，接口自动转发到 8000）
python frontend-next/preview.py

# 后台（护工/医生/家属/运营登录）
#   http://127.0.0.1:8010/
# 长者平板端
#   http://127.0.0.1:8010/pad/?device=pad_demo_01     单人间
#   http://127.0.0.1:8010/pad/?device=pad_demo_02     双人间（声纹）
#   http://127.0.0.1:8010/pad/?device=pad_demo_02&debug=1   带联调面板
```

- `preview.py` 仅用 Python 标准库；把 `/api/ /rtc/ /ws/ /stream/ /healthz /metrics` 原样转发到后端
  （含 WebSocket，Origin 自动改写为后端源以通过白名单）。
- 后端开了 TLS 时加 `--tls`；局域网平板访问加 `--host 0.0.0.0`（WS 的 Secure Cookie 建议本机 localhost 预览）。
- 演示账号：`staff_demo_a / teach-staff-a`、`doctor_demo_a / teach-doctor`、
  `family_demo_a / teach-family`、`operator_demo_a / teach-operator`。

## 二、目录结构

```
frontend-next/
├── preview.py               独立预览服务器（静态 + 接口/WS 转发）
├── web/                     四端后台 SPA（Hash 路由，角色守卫）
│   ├── index.html
│   ├── css/style.css        设计系统：暖米色底 + 陶土橙品牌色
│   └── js/
│       ├── api.js           契约层：统一信封/错误/幂等键，53 端点封装
│       ├── features.js      ★「暂未实现」开关登记（唯一事实源）
│       ├── ui.js            toast/modal/表格/空态/错误态/占位/分页
│       ├── app.js           路由 + 登录 + 角色菜单
│       └── pages/           staff / doctor / operator / family / common
└── pad/                     长者平板端（适老化：20px 基准可切 24px，按钮≥64px）
    ├── index.html
    ├── css/style.css
    ├── js/
    │   ├── api.js           设备端契约层
    │   ├── features.js      ★ 平板端「暂未实现」开关
    │   ├── voice.js         WS 信令 + WebRTC 上行 + 服务端 TTS（本地兜底）+ 唤醒
    │   ├── player.js        点播播放器：play/pause/resume/next/set_volume/standby 全实现
    │   ├── main.js          对话/健康采集/用药确认/呼叫帮助/设置/联调面板
    │   ├── avatar.js        3D 数字人（复用原版逻辑）
    │   └── avatar-runtime.js + models/xiaoban.vrm（自原版复制，未改动）
```

## 三、相对原版的修复与新增

| 问题（原版） | 新版处理 |
|---|---|
| pad 不监听 `call.requested.v1`，提醒只能手动触发 | 已按契约实现监听 + 响铃 + `call.response.v1` 接受/拒绝；受 `reminderCallPush` 开关控制（后端 U5 未接通，标注暂未实现） |
| SOS 只弹 alert「已通知护士站」（虚假送达） | 真实 `POST /work-orders`（kind=help_request，幂等键防重复建单）；成功=UX-09 文案，失败=UX-08 并提示社区呼叫渠道 |
| API 失败回退 MOCK 假数据（含健康数据） | 全部移除；错误态可重试且保留筛选条件，空态友好文案 |
| 运营端编辑=alert、新增=prompt、PATCH 未接 | 全表单 Modal；所有 PATCH 带 `expected_version` 乐观锁，409 明确提示刷新 |
| 设备绑定 `PUT /devices/{id}/binding` 未实现 | 完整绑定/换绑 Modal（房间/床位/长者下拉，换绑失效警示，expected_version=device.version） |
| `GET /media` 列表端点不存在 | 统一走契约的 `GET /media/search` |
| 健康记录权限错位 | 按后端实际：健康记录列表仅 doctor；声纹管理归 staff（契约 roles=device,staff，原版误放运营） |
| 医生/护工没有 `GET /elders` 列表权限却拉全量 | 改为「输入长者 ID + `GET /elders/{id}` 校验载入」，默认登录态绑定长者 |
| 家属日报 audio 分支未接 | 文字日报完整；语音日报按钮禁用并挂「暂未实现」标记（后端恒 404） |
| 播放器只有 play/pause | `client_action` 六种全部实现，含换一个（同类目下一部）、音量、进度每 5 秒上报 |
| 健康采集无入口 | 平板「聊聊今天」五步引导（可跳过，缺项如实标记），真实 `POST /health-records`，按分级给适老化反馈 |
| 唤醒词/待机/打断 | 保留并加固：唤醒进入对话、空闲 N 秒回待机、说话打断播报（playback+cancel 事件回执）、WS 断线指数退避自动重连 |
| 偏好无展示 | 平板设置抽屉只读展示 `GET /preferences`（写入仍走对话链路，符合 PRD） |
| 无系统状态页 | 运营新增「系统状态」：healthz / health/voice / metrics + 暂未实现清单 |

## 四、「暂未实现」登记与开放方法

开关集中在两个 `features.js`（web 与 pad 各一份），**后端能力到位后把对应值改 `true` 即开放，页面代码不用动**：

| 开关 | 现状依据 | 开放条件 |
|---|---|---|
| `reminderCallPush` | 后端 `care/call_dispatch.py` 只有事件构造；调度器→WS 投递（U5）未接运行时 | U5 接通后改 true，平板自动响铃 |
| `healthScheduledCall` | 同上（purpose=health 外呼） | 同上 |
| `reportAudio` | services 日报 audio 恒 404 `AUDIO_NOT_FOUND` | 音频缓存接入后改 true |
| `audioUpload` | 后端按设计恒 503（语音只走 WebRTC） | 保持 false，不做入口 |
| `realExternalPush` | 微信/护士站/HIS 均为教学模拟 | 保持 false |

另有一个**契约缺口需要后端补**（已在代码注释标注）：
`call.requested.v1` 载荷只有 `reference_id`（提醒 ID），前端无法反查 `plan_id`/药品名，
而 `confirm` 需要 `plan_id`。U5 接通时需二选一：① 推送载荷附带 plan 信息（走事件评审）；
② 增加提醒查询端点。在此之前用药确认卡片显示「提醒详情暂未实现」，不会编造药品数据。
联调面板（`?debug=1`）可本地注入带 plan 的模拟来电，完整演练确认链路（走真实 confirm 接口）。

**冒烟测试发现的后端接线缺口（非前端问题，前端已按契约处理）**：
1. `main.py` 的 `_MockServicesPort.get_playback` 返回 `token=mock_token_*` 占位播放令牌，
   而 `/stream/{media_id}` 端点校验真实 JWT（`platform/stream.py`），导致当前装配下视频流 401。
   `services/port.py` 的真实现已会签发正确 JWT，只是未接入运行时。接线后点播即通，前端零改动；
   在此之前平板播放器会友好提示「这段暂时播不了，要换一段吗？」，不会假装在播。
2. **对话域与 services 域点播目录不同步**：`dialogue/tools.py` 的 MediaChoice（如 `media_opera_yue`）
   不在 services 片库（`media_opera_01/02`、`media_movie_01/02`）中，且 Mock `get_playback` 不校验素材存在性。
   前端查不到元数据时显示「为您点播的节目 / 节目信息待同步」兜底；后端需把两域目录对齐（单一事实源）。

## 五、接口对齐说明（关键核对点）

- 统一信封 `{data, error, trace_id}`；错误处理覆盖 401（重新登录）/403（角色提示）/409（版本冲突刷新）/422/503（未接入提示）。
- `Idempotency-Key` 仅发给后端 `expose(idempotent=True)` 的端点：
  confirm、plan-changes 创建/审批、hitl/resume、work-orders 创建/claim/close、voiceprints 注册。
  SOS 与声纹注册在同一次逻辑提交的重试中**复用同一 key**。
- WS 事件严格按 `events.json`：`speech.transcript.v1`（只消费 final 进业务）、
  `call.requested.v1`、`call.response.v1`、`speech.playback.v1`、`speech.cancel.v1`；
  `{type:'tts'/'tts_audio'/'tts_error'/'wake'}` 是与 companion 的内部帧（非契约），保持原协议。
- WS 鉴权走 device 登录种下的 `device_session` cookie，不由 JS 传 token。
- 声纹注册：前端 MediaRecorder → 16kHz 单声道 Int16 PCM → base64，`sample_ms` 为真实时长（上限 30s，建议 ≥15s）。
- 列表过滤全部走服务端参数（status/kind/date_from/date_to/grade/q/limit/offset），分页用 Page.total。
- 注意：care/services 域后端当前挂**内存 Mock Port**（契约一致、重启重置）；前端把它当真实接口用，
  后端换真实存储时前端零改动。此状态已在运营「系统状态」页如实展示。

## 六、评审后的改进（纯前端，未改接口契约）

- **登录过期**：任何请求遇 401 统一清除会话并回到登录页，登录后回到原页面。
- **无障碍与配色**：两端文字色加深到对比度 ≥4.5:1，补键盘焦点样式；弹窗打开后焦点留在弹窗内，关闭后回到原位置。
- **医生页**：血压趋势图按容器宽度重画（不再拉伸变形），支持触摸/鼠标查看数值，可切换数据表；默认近 14 天并分页。
- **护工看板**：工单按超时情况排序并显示倒计时；手机上改为卡片；每行一个主按钮；关闭工单可选常用结论；页面打开时自动刷新；长者选择器记住最近载入的长者。
- **平板端**：
  - 断线后一直自动重连；同一时刻只处理一句话；刷新页面后接着上次的对话。
  - 用药确认改为「我已经吃过了 / 等一会儿再吃 / 请护工来帮我」；没认出长者时可直接开始说话。
  - 健康采集：自动开始听，「一百四」这类说法换算成数字，有加减按钮，可回上一项，提交前先回看。
  - 夜间（20:00–06:30）自动换成深色配色，设置里可固定；长时间没操作进入待机时钟页；首屏可直接切换大字；支持屏幕常亮（浏览器允许时）。

## 七、确认满意后的切换方案（届时再做，现在不动）

1. 备份原版：`frontend/` → `frontend.bak/`（或 git 分支）。
2. 后台：把 `frontend-next/web/` 内容放到 `frontend/web/`（main.py 挂载路径不变）。
3. 平板：`scripts/build_pad.py` 目前从 `frontend/pad` 组装 dist；新版 pad 无构建步骤，
   直接把 `frontend-next/pad/` 内容复制为 `frontend/pad/dist/`（或改 build_pad.py 指向新目录）。
4. 重启后端即可；`preview.py` 可删除。