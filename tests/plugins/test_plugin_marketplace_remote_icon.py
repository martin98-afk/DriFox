# -*- coding: utf-8 -*-
"""插件市场图标的本地选择、远程候选、缓存和真实离屏页面回归。"""

import base64
import threading
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtGui import QColor, QImage

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_marketplace_keyboard import market as market_page  # noqa: F401
from tools.eol_guard import write_text_keep_eol

ROOT = Path(__file__).resolve().parents[2]
market = import_module("plugins.plugin-marketplace.ui.controller")
icons = import_module("plugins.plugin-marketplace.ui._squircle_avatar")
resolve_remote_icon_urls = icons.resolve_remote_icon_urls
_SOURCE = {"source": "github", "repo": "foo/bar"}
_RED = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10" fill="red"/></svg>'


# ── resolve_remote_icon_urls 单元测试 ──────────────────────────────────


def test_resolve_remote_icon_urls_github_with_dict_icon():
    """GitHub + git-subdir + dict icon → 正确拼接 light/dark URL"""

    meta = {
        "name": "breakout",
        "icon": {"light": "icon.svg", "dark": "icon_dark.svg"},
        "source": {
            "type": "git-subdir",
            "url": "https://github.com/martin98-afk/drifox-plugins",
            "ref": "main",
            "path": "plugins/breakout",
        },
    }
    urls = resolve_remote_icon_urls(meta)
    assert urls == {
        "light": "https://raw.githubusercontent.com/martin98-afk/drifox-plugins/main/plugins/breakout/icon.svg",
        "dark": "https://raw.githubusercontent.com/martin98-afk/drifox-plugins/main/plugins/breakout/icon_dark.svg",
    }


def test_resolve_remote_icon_urls_string_icon():
    """string icon → light/dark 使用同一路径"""

    meta = {
        "name": "x",
        "icon": "icon.svg",
        "source": {
            "type": "git-subdir",
            "url": "https://github.com/foo/bar",
            "ref": "main",
            "path": "plugins/x",
        },
    }
    urls = resolve_remote_icon_urls(meta)
    assert urls == {
        "light": "https://raw.githubusercontent.com/foo/bar/main/plugins/x/icon.svg",
        "dark": "https://raw.githubusercontent.com/foo/bar/main/plugins/x/icon.svg",
    }


def test_resolve_remote_icon_urls_url_with_dot_git_suffix():
    """URL 含 .git 后缀应被正确剥离"""

    meta = {
        "name": "x",
        "icon": "icon.svg",
        "source": {
            "type": "git-subdir",
            "url": "https://github.com/foo/bar.git",
            "ref": "v1.0",
            "path": "plugins/x",
        },
    }
    urls = resolve_remote_icon_urls(meta)
    assert urls == {
        "light": "https://raw.githubusercontent.com/foo/bar/v1.0/plugins/x/icon.svg",
        "dark": "https://raw.githubusercontent.com/foo/bar/v1.0/plugins/x/icon.svg",
    }


def test_resolve_remote_icon_urls_non_git_subdir_returns_none():
    """source.type != 'git-subdir' → None（不识别 url 类型市场）"""

    meta = {
        "name": "x",
        "icon": "icon.svg",
        "source": {
            "type": "url",
            "url": "https://raw.githubusercontent.com/foo/bar/main/.claude-plugin/marketplace.json",
        },
    }
    assert resolve_remote_icon_urls(meta) is None


def test_resolve_remote_icon_urls_non_github_returns_none():
    """非 GitHub 来源 → None（如 gitlab.com、自托管等）"""

    meta = {
        "name": "x",
        "icon": "icon.svg",
        "source": {
            "type": "git-subdir",
            "url": "https://gitlab.com/foo/bar.git",
            "ref": "main",
            "path": "plugins/x",
        },
    }
    assert resolve_remote_icon_urls(meta) is None


def test_resolve_remote_icon_urls_no_icon_field_returns_candidates():
    """无 icon 字段 → 返回 assets/ 候选列表（claudecode 约定）"""

    meta = {
        "name": "x",
        "source": {
            "type": "git-subdir",
            "url": "https://github.com/foo/bar",
            "ref": "main",
            "path": "plugins/x",
        },
    }
    urls = resolve_remote_icon_urls(meta)
    assert urls is not None, "无 icon 字段时也应返回候选列表"
    assert isinstance(urls["light"], list), "候选列表应为 list"
    assert urls["light"][0] == ("https://raw.githubusercontent.com/foo/bar/main/plugins/x/assets/icon.svg")


