# -*- coding: utf-8 -*-
"""插件市场 icon 加载回归测试

覆盖迁移到 Web 页面后丢失的链路：
- 超过 64KB 的本地 / 缓存图标不能静默丢弃
- 深色主题缺少 icon_dark.* 时回退浅色图标
- 未安装插件的远程 icon 通过代理拉取并落缓存
"""

import base64
import io
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent.parent
MARKETPLACE = ROOT / "plugins" / "plugin-marketplace"
if str(MARKETPLACE) not in sys.path:
    sys.path.insert(0, str(MARKETPLACE))

from ui import controller as controller_mod


def _png_bytes(size: int) -> bytes:
    """生成超过指定体积的合法 PNG（用高熵随机像素防压缩）"""
    import random
    from PIL import Image

    side = max(64, int((size / 3) ** 0.5))
    rng = random.Random(42)
    data = bytes(rng.randrange(256) for _ in range(side * side * 3))
    img = Image.frombytes("RGB", (side, side), data)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _new_ctl(monkeypatch, plugins=None):
    from ui.controller import MarketplaceController
    from ui.installer import PluginInstaller
    from ui.marketplace_manager import MarketplaceSourceManager

    monkeypatch.setattr(MarketplaceSourceManager, "get_sources", lambda self: [])
    monkeypatch.setattr(
        MarketplaceSourceManager,
        "fetch_marketplace",
        lambda self, src, force=False: {"name": "", "plugins": []},
    )
    monkeypatch.setattr(PluginInstaller, "get_installed_map", lambda self, use_cache=True: {})
    monkeypatch.setattr(PluginInstaller, "get_status_map", lambda self, use_cache=True: {})
    ctl = MarketplaceController()
    if plugins is not None:
        ctl._plugin_data = plugins
        ctl._render_plugins(plugins)
    return ctl


def test_large_local_icon_is_not_dropped(monkeypatch, tmp_path):
    """本地超过 64KB 的图标必须缩放后下发，不能返回空"""
    raw = _png_bytes(110 * 1024)
    assert len(raw) > 64 * 1024
    plugin_dir = tmp_path / "big-icon"
    plugin_dir.mkdir()
    (plugin_dir / "icon.png").write_bytes(raw)
    meta = {"name": "big-icon", "icon": {"light": "icon.png", "dark": "icon.png"}}
    monkeypatch.setattr(controller_mod, "_drifox_dir", lambda: tmp_path)
    monkeypatch.setattr(controller_mod, "find_local_plugin_path", lambda name: plugin_dir)

    uri = controller_mod._icon_data_uri(plugin_dir / "icon.png")
    assert uri.startswith("data:image/png;base64,")
    assert len(base64.b64decode(uri.split(",", 1)[1])) <= 64 * 1024


def test_dark_theme_falls_back_to_light_icon(monkeypatch, tmp_path):
    """深色缺 icon_dark.* 时回退浅色图标，而不是显示缩写头像"""
    plugin_dir = tmp_path / "light-only"
    plugin_dir.mkdir()
    (plugin_dir / "icon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    meta = {"name": "light-only"}
    monkeypatch.setattr(controller_mod, "_drifox_dir", lambda: tmp_path)
    monkeypatch.setattr(controller_mod, "find_local_plugin_path", lambda name: plugin_dir)

    path = controller_mod._resolve_local_icon(plugin_dir, meta, dark=True)
    assert path is not None and path.name == "icon.svg"


def test_dark_cache_falls_back_to_light_cache(monkeypatch, tmp_path):
    """深色缓存缺失时回退 light 缓存文件"""
    cache = tmp_path / "cache" / "plugin_icons"
    cache.mkdir(parents=True)
    (cache / "demo__light.svg").write_text("<svg/>", encoding="utf-8")
    import ui.installer as installer_mod

    monkeypatch.setattr(installer_mod, "_drifox_dir", lambda: tmp_path)
    meta = {
        "name": "demo",
        "source": {"type": "git-subdir", "url": "https://github.com/foo/bar", "path": "plugins/demo"},
    }
    hit = controller_mod._resolve_cached_remote_icon("demo", meta, dark=True)
    assert hit is not None and hit.name == "demo__light.svg"


def test_snapshot_icon_for_large_local_plugin(monkeypatch, tmp_path):
    """快照侧：已安装插件的大图标不为空"""
    raw = _png_bytes(110 * 1024)
    plugin_dir = tmp_path / "big-plugin"
    plugin_dir.mkdir()
    (plugin_dir / "icon.png").write_bytes(raw)
    meta = {"name": "big-plugin", "icon": {"light": "icon.png", "dark": "icon.png"}}
    monkeypatch.setattr(controller_mod, "_drifox_dir", lambda: tmp_path)
    monkeypatch.setattr(controller_mod, "find_local_plugin_path", lambda name: plugin_dir)
    ctl = _new_ctl(monkeypatch, [meta])
    snap = ctl.snapshot()
    assert snap["plugins"][0]["icon"].startswith("data:image/png;base64,")


def test_remote_icon_download_uses_proxy_and_caches(monkeypatch, tmp_path):
    """远程 icon 通过代理改写 URL 拉取并写缓存，随后快照即可读到"""
    import ui.installer as installer_mod

    cache = tmp_path / "cache" / "plugin_icons"
    monkeypatch.setattr(installer_mod, "_drifox_dir", lambda: tmp_path)
    monkeypatch.setattr(controller_mod, "_drifox_dir", lambda: tmp_path)
    monkeypatch.setattr(controller_mod, "find_local_plugin_path", lambda name: None)

    svg = b"<svg xmlns='http://www.w3.org/2000/svg'/>"
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        assert url.startswith("https://ghfast.top/https://raw.githubusercontent.com/"), url

        class Resp:
            content = svg

            def raise_for_status(self):
                pass

        return Resp()

    import httpx

    monkeypatch.setattr(httpx, "get", fake_get)

    class FakeProxy:
        enabled = True
        mode = "prefix"
        address = "https://ghfast.top/"

        def rewrite_url(self, url):
            return f"https://ghfast.top/{url.lstrip('/')}"

        def http_proxy_address(self):
            return ""

        def httpx_kwargs(self):
            return {}

    monkeypatch.setattr(controller_mod, "get_proxy_config", lambda: FakeProxy())
    meta = {
        "name": "remote-demo",
        "icon": {"light": "icon.svg", "dark": "icon.svg"},
        "source": {
            "type": "git-subdir",
            "url": "https://github.com/foo/bar",
            "path": "plugins/remote-demo",
            "ref": "main",
        },
    }
    ctl = _new_ctl(monkeypatch, [meta])
    ctl._kickoff_icons([meta])
    deadline = time.time() + 2.0
    while time.time() < deadline and not (cache / "remote-demo__light.svg").is_file():
        from PyQt5.QtWidgets import QApplication

        app = QApplication.instance()
        if app:
            app.processEvents()
        time.sleep(0.01)

    assert calls, "必须发起远程 icon 请求"
    assert (cache / "remote-demo__light.svg").read_bytes() == svg
    assert ctl.snapshot()["plugins"][0]["icon"].startswith("data:image/svg+xml;base64,")
