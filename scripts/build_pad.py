"""把 frontend/pad 静态复制到 frontend/pad/dist，供 /pad 挂载。

不引入构建工具；dist 已被 .gitignore 的 `dist/` 规则忽略，不会入库。
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "pad"
DST = SRC / "dist"


def main() -> None:
    if not SRC.is_dir():
        raise SystemExit(f"未找到目录：{SRC}")
    if DST.exists():
        shutil.rmtree(DST)
    shutil.copytree(SRC, DST, ignore=shutil.ignore_patterns("dist"))
    count = sum(1 for path in DST.rglob("*") if path.is_file())
    print(f"pad 已生成：{DST}（{count} 个文件）")


if __name__ == "__main__":
    main()