def test_resolve_remote_icon_urls_no_source_returns_none():
    """无 source 字段 → None（无法构造 URL）"""

    meta = {"name": "x", "icon": "icon.svg"}
    assert resolve_remote_icon_urls(meta) is None


def test_resolve_remote_icon_urls_dict_with_only_light():
    """dict icon 只含 light → dark 用 light 兜底"""

    meta = {
        "name": "x",
        "icon": {"light": "icon.svg"},
        "source": {
            "type": "git-subdir",
            "url": "https://github.com/foo/bar",
            "ref": "main",
            "path": "plugins/x",
        },
    }
    urls = resolve_remote_icon_urls(meta)
    assert urls == {
        "light": "https://raw.githubusercontent.com/foo/bar/main/plugins/x/icon.svg",
        "dark": "https://raw.githubusercontent.com/foo/bar/main/plugins/x/icon.svg",
    }


def test_resolve_remote_icon_urls_with_real_drifox_cache():
    """端到端：从 .drifox 实际缓存读取 breakout 插件数据，验证 URL 可构造"""

    cache_path = ROOT / ".drifox" / "cache" / "marketplaces" / "drifox-official.json"
    if not cache_path.exists():
        pytest.skip("marketplace cache not present, skipping integration check")
    import json

    data = json.loads(cache_path.read_text(encoding="utf-8"))
    breakout = next(p for p in data["plugins"] if p["name"] == "breakout")
    urls = resolve_remote_icon_urls(breakout)
    assert urls is not None
    for theme in ("light", "dark"):
        assert urls[theme].endswith(f"/plugins/breakout/{breakout['icon'][theme]}")
    assert urls["light"].startswith("https://raw.githubusercontent.com/martin98-afk/drifox-plugins/main/")


# ── claudecode 兼容测试 ──────────────────────────────────


def test_resolve_remote_icon_urls_claude_github_source():
    """claudecode source: {source: github, repo} → raw URL 可构造"""

    meta = {
        "name": "airtable",
        "icon": "assets/icon.svg",
        "source": {"source": "github", "repo": "Airtable/skills", "ref": "main"},
    }
    urls = resolve_remote_icon_urls(meta)
    assert urls == {
        "light": "https://raw.githubusercontent.com/Airtable/skills/main/assets/icon.svg",
        "dark": "https://raw.githubusercontent.com/Airtable/skills/main/assets/icon.svg",
    }


def test_resolve_remote_icon_urls_claude_url_source():
    """claudecode source: {source: url, url: git 仓库} → raw URL 可构造"""

    meta = {
        "name": "endorlabs",
        "icon": "assets/logo.png",
        "source": {"source": "url", "url": "https://github.com/endorlabs/ai-plugins.git"},
    }
    urls = resolve_remote_icon_urls(meta)
    assert urls == {
        "light": "https://raw.githubusercontent.com/endorlabs/ai-plugins/main/assets/logo.png",
        "dark": "https://raw.githubusercontent.com/endorlabs/ai-plugins/main/assets/logo.png",
    }


def test_resolve_remote_icon_urls_claude_relative_source_with_marketplace():
    """claudecode 相对路径 source（./plugins/xxx）+ 市场源 github → 仓库可反推"""

    meta = {
        "name": "claude-md-manager",
        "source": "./plugins/claude-md-manager",
        "_marketplace_source": {
            "source": "github",
            "repo": "wshobson/agents",
            "ref": "main",
        },
    }
    urls = resolve_remote_icon_urls(meta)
    assert urls is not None
    assert urls["light"][0] == (
        "https://raw.githubusercontent.com/wshobson/agents/main/plugins/claude-md-manager/assets/icon.svg"
    )


def test_resolve_remote_icon_urls_non_github_still_none():
    """无 GitHub 仓库信息时仍返回 None（避免乱拼 URL）"""

    meta = {
        "name": "x",
        "source": {
            "source": "url",
            "url": "https://gitlab.com/foo/bar.git",
        },
    }
    assert resolve_remote_icon_urls(meta) is None


