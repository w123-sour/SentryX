# 协作与代码规范

## 分支

| 分支 | 用途 | 保护 |
|---|---|---|
| `main` | 发布分支，只接受来自 `dev` 的合并 | 必须 PR + 三项检查 + 1 approval |
| `dev` | 默认分支，日常开发都往这里提 | 必须 PR + 三项检查 + 1 approval |

功能分支命名：`feat/<简短描述>`、`fix/<简短描述>`、`chore/<简短描述>`。

## 本地环境

```bash
uv sync --extra dev
uv run --extra dev pre-commit install   # 只需一次，之后每次 commit 自动跑 ruff + mypy
```

## 提交前必跑（CI 会重复检查，过不了不能合）

```bash
uv run --extra dev ruff check .
uv run --extra dev ruff format --check .
uv run --extra dev mypy
uv run --extra dev pytest
```

`ruff format` 会直接改文件，先跑一次 `uv run --extra dev ruff format .` 再提交。

## 规则口径

- **ruff**：`E/F/W/I/UP/B/SIM/RUF`，行宽 100。中文全角标点（RUF001-003）与 FastAPI `Depends` 默认值（B008）已放行。`media.py` 与 `migrations/versions/` 放行 E501。
- **mypy**：`check_untyped_defs` + `disallow_untyped_defs` + 未使用 ignore 报错；不做 `disallow_any_generics` 和 `warn_return_any`（放松档）。新函数必须写类型注解。
- 第三方缺存根（aiortc / pgvector / langgraph / redis / alembic）已在 `pyproject.toml` 里配置 `ignore_missing_imports`，不要用 `# type: ignore` 兜底。

## PR 流程

1. 从 `dev` 切功能分支；
2. 提交信息用 `feat:` / `fix:` / `chore:` / `docs:` 前缀，一句话说清做了什么；
3. 开 PR 到 `dev`，填完整模板（自检四项要真的跑过）；
4. 至少 1 位协作者 Approve，且三项检查全绿，才能 squash merge；
5. 发布时从 `dev` 向 `main` 开 PR。

## 例外

紧急修复也走 PR。`--no-verify` 可以跳过本地钩子，但 CI 拦不住就合不进去；确实需要临时放宽规则时，在 PR 里写明原因，改完立刻补回。
