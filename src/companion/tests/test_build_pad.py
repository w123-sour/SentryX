"""build_pad 缓存指纹回归：dist 引用与模块 import 必须带 ?v=，源码不动。

背景（2026-12-15）：/pad 挂载 dist 静态副本，#172 合入后 dist 未重建，
平板继续跑旧 voice.js（每条新定稿先 cancelSpeech），打断策略"看似未生效"。
重建之外再加内容指纹 query，杜绝浏览器模块缓存导致的同类复发。
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "build_pad.py"


def _build_pad() -> ModuleType:
    existing = sys.modules.get("build_pad")
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location("build_pad", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_pad"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def pad_src(tmp_path: Path) -> Path:
    src = tmp_path / "pad"
    (src / "js").mkdir(parents=True)
    (src / "css").mkdir()
    (src / "index.html").write_text(
        '<link rel="stylesheet" href="css/style.css">\n'
        '<script type="module" src="js/main.js"></script>\n',
        encoding="utf-8",
    )
    (src / "css" / "style.css").write_text("body{}\n", encoding="utf-8")
    (src / "js" / "main.js").write_text(
        "import { createVoice } from './voice.js';\n"
        'import { createPlayer } from "./player.js";\n'
        "const demo = await import('./demo-devices.js');\n",
        encoding="utf-8",
    )
    (src / "js" / "voice.js").write_text(
        "import { openSignaling } from './api.js';\nexport function createVoice(){}\n",
        encoding="utf-8",
    )
    (src / "js" / "player.js").write_text("export function createPlayer(){}\n", encoding="utf-8")
    (src / "js" / "api.js").write_text("export function openSignaling(){}\n", encoding="utf-8")
    (src / "js" / "demo-devices.js").write_text("export default {};\n", encoding="utf-8")
    return src


def test_stamp_applied_to_dist_only(pad_src: Path, tmp_path: Path) -> None:
    mod = _build_pad()
    dst = tmp_path / "dist"
    stamp = mod.build(pad_src, dst)
    assert len(stamp) == 12
    index = (dst / "index.html").read_text(encoding="utf-8")
    assert f'src="js/main.js?v={stamp}"' in index
    assert f'href="css/style.css?v={stamp}"' in index
    main = (dst / "js" / "main.js").read_text(encoding="utf-8")
    assert f"'./voice.js?v={stamp}'" in main
    assert f'"./player.js?v={stamp}"' in main
    assert f"'./demo-devices.js?v={stamp}'" in main
    voice = (dst / "js" / "voice.js").read_text(encoding="utf-8")
    assert f"'./api.js?v={stamp}'" in voice
    # 源码保持零改动
    assert "?v=" not in (pad_src / "index.html").read_text(encoding="utf-8")
    assert "?v=" not in (pad_src / "js" / "main.js").read_text(encoding="utf-8")


def test_stamp_stable_until_content_changes(pad_src: Path, tmp_path: Path) -> None:
    mod = _build_pad()
    dst = tmp_path / "dist"
    first = mod.build(pad_src, dst)
    assert mod.build(pad_src, dst) == first  # 内容不变 → 指纹不变，命中缓存
    (pad_src / "js" / "voice.js").write_text("export const x = 1;\n", encoding="utf-8")
    assert mod.build(pad_src, dst) != first  # 内容一变 → URL 必变，缓存失效


def test_production_drops_demo_credentials(pad_src: Path, tmp_path: Path) -> None:
    mod = _build_pad()
    dst = tmp_path / "dist"
    stamp = mod.build(pad_src, dst, production=True)
    assert not (dst / "js" / "demo-devices.js").exists()
    assert f'src="js/main.js?v={stamp}"' in (dst / "index.html").read_text(encoding="utf-8")