@pytest.fixture
def local_market(tmp_path, monkeypatch, qapp):
    monkeypatch.setattr(icons, "_icon_cache_dir", lambda: tmp_path / "icons")
    fetch = Mock(side_effect=AssertionError("图标测试未声明下载"))
    installer = SimpleNamespace(get_installed_map=dict, get_status_map=dict, get_manifest_map=dict)
    monkeypatch.setattr(market, "get_installer", lambda: installer)
    monkeypatch.setattr(market, "get_marketplace_manager", lambda: SimpleNamespace(_http_get=fetch))
    monkeypatch.setattr(market, "_is_dark", lambda: False)
    monkeypatch.setattr(
        market, "find_local_plugin_path", lambda name: tmp_path / name if (tmp_path / name).is_dir() else None
    )
    monkeypatch.setattr(market, "_drifox_dir", lambda: tmp_path)
    return fetch


@pytest.fixture
def controller(local_market, monkeypatch):
    ctl = market.MarketplaceController()
    monkeypatch.setattr(ctl, "_sources_payload", list)
    monkeypatch.setattr(ctl, "_records_payload", list)
    return ctl


def _red_svg(path):
    write_text_keep_eol(path, _RED)


def _png(path, width=8, height=8):
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    assert image.save(str(path), "PNG")


def _red_image(uri):
    assert uri.startswith("data:image/")
    image = QImage.fromData(base64.b64decode(uri.partition(",")[2]))
    assert not image.isNull()
    assert image.pixelColor(image.width() // 2, image.height() // 2).name() == "#ff0000"
    return image


def test_compressed_icon_caps_pixel_size_and_preserves_aspect(tmp_path):
    path = tmp_path / "large.png"
    _png(path, 2048, 1024)
    assert path.stat().st_size < market._ICON_MAX_BYTES
    image = _red_image(market._icon_data_uri(path))
    assert (image.width(), image.height()) == (128, 64)


def test_small_animated_icon_keeps_all_frames(tmp_path):
    from PIL import Image

    path = tmp_path / "animated.gif"
    frames = [Image.new("RGB", (200, 200), color) for color in ("red", "blue")]
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=100, loop=0)
    assert path.stat().st_size < market._ICON_MAX_BYTES
    mime, _, encoded = market._icon_data_uri(path).partition(",")
    assert mime == "data:image/gif;base64"
    assert base64.b64decode(encoded) == path.read_bytes()


@pytest.mark.parametrize("replace", [False, True])
def test_large_icon_decodes_once_off_thread_and_respects_refresh(
    controller, local_market, tmp_path, qtbot, monkeypatch, replace
):
    """后台缩放中重复的快照不重新提交，刷新后旧图不能覆盖新清单。"""
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir()
    _png(plugin_dir / "icon.png", 2048, 1024)
    release = threading.Event()
    started = threading.Event()
    decode = market._icon_bitmap

    def hold_worker(*args):
        if threading.current_thread() is not threading.main_thread():
            started.set()
            release.wait(4)
        return decode(*args)

    worker = Mock(side_effect=hold_worker)
    monkeypatch.setattr(market, "_icon_bitmap", worker)
    controller._render_plugins([{"name": "demo", "source": _SOURCE}])
    if replace:
        # 未安装时下载失败，随后安装的本地大图仍须正常显示。
        controller._icons_failed.add(("demo", "light"))
    try:
        assert not controller.snapshot()["plugins"][0]["icon"]
        qtbot.waitUntil(started.is_set, timeout=2000)
        assert not controller.snapshot()["plugins"][0]["icon"]
        if replace:
            _red_svg(plugin_dir / "icon.svg")
            controller._refresh_local_state()
            assert controller.snapshot()["plugins"][0]["icon"].startswith("data:image/svg+xml;")
    finally:
        release.set()
    qtbot.waitUntil(lambda: not controller._icons_fetching)
    uri = controller.snapshot()["plugins"][0]["icon"]
    if replace:
        assert uri.startswith("data:image/svg+xml;")
    else:
        image = _red_image(uri)
        assert (image.width(), image.height()) == (128, 64)
    worker.assert_called_once()
    local_market.assert_not_called()


