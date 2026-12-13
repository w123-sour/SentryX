#!/usr/bin/env python3
"""前端独立预览/代理服务器（仅标准库，不改后端代码）。

后端开 TLS 时，用它在本地提供 plain HTTP 入口（接口/WS 自动转发到 HTTPS 后端），
方便浏览器预览与冒烟脚本直连。

用法（在仓库根目录）：
    python scripts/preview.py                 # http://127.0.0.1:8010
    python scripts/preview.py --port 8020
    python scripts/preview.py --backend 127.0.0.1:8000 --tls   # 后端开了 TLS 时
    python scripts/preview.py --host 0.0.0.0  # 局域网平板访问

路由：
    /pad、/pad/*            → frontend/pad/（长者平板端源码，零构建）
    其余静态路径             → frontend/web/（四端后台，SPA 兜底 index.html）
    /api/ /rtc/ /ws/ /stream/ /healthz /metrics /health/ /docs /openapi.json /redoc
                            → 原样转发到后端（含 WebSocket；Origin 改写为后端源以过白名单）

Cookie 说明：device_session 带 Secure 属性，Chrome/Edge 视 localhost 为可信源，
http://127.0.0.1:8010 下可正常种下；局域网 IP 访问时 WS 可能受限，建议本机预览。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import mimetypes
import re
import ssl
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parents[1] / "frontend"
WEB = ROOT / "web"
PAD = ROOT / "pad"

BACKEND_PREFIXES = (
    "/api/",
    "/rtc/",
    "/ws/",
    "/stream/",
    "/health/",
    "/healthz",
    "/metrics",
    "/docs",
    "/openapi.json",
    "/redoc",
)

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("application/octet-stream", ".vrm")
mimetypes.add_type("video/mp4", ".mp4")

STATUS_TEXT = {200: "OK", 404: "Not Found", 403: "Forbidden", 500: "Internal Server Error"}


def http_response(status: int, body: bytes, ctype: str) -> bytes:
    head = (
        f"HTTP/1.1 {status} {STATUS_TEXT.get(status, '')}\r\n"
        f"Content-Type: {ctype}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Cache-Control: no-store\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    return head + body


def module_mtime(file: Path, seen: set[Path] | None = None) -> int:
    """模块图最大 mtime：只改 avatar.js 也要让入口 main.js 的版本号变化，
    否则浏览器沿用缓存的旧入口响应体（里面还是裸 import），永远拿旧模块。"""
    seen = seen if seen is not None else set()
    if file in seen or not file.is_file():
        return 0
    seen.add(file)
    newest = int(file.stat().st_mtime)
    for ref in re.findall(
        r"(?:from\s*|import\s*\(\s*)['\"](\.\.?/[^'\"]+\.js)['\"]", file.read_text("utf-8")
    ):
        newest = max(newest, module_mtime((file.parent / ref).resolve(), seen))
    return newest


def bust_assets(body: bytes, base: Path) -> bytes:
    """给 index.html 的本地 src/href 挂 mtime 版本号。

    部分浏览器/内嵌壳对同 URL 资源有忽略 no-store 的缓存层，改完 js/css 仍拿旧文件；
    版本号随文件修改时间变化，保证重载即新。只处理本地相对引用，不动外链与锚点。
    """
    text = body.decode("utf-8")

    def repl(m: re.Match[str]) -> str:
        attr, ref = m.group(1), m.group(2)
        path = ref.split("?")[0]
        if path.startswith(("http:", "https:", "data:", "//", "#")):
            return m.group(0)
        target = (base / path).resolve()
        if not target.is_file():
            return m.group(0)
        return f'{attr}="{path}?v={module_mtime(target)}"'

    return re.sub(r'(src|href)="([^"]+)"', repl, text).encode("utf-8")


def bust_imports(body: bytes, base: Path) -> bytes:
    """给 JS 的相对 import 挂 mtime 版本号。

    index.html 的版本号覆盖不到模块图：main.js 里 import './avatar.js' 仍是裸 URL，
    浏览器模块缓存会一直拿旧文件。逐条挂版本号后，改任何模块重载即新。
    """
    text = body.decode("utf-8")

    def repl(m: re.Match[str]) -> str:
        head, quote, ref = m.group(1), m.group(2), m.group(3)
        target = (base / ref).resolve()
        if not target.is_file():
            return m.group(0)
        return f"{head}{quote}{ref}?v={module_mtime(target)}{quote}"

    pattern = r"(from\s*|import\s*\(\s*)(['\"])(\.\.?/[^'\"]+\.js)\2"
    return re.sub(pattern, repl, text).encode("utf-8")


def serve_static(path: str) -> bytes:
    clean = unquote(urlparse(path).path)
    if clean in ("/pad", "/pad/"):
        file = PAD / "index.html"
    elif clean.startswith("/pad/"):
        file = (PAD / clean[len("/pad/") :]).resolve()
        if not str(file).startswith(str(PAD.resolve())):
            return http_response(403, b"forbidden", "text/plain")
        if not file.is_file():
            file = PAD / "index.html"
    else:
        rel = clean.lstrip("/") or "index.html"
        file = (WEB / rel).resolve()
        if not str(file).startswith(str(WEB.resolve())):
            return http_response(403, b"forbidden", "text/plain")
        if not file.is_file():
            file = WEB / "index.html"  # SPA 兜底
    if not file.is_file():
        return http_response(404, b"not found", "text/plain")
    body = file.read_bytes()
    if file.name == "index.html":
        body = bust_assets(body, file.parent)
    elif file.suffix == ".js":
        body = bust_imports(body, file.parent)
    ctype = mimetypes.guess_type(str(file))[0] or "application/octet-stream"
    if ctype.startswith("text/") or ctype in ("text/javascript", "application/json"):
        ctype += "; charset=utf-8"
    return http_response(200, body, ctype)


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        with contextlib.suppress(ConnectionError, OSError):
            writer.close()


async def proxy_head(
    head: bytes,
    backend_host: str,
    backend_port: int,
    use_tls: bool,
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
) -> None:
    """改写 Origin/Host 后转发请求头，随后双向盲管道（兼容 WebSocket Upgrade 与请求体）。"""
    backend_origin = f"{'https' if use_tls else 'http'}://{backend_host}:{backend_port}"
    lines = head.split(b"\r\n")
    out = []
    for line in lines:
        low = line.lower()
        if low.startswith(b"origin:"):
            out.append(f"Origin: {backend_origin}".encode())
        elif low.startswith(b"host:"):
            out.append(f"Host: {backend_host}:{backend_port}".encode())
        else:
            out.append(line)
    new_head = b"\r\n".join(out)
    ssl_ctx = None
    if use_tls:
        ssl_ctx = ssl.create_default_context()
        ssl_ctx.check_hostname = False
        ssl_ctx.verify_mode = ssl.CERT_NONE
    try:
        up_reader, up_writer = await asyncio.open_connection(
            backend_host, backend_port, ssl=ssl_ctx
        )
    except OSError:
        client_writer.write(
            http_response(
                500, "后端不可达：请确认 uvicorn 已启动".encode(), "text/plain; charset=utf-8"
            )
        )
        await client_writer.drain()
        client_writer.close()
        return
    up_writer.write(new_head)
    await up_writer.drain()
    await asyncio.gather(
        pipe(client_reader, up_writer),
        pipe(up_reader, client_writer),
    )


async def handle(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    backend_host: str,
    backend_port: int,
    use_tls: bool,
) -> None:
    try:
        head = await asyncio.wait_for(client_reader.readuntil(b"\r\n\r\n"), timeout=30)
    except (TimeoutError, asyncio.IncompleteReadError, ConnectionError):
        client_writer.close()
        return
    try:
        request_line = head.split(b"\r\n", 1)[0].decode("latin-1")
        parts = request_line.split()
        path = parts[1] if len(parts) >= 2 else "/"
    except (UnicodeDecodeError, IndexError):
        client_writer.close()
        return
    if any(path == p.rstrip("/") or path.startswith(p) for p in BACKEND_PREFIXES):
        await proxy_head(head, backend_host, backend_port, use_tls, client_reader, client_writer)
        return
    try:
        client_writer.write(serve_static(path))
        await client_writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        with contextlib.suppress(ConnectionError, OSError):
            client_writer.close()


async def main() -> None:
    ap = argparse.ArgumentParser(description="frontend 独立预览/代理")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8010)
    ap.add_argument("--backend", default="127.0.0.1:8000", help="后端 host:port")
    ap.add_argument("--tls", action="store_true", help="后端使用 HTTPS/WSS")
    args = ap.parse_args()
    bhost, _, bport = args.backend.partition(":")
    bport = int(bport or (443 if args.tls else 8000))

    server = await asyncio.start_server(
        lambda r, w: handle(r, w, bhost, bport, args.tls),
        args.host,
        args.port,
    )
    print(f"新版前端预览：http://{args.host}:{args.port}/        （四端后台）")
    print(f"长者平板端：  http://{args.host}:{args.port}/pad/?device=pad_demo_01")
    print(f"联调面板：    http://{args.host}:{args.port}/pad/?device=pad_demo_02&debug=1")
    scheme = "https" if args.tls else "http"
    print(f"接口转发到：  {scheme}://{bhost}:{bport}（原 frontend/ 不受影响）")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
