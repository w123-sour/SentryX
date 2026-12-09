# 项目文档

成员开发时先读 [PRD](./PRD.md)，再读自己的手册。**新队友先跑 [QUICKSTART.md](./QUICKSTART.md)，把应用起起来再看业务。**

| 成员 | 开发手册 |
| --- | --- |
| 1 | [平台、账号与权限](./development/member-01-platform.md) |
| 2 | [对话、快决策与评测](./development/member-02-dialogue.md) |
| 3 | [提醒、健康与工单](./development/member-03-care.md) |
| 4 | [实时语音与设备接入](./development/member-04-voice.md) |
| 5 | [记忆、片库与家属服务](./development/member-05-services.md) |

## 排期、契约与验收

- [十天开发执行手册](./delivery-plan.md)供负责人排期和集成验收。
- [接口契约](../contracts/README.md)由代码生成并通过 CI 校验，包含 OpenAPI、WS 事件 Schema 和联调样例。
- 拿到实际验收证据后再建立 `docs/acceptance/`，记录提交号、设备配置和脱敏统计。录音、凭据和模型权重留在本地。