def test_remote_cache_prefers_declared_image_type(controller):
    directory = icons._icon_cache_dir()
    directory.mkdir()
    _red_svg(directory / "demo__light.svg")
    _png(directory / "demo__light.png")
    meta = {"name": "demo", "source": _SOURCE, "icon": "logo.png"}
    assert controller._icon_for(meta, "demo").startswith("data:image/png;base64,")


def test_missing_local_icon_does_not_repeat_disk_probes_or_block_download(
    tmp_path, controller, local_market, qtbot, monkeypatch
):
    """文件为空时保持占位，按已有探测结果启动远程下载。"""
    (tmp_path / "demo").mkdir()
    write_text_keep_eol(tmp_path / "demo" / "icon.svg", "")
    local_market.side_effect = [SimpleNamespace(content=_RED.encode())]
    meta = {"name": "demo", "source": _SOURCE, "icon": "icon.svg"}
    lookup = Mock(wraps=market._resolve_local_icon)
    monkeypatch.setattr(market, "_resolve_local_icon", lookup)
    assert not controller._plugin_payload(meta)["icon"]
    controller._kickoff_icons([meta])
    qtbot.waitUntil(lambda: not controller._icons_fetching)
    assert local_market.call_count == lookup.call_count == 1
    _red_image(controller._plugin_payload(meta)["icon"])


@pytest.mark.parametrize("ext", ["svg", "png"])
def test_remote_ignores_invalid_first_candidate(controller, local_market, qtbot, ext):
    invalid = b"<html>empty</html>" if ext == "svg" else b"\x89PNG\r\n\x1a\n"
    local_market.side_effect = [SimpleNamespace(content=invalid), SimpleNamespace(content=_RED.encode())]
    controller._icons_fetching.add(("demo", "light"))
    candidates = [f"https://example.invalid/a.{ext}", "https://example.invalid/b.svg"]
    controller._fetch_icon_worker("demo", "light", candidates)
    qtbot.waitUntil(lambda: not controller._icons_fetching)
    assert local_market.call_count == 2
    assert (icons._icon_cache_dir() / "demo__light.svg").read_text() == _RED


def _without_download(controller, fetch, meta):
    payload = controller._plugin_payload(meta)
    controller._kickoff_icons([meta])
    assert not controller._icons_fetching
    fetch.assert_not_called()
    _red_image(payload["icon"])
    return payload["icon"]


def test_plugin_icon_widget_local_priority(tmp_path, controller, local_market):
    plugin_dir = tmp_path / "demo"
    plugin_dir.mkdir()
    _red_svg(plugin_dir / "icon.svg")
    cache = icons._icon_cache_dir()
    cache.mkdir()
    write_text_keep_eol(cache / "demo__light.svg", _RED.replace("red", "blue"))
    _without_download(controller, local_market, {"name": "demo", "icon": "icon.svg", "source": _SOURCE})


def test_plugin_icon_widget_local_assets_resolution(tmp_path, controller, local_market):
    assets = tmp_path / "airtable" / "assets"
    assets.mkdir(parents=True)
    _red_svg(assets / "icon.svg")
    _without_download(controller, local_market, {"name": "airtable", "source": _SOURCE})


def test_plugin_icon_widget_remote_cache_hit(controller, local_market):
    cache = icons._icon_cache_dir()
    cache.mkdir()
    _red_svg(cache / "cached-plugin__light.svg")
    themed = {"light": "icon.svg", "dark": "icon_dark.svg"}
    uri = _without_download(controller, local_market, {"name": "cached-plugin", "icon": themed, "source": _SOURCE})
    assert uri.startswith("data:image/svg+xml;base64,")


@pytest.mark.parametrize("dark", [False, True])
def test_plugin_icon_widget_cache_hit_png(controller, local_market, monkeypatch, dark):
    """单图清单优先指定扩展名，缺失时仍能跨主题复用旧 PNG 缓存。"""
    monkeypatch.setattr(market, "_is_dark", lambda: dark)
    cache = icons._icon_cache_dir()
    cache.mkdir()
    _png(cache / "png-plugin__light.png")
    meta = {"name": "png-plugin", "icon": {"light": "icon.svg"}, "source": _SOURCE}
    uri = _without_download(controller, local_market, meta)
    assert uri.startswith("data:image/png;base64,")


