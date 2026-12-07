## 这个 PR 做了什么

<!-- 一句话说清动机和结果；关联 issue 用 "Closes #123" -->

## 变更类型

- [ ] 新功能
- [ ] 修 bug
- [ ] 重构 / 工程配置
- [ ] 文档

## 自检（本地必跑，四项都要绿）

- [ ] `uv run --extra dev ruff check .`
- [ ] `uv run --extra dev ruff format --check .`
- [ ] `uv run --extra dev mypy`
- [ ] `uv run --extra dev pytest`

## 影响面

- [ ] 改了接口契约（已同步 README / 接口文档）
- [ ] 改了权限或敏感词逻辑（附对应用例）
- [ ] 包含数据库迁移（附 alembic revision id）
- [ ] 涉及 WebRTC / 长连接（说明如何验证）

## 给 Reviewer 的说明

<!-- 重点看哪里、哪里你也不确定、有没有故意留下的 TODO -->
