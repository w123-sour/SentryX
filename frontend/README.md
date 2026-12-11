# Shared frontend boundary

前端统一边界（2026-12-11 新版覆盖后更新）。协作仍按共享工作队列认领页面/文件，不按永久所有权分工。

## 架构

- `frontend/web/` — 护工 / 医生 / 家属 / 运营四端后台，**原生 HTML/CSS/JS 单页应用**（Hash 路由 + 角色守卫），零构建，由后端直接挂载在 `/`。
- `frontend/pad/` — 长者平板端（3D 数字人、语音、用药确认、健康采集、听戏看剧），同样零构建；`scripts/build_pad.py` 纯静态复制到 `frontend/pad/dist`，后端挂载在 `/pad`。**改完 pad 源码必须重建 dist**（`python scripts/build_pad.py`，dev.ps1 也会自动重建）。
- 接口纪律：所有请求/响应字段严格对齐 `contracts/openapi.json` 与 `contracts/events.json`；失败渲染错误态/空态，**绝不回退假数据**（旧版 mock.js 已移除）。
- 后端尚未接通的能力（到点推送、超时转单、报告音频等）由各端 `js/features.js` 开关控制，界面标注「暂未实现」；后端接通后把对应开关置 `true` 逐步开放。

## 历史

- 本目录原为 Day04 共享前端（服务端渲染后台 + mock 兜底）。2026-12-11 经独立预览验证后，新版正式覆盖旧版（commit `856782c`），目录名与后端挂载路径保持不变；预览副本 `frontend-next/` 验证完成后已删除。
- 联调工具在 `scripts/`：`preview.py`（plain HTTP 预览/代理，后端开 TLS 时用）、`smoke-test.mjs`（接口冒烟，`node scripts/smoke-test.mjs [port]`）。
- 旧版完整代码保留在 git 历史（覆盖前最后一笔：`b963281`），需要时可整体回退。