@pytest.mark.parametrize("shared", [True, False])
def test_remote_cache_respects_distinct_themes(controller, local_market, monkeypatch, qtbot, shared):
    cache = icons._icon_cache_dir()
    cache.mkdir()
    _red_svg(cache / "shared__light.svg")
    monkeypatch.setattr(market, "_is_dark", lambda: True)
    icon = {"light": "icon.svg", "dark": "icon.svg" if shared else "dark.svg"}
    meta = {"name": "shared", "icon": icon, "source": _SOURCE}
    if shared:
        _without_download(controller, local_market, meta)
    else:
        local_market.side_effect = [SimpleNamespace(content=_RED.encode())]
        assert not controller._plugin_payload(meta)["icon"]
        controller._kickoff_icons([meta])
        qtbot.waitUntil(lambda: not controller._icons_fetching)
        local_market.assert_called_once_with(resolve_remote_icon_urls(meta)["dark"], timeout=8, follow_redirects=True)
        _red_image(controller._plugin_payload(meta)["icon"])


def test_plugin_icon_widget_resolve_url_helper_integration(controller, local_market, qtbot):
    """空缓存首帧给缩写，下载后刷新同一插件的图标。"""
    meta = {
        "name": "online-plugin",
        "icon": {"light": "icon.svg", "dark": "icon_dark.svg"},
        "source": {
            "type": "git-subdir",
            "url": "https://github.com/foo/bar",
            "ref": "main",
            "path": "plugins/online-plugin",
        },
    }
    urls = resolve_remote_icon_urls(meta)
    assert urls is not None
    local_market.side_effect = [SimpleNamespace(content=_RED.encode())]
    original = controller._plugin_payload(meta)
    assert not original["icon"] and original["initial"] == "OP"
    with qtbot.waitSignal(controller.changed, timeout=3000):
        controller._kickoff_icons([meta])
        assert ("online-plugin", "light") in controller._icons_fetching
    local_market.assert_called_once_with(urls["light"], timeout=8, follow_redirects=True)
    assert not controller._icons_fetching
    _red_image(controller._plugin_payload(meta)["icon"])


@pytest.mark.parametrize("dark", [False, True])
def test_plugin_icon_widget_remote_urls_candidates_format(controller, local_market, monkeypatch, qtbot, tmp_path, dark):
    """候选列表按顺序下载，单 URL 只请求一次。"""
    base = "https://raw.githubusercontent.com/foo/bar/main/assets/"
    light = [base + "icon.svg", base + "logo.png"]
    urls = {"light": light, "dark": base + "icon_dark.svg"}
    monkeypatch.setattr(market, "resolve_remote_icon_urls", lambda _: urls)
    monkeypatch.setattr(market, "_is_dark", lambda: dark)
    _png(tmp_path / "logo.png")
    if dark:
        local_market.side_effect = [SimpleNamespace(content=_RED.encode())]
    else:
        local_market.side_effect = [OSError(), SimpleNamespace(content=(tmp_path / "logo.png").read_bytes())]
    meta = {"name": "cand"}
    controller._kickoff_icons([meta])
    qtbot.waitUntil(lambda: not controller._icons_fetching)
    assert [call.args[0] for call in local_market.call_args_list] == ([urls["dark"]] if dark else light)
    _red_image(controller._plugin_payload(meta)["icon"])


@pytest.fixture
def displayed_icons(local_market, request, qtbot):
    """用正式快照、JS 和样式表展示一张缓存图标和一张无图标卡片。"""
    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    page, js, _ = request.getfixturevalue("market_page")
    cache = icons._icon_cache_dir()
    cache.mkdir()
    _red_svg(cache / "cached__light.svg")
    page._ctl._render_plugins(
        [
            {"name": "cached", "source": _SOURCE, "icon": "icon.svg"},
            {"name": "local-two"},
        ]
    )
    qtbot.waitUntil(lambda: js("!!document.querySelector('.mk-card[data-name=cached] .mk-ic img')"))
    js("""
        window.probe_icon = document.querySelector('.mk-card[data-name=cached] .mk-ic');
        window.probe_avatar = document.querySelector('.mk-card[data-name=local-two] .mk-ic');
        window.probe_size = n => [n.offsetWidth, n.offsetHeight];
    """)
    local_market.assert_not_called()
    return page, js


