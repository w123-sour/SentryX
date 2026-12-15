# 平板局域网 HTTPS 自助指南（U7 方案 A · dev_https.ps1）

> 适用：MVP 单社区部署的开发/演示环境。让平板或成员电脑在同一局域网内以"平板端"身份打开 `/pad/`，
> 浏览器放行麦克风（安全上下文），语音信令走 `wss://` 同 origin。
> 不改动 `dev.ps1` / `config.py` / `main.py`；入口脚本 `scripts/dev_https.ps1`，制证脚本 `scripts/make_dev_cert.py`（Day05 已有）。
> 备选路线 A0（Android＋USB 调试）：`adb reverse tcp:8000 tcp:8000` 后开 `https://127.0.0.1:8000/pad/`，不装证书不开防火墙，见 U7 计划 v1.1。

## 1. 原理一句话

浏览器只允许在**安全上下文**里开麦克风：`https://` 或 `http(s)://127.0.0.1` 算安全，`http://192.168.x.x` 不算。
方案 A 用"本地 CA＋含局域网 IP SAN 的服务器证书"把局域网地址变成受信任 HTTPS；客户端装一次 `ca.pem`（或在证书警告页点一次"继续访问"）即可。
服务端只暴露 companion 一个 TLS 端口（默认 8443）；8765 信令与 FunASR 保持只绑回环，不出本机。

## 2. 角色与前提

- **服务端 PC**（跑 companion/8765/FunASR 的那台）：Windows＋PowerShell 7＋Docker Desktop＋uv；仓库 clone 后跑 `.\scripts\dev.ps1 -NoApp` 即自动完成 .env/依赖/权重/容器/迁移/种子（详见 §4）。
- **客户端**（当平板用的设备）：与服务端同一局域网；浏览器 Chrome/Edge（Android/iPad 亦可）；能安装 CA 或愿意点一次证书警告。
- 证书与私钥**每台服务端机器各自生成**，产物在 `deploy/dev-tls/`（.gitignore 已忽略，禁止提交私钥）。

## 3. 本机（服务端）首次跑通

1. 起依赖与信令（不起 app）：`.\scripts\dev.ps1 -NoApp`
   （PostgreSQL/Redis/FunASR 容器＋8765 自建信令＋建表；若已起过可跳过。）
2. 起 TLS 入口：`.\scripts\dev_https.ps1`
   脚本自动：缺证书则制证（SAN 自动带本机所有局域网 IPv4）→ 建防火墙入站规则（仅专用网络；非管理员会打印手动命令）→ 注入 `SIGNALING_ORIGINS`（回环＋本端口＋各局域网 IP）→ 前台启动 companion 于 8443。
3. 防火墙若提示需管理员：开一个**管理员 PowerShell** 执行打印出的 `New-NetFirewallRule ...` 一次即可（规则名 `SentryX Dev HTTPS 8443`）。
4. 自测：本机浏览器开 `https://127.0.0.1:8443/pad/`（证书警告点继续，或把 `deploy/dev-tls/ca.pem` 导入"受信任的根证书颁发机构"）。
5. 平板/他人访问：`https://<服务端局域网IP>:8443/pad/`（IP 见脚本启动打印或 `ipconfig`）。
6. 只绑指定网卡（更收敛，可选）：`.\scripts\dev_https.ps1 -BindHost <该网卡IPv4>`。

停止：前台 `Ctrl+C`。8000 的普通开发入口不受影响（可同时跑 `dev.ps1` 的 app 于 8000）。

## 4. 其他人新机器 · 当服务端（自己 PC 起服务给别人连）

拉分支后**不能零配置直接用**：IP、CA、私钥、防火墙都是每台机器各自的。按序执行：

0. 前置一次性安装：Git、PowerShell 7、uv（`winget install astral-sh.uv`）、Docker Desktop（启动等就绪）。不需要 Node（pad dist 由 `scripts/build_pad.py` 构建）。
1. `git clone <repo> && git checkout dev`（或含本脚本的分支）。
2. **直接 `.\scripts\dev.ps1 -NoApp`**：自动从 .env.example 生成 .env 并随机 SECRET_KEY、补语音/声纹键、`uv sync --extra dev --extra tts --extra audio`、按固定 sha256 下载 CAMPPlus 权重、起容器、构建 pad dist、迁移、写教学种子。无需手工先跑 uv sync；若手动同步必须带全三个 extra（裸 sync 或只 --extra dev 会卸掉其余 extra 依赖）。
3. 可选改 .env：真实大模型回复填 S2_PROVIDER/S2_API_KEY/S2_BASE_URL/S2_MODEL（不填＝兜底话术，见 docs/QUICKSTART.md）；端口冲突改 PG_PORT/REDIS_PORT。Key 不入库。
4. `.\scripts\dev_https.ps1`（制证用**他自己机器**的局域网 IP；防火墙按提示管理员执行一次）。
5. 把**他自己**的 `deploy/dev-tls/ca.pem` 发给要连他的客户端（公钥部分，可安全分享；`ca-key.pem`/`key.pem` 绝不外发、不入库）。
6. 客户端开 `https://<他的IP>:8443/pad/`。

