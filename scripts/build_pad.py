"""把 frontend/pad 静态复制到 frontend/pad/dist，供 /pad 挂载。

不引入构建工具；dist 已被 .gitignore 的 `dist/` 规则忽略，不会入库。
--production：生产构建，剔除 js/demo-devices.js（演示设备凭证表），
此时 ?device= 不生效（credentials.js 动态 import 失败即忽略），bundle 无明文凭证。

缓存防复发（2026-12-15）：/pad 挂载的是 dist 静态副本，改完源码若不重建，
平板会继续跑旧 JS（#172 打断策略曾因此"看似未生效"）。本脚本在 dist 内
给 index.html 的 js/css 引用和 JS 模块相对 import 统一追加 ?v=<内容指纹>：
内容不变指纹不变（命中缓存），内容一变 URL 必变（浏览器模块缓存必然失效）。
只改 dist 副本，不动源码。
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "pad"
DST = SRC / "dist"

# 静态 import：from './x.js'；动态 import：import('./x.js')
_JS_IMPORT_RE = re.compile(r"(from\s*|import\(\s*)(['\"])(\./[^'\"]+?\.js)\2")
# index.html 里的相对 js/css 引用
_HTML_ASSET_RE = re.compile(r'(src="|href=")((?:js|css)/[^"]+?\.(?:js|css))(")')


def _stamp(dst: Path) -> str:
    """dist 全量内容指纹：内容不变则 URL 不变，利于缓存。"""
    digest = hashlib.sha256()
    for path in sorted(dst.rglob("*"), key=lambda p: p.relative_to(dst).as_posix()):
        if path.is_file():
            digest.update(path.relative_to(dst).as_posix().encode("utf-8"))
            digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def _cache_bust(dst: Path, stamp: str) -> None:
    index = dst / "index.html"
    if index.exists():
        index.write_text(
            _HTML_ASSET_RE.sub(rf"\1\2?v={stamp}\3", index.read_text(encoding="utf-8")),
            encoding="utf-8",
        )
    for js in sorted((dst / "js").glob("*.js")):
        text = js.read_text(encoding="utf-8")
        busted = _JS_IMPORT_RE.sub(rf"\1\2\3?v={stamp}\2", text)
        if busted != text:
            js.write_text(busted, encoding="utf-8")


def build(src: Path, dst: Path, *, production: bool = False) -> str:
    """复制 src→dst 并打缓存指纹，返回指纹。供 CLI 与测试共用。"""
    if not src.is_dir():
        raise SystemExit(f"未找到目录：{src}")
    if dst.exists():
        shutil.rmtree(dst)
    ignored = ["dist", "device-cred.json"] if production else ["dist"]
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(*ignored))
    if production:
        demo = dst / "js" / "demo-devices.js"
        if demo.exists():
            demo.unlink()
    stamp = _stamp(dst)
    _cache_bust(dst, stamp)
    return stamp


def main() -> None:
    parser = argparse.ArgumentParser(description="构建平板静态资源 frontend/pad/dist")
    parser.add_argument(
        "--production",
        action="store_true",
        help="生产构建：剔除演示设备凭证表（demo-devices.js），?device= 不再生效",
    )
    args = parser.parse_args()
    stamp = build(SRC, DST, production=args.production)
    count = sum(1 for path in DST.rglob("*") if path.is_file())
    mode = "生产" if args.production else "演示/开发"
    print(f"pad 已生成：{DST}（{count} 个文件，{mode}构建，v={stamp}）")


if __name__ == "__main__":
    main()