def test_marketplace_large_image_replaces_initials_in_focused_card(
    displayed_icons, tmp_path, qtbot, monkeypatch, local_market
):
    """后台图标到达时更新原卡片，保持焦点、比例和布局。"""
    page, js = displayed_icons
    # 公用键盘样例禁用了图标调度，此处启用真实队列，网络仍由 local_market 拦截。
    monkeypatch.setattr(page._ctl, "_kickoff_icons", type(page._ctl)._kickoff_icons.__get__(page._ctl))
    js("window.probe_card = probe_avatar.closest('.mk-card'); probe_card.focus()")
    plugin_dir = tmp_path / "local-two"
    plugin_dir.mkdir()
    _png(plugin_dir / "icon.png", 2048, 1024)
    page._ctl._refresh_local_state()
    qtbot.waitUntil(lambda: js("probe_card.querySelector('img')?.naturalWidth === 128"))
    assert js("document.activeElement === probe_card")
    assert js("probe_card.querySelector('img').naturalHeight") == 64
    assert js("probe_size(probe_card.querySelector('img'))") == [36, 36]
    local_market.assert_not_called()


def test_plugin_icon_widget_no_source_shows_avatar(displayed_icons):
    _, js = displayed_icons
    assert js("!probe_avatar.querySelector('img') && probe_avatar.textContent === 'LT'")
    assert js("!!probe_avatar.style.background && getComputedStyle(probe_avatar).color === 'rgb(255, 255, 255)'")


def test_plugin_icon_widget_icon_size_override(displayed_icons):
    """图片随容器缩放，修改字号不会覆盖卡片尺寸。"""
    _, js = displayed_icons
    js("probe_icon.style.fontSize = '14px'")
    assert js("probe_size(probe_icon.firstChild)") == [36, 36]
    js("probe_icon.style.width = probe_icon.style.height = '48px'")
    assert js("probe_size(probe_icon.firstChild)") == [48, 48]
    js("probe_icon.style.width = probe_icon.style.height = '1.7em'")
    assert js("Math.trunc(probe_icon.firstChild.getBoundingClientRect().width)") == 23


def test_plugin_icon_widget_set_icon_size_runtime(displayed_icons):
    _, js = displayed_icons
    assert js("probe_size(probe_avatar)") == [36, 36]
    js("probe_avatar.style.width = probe_avatar.style.height = '48px'")
    assert js("probe_size(probe_avatar)") == [48, 48]
    js("probe_avatar.style.width = probe_avatar.style.height = ''; probe_avatar.classList.add('big')")
    assert js("probe_size(probe_avatar)") == [42, 42]


def test_plugin_icon_widget_avatar_size_matches_svg_size(displayed_icons, qtbot):
    page, js = displayed_icons
    assert js("probe_size(probe_avatar)") == js("probe_size(probe_icon.firstChild)") == [36, 36]
    x, y, width, height = js("""(() => {
        const r = probe_icon.getBoundingClientRect();
        return [r.left + r.width / 2, r.top + r.height / 2, innerWidth, innerHeight];
    })()""")

    def red_center():
        image = page.view.grab().toImage()
        if image.isNull():
            return False
        return (
            image.pixelColor(round(x * image.width() / width), round(y * image.height() / height)).name() == "#ff0000"
        )

    qtbot.waitUntil(red_center)
    for name in ("cached", "local-two"):
        js(f"document.querySelector('.mk-card[data-name={name}]').click()")
        qtbot.waitUntil(lambda: js("!!document.querySelector('.mk-drawer.open .mk-ic.big')"))
        assert js("probe_size(document.querySelector('.mk-drawer.open .mk-ic.big'))") == [42, 42]
        if name == "cached":
            assert js("probe_size(document.querySelector('.mk-drawer.open .mk-ic.big img'))") == [42, 42]
        else:
            assert js("document.querySelector('.mk-drawer.open .mk-ic.big').textContent") == "LT"
        js("document.querySelector('.mk-drawer.open .mk-dhead button').click()")
        qtbot.waitUntil(lambda: js("!document.querySelector('.mk-drawer.open')"))