## 5. 其他人新机器 · 当客户端（连别人的服务当平板端）

不需要 clone 仓库，只需信任＋登录：

1. 信任服务端 CA（二选一）：
   - 安装 `ca.pem`：Windows 双击→"受信任的根证书颁发机构"；Android 设置→安全→安装 CA 证书；iPad 装描述文件后到 设置→通用→关于本机→证书信任设置 开"完全信任"。
   - 或首次访问时在证书警告页点"继续访问"（之后 https 仍为安全上下文，麦克风可用）。
2. 开 `https://<服务端IP>:8443/pad/`，允许麦克风。
3. 设备登录（演示种子）：`pad_demo_01/reg-pad-01`（单人间）、`pad_demo_02`（双人间）、`pad_demo_03`（无绑定）。
   **同一 device_id 只允许一个活跃会话**：第二处登录会顶号（4001）踢掉先登的；并行当平板请各用不同 device_id。

## 5.1 演示话术预生成（TTS 缓存）

8765 合成缓存键 = `sha256(f"{voice}:{脱敏后文本}")`（先过 `sanitize_for_tts` 再算键，与运行时逐字一致），目录 `deploy/tts_cache/`（gitignore 不入库）。
演示前跑：`uv run --frozen --extra tts python scripts/pregen_tts.py [长者名...] [--text 动态句]`
（41 条固定句内置含规则层固定回复与 #157 片库澄清句；认领句按名字补；药名/时间动态句用 --text 追加）。命中缓存首包毫秒级（单轮实测 45ms）；
未预生成动态句走实时合成、方差大（P95 曾 20s），现场不要裸演示长动态句。输出 `masked=N` 为剂量/手机号/年份出网脱敏的设计行为，非错误。
多轮会话注意：8765 每连接串行合成，前一句实时合成会拖住同连接后续缓存句（F4 队头阻塞，待裁决）；演示稳态＝单轮固定句台词。
操作全流程见 `docs/development/demo-ops-guide.md`。
## 6. 取证清单（演示/验收留痕）

- `/pad/` HTTP 200；`/ws/signaling/<device_id>` WebSocket 101（Origin 为 `https://<IP>:8443`）；
- 麦克风授权成功；cookie `device_session` 存在；唤醒→ASR final→TTS 播放闭环；
- 记录：证书 SAN 与有效期、服务端 IP、平板型号/浏览器版本、防火墙规则名；建议落 `docs/acceptance/` 当日验收文档。

## 7. 故障排查

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 证书错误/名字不匹配 | DHCP 换了 IP，SAN 失配 | `.\scripts\dev_https.ps1 -RegenCert`；客户端**重装 ca.pem** |
| WS 被拒（1008/403） | Origin 不在白名单 | 用 dev_https.ps1 启动（自动注入）；或 .env `SIGNALING_ORIGINS` 追加 `https://<IP>:8443` 后重启 |
| 局域网连不上、本机自测正常 | 防火墙未放行/Profile 为公用 | 管理员执行脚本打印的 New-NetFirewallRule；网络设为"专用" |
| 麦克风按钮灰/拒授权 | 非安全上下文（用了 http://IP） | 改用 https://IP:8443 或 127.0.0.1 |
| 语音 503/1008 | .env 语音 token 空＝语音显式关闭；或 FunASR 未起 | 填 token；`.\scripts\dev.ps1 -NoApp` |
| 登录后被踢（4001） | 同 device_id 顶号 | 各客户端用不同 device_id |
| 8443 被占用 | 旧实例未停 | Ctrl+C 旧实例或换 `-Port` |

## 8. 安全收尾（演示结束必做）

1. 客户端卸载 ca.pem 信任（Windows 证书管理器删除；Android 设置→安全→加密与凭据→清除凭据/删用户 CA；iPad 删描述文件）。
   根 CA 能签"被所有装过它的设备信任"的任意证书，留着＝长期后门。
2. 服务端：`Remove-NetFirewallRule -DisplayName 'SentryX Dev HTTPS 8443'`；停 8443 实例。
3. 私钥红线：`deploy/dev-tls/ca-key.pem`、`key.pem` 不入库、不外发（.gitignore 已护）；`ca.pem` 仅团队内分享。
4. 8765/FunASR/声纹保持回环绑定；Compose 若把 8765 映射到 0.0.0.0 与"只绑本机"口径偏差，归成员 1 处理。
5. dev-token/registration_token 仅本地演示用途，不上公网。

## 9. 与 U7 计划的关系

本脚本即 U7 v1.1 方案 A 的落地实现（8443 独立入口、不碰 dev.ps1）；v1.1 中 mkcert 为等价替代工具，本项目统一用仓库内 `make_dev_cert.py`，不引外部二进制。
执行闸门仍按 SECURITY.md §五.3 设备清单与成员 1 的 Origin/部署确认走；真机取证批次（T11）以本指南为操作底本。