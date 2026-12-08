# 成员 4 Day02 环境接入与 L3 取证

- 日期：2026-12-08
- 执行人：成员 4
- 分支：`feat/voice-day02-l3-probe`
- 状态：**门禁 1 未通过（课堂工程与镜像缺失）**；L3 探针本身已通过假服务自测

## 1. 环境与版本

| 项 | 实际值 | 取证方式 |
| --- | --- | --- |
| Docker | `29.9.3` | `docker info --format '{{.ServerVersion}}'` |
| FunASR 镜像 | 本机不存在 | `docker images` 无 funasr 条目 |
| 容器 | 未运行 | `docker ps` 为空 |
| 宿主端口 10095 / 10096 | 均未监听 | `Test-NetConnection` 两项均为 False |
| 课堂 asr 工程 | 本机路径不存在 | `Test-Path d:\2605\14.项目实战\kangban\asr` 为 False |
| companion Python | 3.12.8 | `.venv\Scripts\python.exe --version` |
| `websockets` | 17.4 | 已由 `uvicorn[standard]` 传递引入 |
| 探针音频 | 未生成 | 需本人录制固定短句后转码 |

## 2. 启动步骤（待现场补全）

课堂工程与镜像到位后，按第 6 节步骤 1 执行，并在此补：

```powershell
# 实际启动命令、工作目录、端口映射
```

结果：自带页面双向呼叫 [待测]，截图路径 [待补]。

## 3. 唤醒词「小伴」

- 是否独立可用：**待现场确认**
- 依据：《康伴语音能力接入教学指南》只描述 TEN-VAD/FSMN-VAD，未出现 KWS 模型
- 预判：大概率不可用；若确认不可用，短期采用按键开麦，G1 报备

## 4. 信令标识结论

待课堂工程可运行后填写：

- 对端是否支持自定义字段：
- `call_id` 的传递方式：
- `turn_id` 的分配与回传方式：
- 对 Day03 代理层的影响：

## 5. 服务间鉴权事实

待课堂工程可运行后填写：

- 不带 Authorization 请求结果：
- 带错误 token 请求结果：
- 结论：课堂服务 [强制/不强制] 校验 Bearer

## 6. L3 探针

### 6.1 假服务自测（已完成）

| 场景 | 结果 |
| --- | --- |
| 正常 `2pass-offline` | `PASS 1 ms text=测试一二三` |
| 1.5 s 音频 + 1.6 s 推理 + `--realtime` | `PASS 3114 ms` |
| 漏写 scheme | `FAIL 地址不合法`，exit 2 |
| HTTP 404 端口 | `FAIL 握手失败：InvalidMessage`，exit 1 |
| 只回 online / 直接关闭 | `FAIL 连接被服务端关闭`，exit 1 |
| 8 kHz 音频 | `FAIL 采样率必须为 16000`，exit 2 |

### 6.2 真实 FunASR（待现场）

```text
<现场 PASS 输出与耗时>
```

## 7. 未决与风险

| 项 | 影响 | 下一步 |
| --- | --- | --- |
| FunASR 镜像未拉取（约 2 GB） | 无法做真实 L3 | 提前 `docker pull` |
| 课堂工程路径不存在 | 无法验证唤醒、信令、鉴权 | 获取工程后补第 2–5 节 |
| 探针音频未生成 | 真实探针无法执行 | 本人录制"测试一二三"并转 16 kHz |
| 实际 TLS scheme 未知 | `wss`/`ws` 选错会连接失败 | 先用 `curl -vk` 或自带页面确认 |
