# Day05 · T2 权限语义核对表 + 跨设备/过期会话实测证据（成员 1）

> 核对日期：2026-12-10，基于 dev `331687b`
> 对象：WS 入口 `voice/api.py:124-149` 与 HTTP `/rtc/*` `voice/api.py:83-85` 两条授权路径
> 实测脚本：`scripts/verify_t2_auth_semantics.py`（真实 `create_app` + 可控 FakeAuth + 真实 `VoiceDomainPort`/`SpeechRuntime`，TestClient 驱动，不依赖 Docker/真库）
> 状态：**语义一致，9/9 拒绝用例通过**

## 一、语义核对表

| 核对点 | WS 入口 `/ws/signaling/{device_id}` | HTTP `/rtc/*` | 是否对齐 |
| --- | --- | --- | --- |
| 资源锚点 | `actor.device_id != device_id`（路径参数）直接 `close(1008)`（`api.py:133`）；再经 `authorize(actor,"signaling",{device_id})` 二次校验（`authorizer.py:221-223`） | 无 device_id 路径参数，`DomainPort._dispatch` 用 `actor.device_id` 取会话（`domain_port.py:30,37,46,53`），不采信客户端 | ✅ 都以服务端 `actor.device_id` 为锚 |
| 角色校验 | `actor.role != "device"` → 1008（`api.py:133`） | `expose(..., roles=("device",))`（`api.py:82-85`）→ 403 | ✅ 都仅设备 |
| 无凭证 | 无 `device_session` cookie → `authenticate` 返回 None → 1008 | 无 Bearer → `authenticated()` 401（`http.py:48-49`） | ✅ 都 fail-closed |
| 过期/换绑会话 | cookie token 失效 → `authenticate` None（`authorizer.py:170-187`，换绑比对 binding_version）→ 1008 | 同 authenticate → 401 | ✅ 同一失效语义 |
| 跨设备占用他人会话 | 路径 device_id 与 cookie 不符即拒，进不到 serve | ice/close 走 `SpeechRuntime` 归属校验：`_owners[session_id] != device_id` → `SESSION_FORBIDDEN` 403（`runtime.py:319-321,366-367`） | ✅ 都拒绝 |
| 会话归属判定 | 进入后由 `port.serve(socket, actor, ...)` 持有 actor | `_owners` 会话归属表 + `close_device` 换绑即时摘表（`runtime.py:372-382,445`） | ✅ 一致 |
| 候选下发 | 平台侧 `voiceprint_candidates(actor)` 派生，空集合整场 generic（`api.py:143-149`） | 无对应概念（媒体面不涉声纹候选） | ✅ 不冲突 |

**结论**：两条路径的授权语义一致——都以服务端会话里的 `actor.device_id` 为唯一资源锚点，跨设备拿 A 的凭证连/操作 B 的 device_id 一律拒绝；过期/换绑会话通过同一 `authenticate` 的 binding_version 校验失效。HTTP 侧额外由 `SpeechRuntime._owners` 做会话级归属兜底，WS 侧由路径 device_id 与 authorize 双重校验，强度相当。

## 二、实测证据

运行命令：`.venv/Scripts/python.exe scripts/verify_t2_auth_semantics.py`

```
[PASS] HTTP 跨设备 close 被拒: expect=403 got=403
[PASS] HTTP 跨设备 ice 被拒: expect=404 got=404
[PASS] HTTP 无凭证 401: expect=401 got=401
[PASS] HTTP 过期会话 401: expect=401 got=401
[PASS] HTTP family 角色 403: expect=403 got=403
[PASS] WS 恶意 Origin 1008: expect=1008 got=1008
[PASS] WS 跨设备 cookie 1008: expect=1008 got=1008
[PASS] WS 无凭证 1008: expect=1008 got=1008
[PASS] WS 过期会话 1008: expect=1008 got=1008

总计 9 项，失败 0 项
```

说明：
- **跨设备 close**：`_owners["sess_A"]="pad_A"`，B 用自己的 token 关 A 的会话 → `SESSION_FORBIDDEN` 403，证明会话归属校验生效。
- **跨设备 ice**：B 的路由表里没有 A 的会话 → 404，拿不到 A 的媒体会话。
- **过期会话**：token 被撤销（模拟换绑/过期），HTTP 走 `authenticated()` 401、WS 走握手守卫 1008，与换绑 binding_version 失效同一语义。
- 实测用可控 FakeAuth 驱动真实授权链，覆盖的是**授权语义与拒绝路径**，不是真库签发流程；真库登录/换绑取证属平台模块既有测试范围。

## 三、直连 vs 代理分段数据（成员 4 提供，成员 1 转述登记）

> 来源：成员 4 于 2026-12-10 本机实测（qwen-flash，FunASR 容器运行中）。非成员 1 复现，以下为如实转述，**不是签收结论**。

| 路径 | P50 | P95 | 说明 |
| --- | --- | --- | --- |
| S1 直连（天气） | 0 ms | 16 ms | 快决策层命中、不走模型；≤200ms 目标达标 |
| S2 模型（讲故事） | 2750 ms | 3265 ms | 整段返回、非流式 |
| TTS 首块（n=5） | — | 954–2734 ms | 8765 整流到文件后整帧下发，"首块"≈"整流" |
| TTS 整流（n=5） | — | 1546–11235 ms | 有一次 11 秒尾部，第二个瓶颈 |
| SDP 直连（n=10） | 5078 ms | 5203 ms | 时间几乎全在 aiortc ICE 收集（固定约 5 秒） |
| SDP 代理（n=10） | — | — | 10/10 在 8 秒预算处返回 `504 RTC_TIMEOUT`，无法取值 |

**未测到**：VAD→ASR final（需真实开口或 WebRTC 客户端）、平板实际出声时延（需目标平板）。成员 4 明确"没测到的不编数"。

## 四、未签收项（顺延，非本次范围）

- **直连 vs 代理签收：仍不签，原因已变**。旧表述"成员 4 无 P50/P95 数据"作废——数据已到位，但代理组 10/10 在 8 秒预算处 `504 RTC_TIMEOUT`（`config.py:59` 默认 8000ms、`runtime.py:343` 抛错、`domain_port.py:65` 映射 504），这组数据**无法支撑"是否启用短效 token 直连"的判断**。成员 4 提出先修代理（`SPEECH_REQUEST_TIMEOUT_MS` 提到 12s，或 8765 只回 host 候选不等全量 ICE 收集），修完重测再交成员 1 签收。本项保持开放，**不预签**。
- **真机 HTTPS**：T1 的 HTTPS 在 `https://127.0.0.1:8000` 实测通过；U7 证书已由 #83（`22f664e`）升级为本地 CA 签发（`ca.pem` + `cert.pem`，`issuer≠subject`，`--ip` 追加局域网 IP），本地 `.env` 已启用 TLS。真机平板装 `ca.pem` + 真机 wss 握手/麦克风权限仍未实测（`SECURITY.md` 未闭合项）。
- **延迟目标差距（仅登记，不当结论）**：AGENTS.md 工程目标为"喊一声到开口 P95 ≤ 2s"。上表 S2 整段 P95 3265ms、TTS 整流最高 11235ms、ICE 收集固定约 5s，叠起来离目标有距离；但这是本机非流式、真机未测，需修代理 + 真机取证后再评估，不在本次签收范围。
