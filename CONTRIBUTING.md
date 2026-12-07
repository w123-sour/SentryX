# 协作与代码规范

## 分支

| 分支 | 用途 | 保护 |
|---|---|---|
| `main` | 发布分支，只接受来自 `dev` 的合并 | 必须 PR + 四项检查 + 1 approval |
| `dev` | 默认分支，日常开发都往这里提 | 必须 PR + 四项检查 + 1 approval |

功能分支命名：`feat/<简短描述>`、`fix/<简短描述>`、`chore/<简短描述>`。

## 本地环境

```bash
uv sync --extra dev
uv run --extra dev pre-commit install              # 之后每次 commit 自动跑 ruff + mypy
uv run --extra dev pre-commit install --hook-type pre-push   # 覆盖率门禁（配好后生效）
```

Windows 上启动本地环境用 `.\scripts\dev.ps1`；Linux / macOS / Git Bash 用 `bash scripts/dev.sh`。两者都会起容器、等库就绪、跑迁移、起 FastAPI。

**改依赖必须提交 `uv.lock`**：`uv add xxx` 之后 `uv.lock` 会一起变，一起提交；只改 `pyproject.toml` 不更新 lock，CI 的 `UV_FROZEN=1` 会直接失败。

**本机已装 PostgreSQL / Redis 时**：默认端口 5432 / 6379 会被占用，给 `.env` 设 `PG_PORT=15432`、`REDIS_PORT=16379`，并同步改 `DATABASE_URL` / `REDIS_URL` 的端口。

**语音相关任务**：`sherpa-onnx` 等放在 `audio` 可选依赖组，不进主依赖。做 ASR/TTS 前先跑一次性能基线：

```bash
uv sync --extra dev --extra audio
uv run --extra audio python scripts/bench_audio.py
```

模型约 350MB，自动下载到 `.cache/audio-models/`（已 gitignore）。**任何模型权重都不许提交进仓库。**
判定口径与已知坑见 README「语音链路性能自测」。

## 提交前必跑（CI 会重复检查，过不了不能合）

```bash
uv run --extra dev ruff check .
uv run --extra dev ruff format --check .
uv run --extra dev mypy
uv run --extra dev pytest
uv run --extra dev alembic upgrade head --sql > /dev/null   # 迁移脚本能离线生成 SQL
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
4. 至少 1 位协作者 Approve，且四项检查（`lint / typecheck / test / migrations`）全绿，才能 squash merge；
5. 发布时从 `dev` 向 `main` 开 PR。

## 例外

紧急修复也走 PR。`--no-verify` 可以跳过本地钩子，但 CI 拦不住就合不进去；确实需要临时放宽规则时，在 PR 里写明原因，改完立刻补回。
