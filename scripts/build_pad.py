"""把 frontend/pad 静态复制到 frontend/pad/dist，供 /pad 挂载。

不引入构建工具；dist 已被 .gitignore 的 `dist/` 规则忽略，不会入库。
--production：生产构建，剔除 js/demo-devices.js（演示设备凭证表），
此时 ?device= 不生效（credentials.js 动态 import 失败即忽略），bundle 无明文凭证。
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "pad"
DST = SRC / "dist"


def main() -> None:
    parser = argparse.ArgumentParser(description="构建平板静态资源 frontend/pad/dist")
    parser.add_argument(
        "--production",
        action="store_true",
        help="生产构建：剔除演示设备凭证表（demo-devices.js），?device= 不再生效",
    )
    args = parser.parse_args()

    if not SRC.is_dir():
        raise SystemExit(f"未找到目录：{SRC}")
    if DST.exists():
        shutil.rmtree(DST)
    ignored = ["dist", "device-cred.json"] if args.production else ["dist"]
    shutil.copytree(SRC, DST, ignore=shutil.ignore_patterns(*ignored))
    if args.production:
        demo = DST / "js" / "demo-devices.js"
        if demo.exists():
            demo.unlink()
    count = sum(1 for path in DST.rglob("*") if path.is_file())
    mode = "生产" if args.production else "演示/开发"
    print(f"pad 已生成：{DST}（{count} 个文件，{mode}构建）")


if __name__ == "__main__":
    main()
