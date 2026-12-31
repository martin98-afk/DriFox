"""插件市场搜索与图标调度。所有数据来自临时目录或内存清单。"""

from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_marketplace_keyboard import market as market_page  # noqa: F401
from tools.eol_guard import write_text_keep_eol as write

market = import_module("plugins.plugin-marketplace.ui.controller")
avatar = import_module("plugins.plugin-marketplace.ui._squircle_avatar")


@pytest.fixture
def ctl(monkeypatch, tmp_path, qapp):
    status = {}
    local = SimpleNamespace(
        get_status_map=lambda: status,
        get_installed_map=lambda: dict.fromkeys(status, "1"),
        get_manifest_map=lambda: {},
    )
    monkeypatch.setattr(market, "get_installer", lambda: local)
    monkeypatch.setattr(market, "_drifox_dir", lambda: tmp_path)
    monkeypatch.setattr(market, "_is_dark", lambda: False)
    monkeypatch.setattr(market, "detect_system_proxy", lambda: None)
    monkeypatch.setattr(avatar, "_icon_cache_dir", lambda: tmp_path / "icons")
    instance = market.MarketplaceController()
    monkeypatch.setattr(instance, "_sources_payload", list)
    monkeypatch.setattr(instance, "_records_payload", list)
    return instance


def test_featured_resolves_only_visible_cards_and_does_not_refilter_on_icon(ctl, monkeypatch):
    plugins = [{"name": f"p{i}", "categories": ["tool"]} for i in range(90)]
    ctl._render_plugins(plugins)
    probe = Mock(return_value=None)
    monkeypatch.setattr(market, "find_local_plugin_path", probe)
    snap = ctl.snapshot()
    assert len(snap["matched"]) == 90
    assert {call.args[0] for call in probe.call_args_list} == {p["name"] for p in snap["plugins"]}
    ctl.set_view({"filter": "all", "query": "p"})
    scan = Mock(wraps=ctl._recompute_view)
    monkeypatch.setattr(ctl, "_recompute_view", scan)
    ctl.load_more()
    assert len(ctl.snapshot()["plugins"]) == 48
    ctl._on_icons_fetched("p42", "light")
    ctl.snapshot()
    scan.assert_not_called()


def test_version_unchanged_refreshes_display_name_filter_and_metadata(ctl):
    data = {"name": "sample", "version": "2", "categories": ["tool"]}
    ctl._render_plugins([data])
    ctl.set_view({"query": "新标题", "active_tags": ["ui"]})
    assert not ctl.snapshot()["matched"]
    ctl._render_plugins([{**data, "display_name": {"zh": "新标题"}, "categories": ["ui"], "downloads": 42}])
    snap = ctl.snapshot()
    assert snap["matched"] == ["sample"]
    assert snap["plugins"][0]["downloads"] == 42
    assert snap["tag_counts"] == {"ui": 1}
    assert snap["explore"][0]["tag"] == "ui"


def test_snapshots_do_not_probe_system_proxy_until_proxy_tab(ctl, monkeypatch):
    detect = Mock(return_value="http://127.0.0.1:1111")
    monkeypatch.setattr(market, "detect_system_proxy", detect)
    ctl.snapshot()
    ctl.set_view({"query": "test"})
    ctl.snapshot()
    detect.assert_not_called()
    ctl.set_view({"tab": "proxy"})
    assert ctl.snapshot()["proxy"]["system_proxy"] == detect.return_value


def test_local_fields_survive_background_scan_and_market_arrival(ctl, monkeypatch, tmp_path, qtbot):
    metadata = '{"name":"sample","platforms":["windows"],"min_host_version":"9999.0.0","icon":"logo.svg"}'
    root = tmp_path / "sample"
    manifest = root / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, metadata)
    monkeypatch.setattr(market, "find_local_plugin_path", lambda name: root)
    market.get_installer().get_status_map()["sample"] = "enabled"
    ctl._refresh_local_state()
    ctl.set_view({"filter": "installed"})
    initial = ctl.snapshot()["plugins"]
    assert initial[0]["min_host_version"] == "9999.0.0"
    ctl._refresh_row_states()
    qtbot.waitUntil(lambda: not ctl._rs_running)
    assert ctl.snapshot()["plugins"] == initial
    ctl._refresh_row_states()
    ctl._rs_fetch_thread.join(timeout=3)
    ctl._render_plugins([{"name": "sample", "version": "2"}])
    qtbot.waitUntil(lambda: not ctl._rs_running)
    snap = ctl.snapshot()
    assert snap["matched"] == snap["updates"] == ["sample"]
    assert not snap["plugins"][0]["local_only"]


def test_icon_arrival_preserves_other_icons_and_opposite_inflight_theme(ctl, monkeypatch):
    read = Mock(return_value="data:demo")
    monkeypatch.setattr(market, "_icon_data_uri", read)
    ctl._icon_for({}, "keep")
    ctl._icon_for({}, "sample")
    ctl._icons_fetching.update({("sample", "dark"), ("sample", "light")})
    ctl._on_icons_fetched("sample", "light")
    assert ctl._icons_fetching == {("sample", "dark")}
    ctl._icon_for({}, "keep")
    ctl._icon_for({}, "sample")
    assert read.call_count == 3


def test_distinct_theme_does_not_reuse_wrong_icon(ctl, tmp_path):
    icons = tmp_path / "icons"
    icons.mkdir()
    write(icons / "p__light.svg", "<svg/>")
    meta = {"source": {"source": "github", "repo": "org/local"}, "icon": {"light": "l.svg", "dark": "d.svg"}}
    assert market._resolve_cached_remote_icon("p", meta, dark=True) is None
    shared = {**meta, "icon": "shared.svg"}
    assert market._resolve_cached_remote_icon("p", shared, dark=True) == icons / "p__light.svg"


def test_icon_workers_are_bounded_and_failures_release_slots(ctl, monkeypatch, qtbot):
    jobs = []
    monkeypatch.setattr(
        market, "threading", SimpleNamespace(Thread=lambda **kw: SimpleNamespace(start=lambda: jobs.append(kw)))
    )
    monkeypatch.setattr(market, "find_local_plugin_path", lambda name: None)
    monkeypatch.setattr(market, "get_marketplace_manager", lambda: SimpleNamespace(_http_get=Mock(side_effect=OSError)))
    entries = [{"name": f"icon{i}", "source": {"source": "github", "repo": "org/local"}} for i in range(120)]
    ctl._kickoff_icons(entries)
    assert 0 < len(jobs) < 120
    first = jobs.pop(0)
    count = len(jobs)
    first["target"](*first["args"])
    qtbot.waitUntil(lambda: len(jobs) > count)
    assert ("icon0", "light") not in ctl._icons_fetching
    ctl._kickoff_icons([])
    for job in list(jobs):
        job["target"](*job["args"])
    qtbot.waitUntil(lambda: not ctl._icons_fetching)


def test_all_market_paths_are_stable_across_cwd_changes(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[2] / ".drifox"
    monkeypatch.delenv("DRIFOX_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    for name in ("installer", "marketplace_manager", "proxy", "records"):
        assert import_module(f"plugins.plugin-marketplace.ui.{name}")._drifox_dir() == root


def test_frozen_macos_market_path_uses_generic_application_support(monkeypatch, tmp_path):
    from PyQt5.QtCore import QStandardPaths

    paths = import_module("plugins.plugin-marketplace.ui.paths")
    monkeypatch.delenv("DRIFOX_DATA_DIR", raising=False)
    monkeypatch.setattr(paths, "sys", SimpleNamespace(frozen=True, platform="darwin"))
    directory = Mock(return_value=str(tmp_path))
    monkeypatch.setattr(QStandardPaths, "writableLocation", directory)
    assert paths._drifox_dir() == tmp_path / "Drifox" / ".drifox"
    directory.assert_called_once_with(QStandardPaths.StandardLocation.GenericDataLocation)


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_pagination_and_icon_update_preserve_focused_card(market_page, qtbot, monkeypatch):
    page, js, _ = market_page
    ctl = page._ctl
    monkeypatch.setattr(market, "get_installer", lambda: SimpleNamespace(get_installed_map=dict, get_status_map=dict))
    ctl._render_plugins([{"name": f"entry{i}", "categories": ["tool"]} for i in range(60)])
    ctl.set_view({"filter": "all"})
    qtbot.waitUntil(lambda: js("document.querySelectorAll('.mk-card').length") == 24)
    js("window.kept = document.querySelector('.mk-card'); window.kept.focus()")
    ctl.load_more()
    qtbot.waitUntil(lambda: js("document.querySelectorAll('.mk-card').length") == 48)
    assert js("document.activeElement === window.kept && window.kept.isConnected")
    svg = "data:image/svg+xml,%3Csvg%20xmlns='http://www.w3.org/2000/svg'%20width='1'%20height='1'/%3E"
    monkeypatch.setattr(ctl, "_icon_for", lambda p, name: svg if name == "entry0" else "")
    ctl.changed.emit()
    qtbot.waitUntil(lambda: js("!!document.querySelector('.mk-card img')"))
    assert js("document.activeElement === window.kept && !!window.kept.querySelector('img')")


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_parallel_progress_reaches_every_featured_copy(market_page, qtbot):
    page, js, _ = market_page
    ctl = page._ctl
    for p in ctl._all_plugins:
        p["categories"] = ["ui", "tool"]
        ctl._active_tasks[p["name"]] = {"kind": "update", "name": p["name"], "busy_text": "传输"}
    ctl.reshuffle_explore()
    qtbot.waitUntil(lambda: js("document.querySelectorAll('.mk-card .mk-sub').length") == 4)
    for name in ("local-one", "local-two"):
        ctl.progress.emit({"name": name, "progress": 0.75, "busy_text": "传输"})
    qtbot.waitUntil(
        lambda: js("Array.from(document.querySelectorAll('.mk-card .mk-sub'), n => n.textContent)") == ["传输 75%"] * 4,
        timeout=3000,
    )


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_state_changes_coalesce_and_defer_while_hidden(market_page, qtbot, monkeypatch):
    page, _, _ = market_page
    snap = Mock(wraps=page._ctl.snapshot)
    monkeypatch.setattr(page._ctl, "snapshot", snap)
    for _ in range(8):
        page._ctl.changed.emit()
    qtbot.waitUntil(lambda: bool(snap.call_count))
    assert snap.call_count == 1
    page.hide()
    page._ctl.changed.emit()
    qtbot.wait(10)
    assert snap.call_count == 1
    page.show()
    qtbot.waitUntil(lambda: snap.call_count == 2)


def test_oversized_svg_ignored_without_reading_all_bytes(tmp_path, monkeypatch):
    icon = tmp_path / "oversized.svg"
    write(icon, " " * (market._ICON_SVG_MAX_BYTES + 1))
    read = Mock(wraps=icon.open)
    monkeypatch.setattr(Path, "open", read)
    assert market._icon_data_uri(icon) == ""
    read.assert_not_called()


@pytest.fixture
def local_scan(tmp_path, monkeypatch):
    installer = import_module("plugins.plugin-marketplace.ui.installer")
    monkeypatch.setattr(installer, "_drifox_dir", lambda: tmp_path)
    inst = installer.PluginInstaller()
    inst._system_dir = tmp_path / "builtin"
    monkeypatch.setattr(inst, "_non_disableable_names", lambda: {"core"})
    monkeypatch.setattr(inst, "_load_disabled_names", lambda: {"disabled"})
    monkeypatch.setattr(market, "get_installer", lambda: inst)
    for folder, name in (
        ("plugins", "mine"),
        ("plugins-disabled", "held"),
        ("builtin", "mine"),
        ("builtin", "core"),
        ("builtin", "disabled"),
    ):
        file = tmp_path / folder / name / ".drifox-plugin" / "plugin.json"
        file.parent.mkdir(parents=True)
        write(file, '{"version":"1"}')
    return inst


def test_local_status_and_versions_share_user_manifest_scan(local_scan, monkeypatch):
    reads = []
    read = Path.read_text

    def track(path, *args, **kwargs):
        if path.name == "plugin.json" and path.is_relative_to(local_scan._plugins_dir.parent):
            reads.append(path)
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", track)
    local_scan.invalidate_installed_cache()
    assert local_scan.get_installed_map() == dict.fromkeys(("mine", "held", "core", "disabled"), "1")
    assert local_scan.get_status_map() == {
        "mine": "enabled",
        "held": "disabled",
        "core": "system",
        "disabled": "builtin_disabled",
    }
    assert len(reads) == len(set(reads)) == 4


def test_manual_refresh_during_background_scan_bypasses_local_ttl(ctl, local_scan, monkeypatch, qtbot):
    monkeypatch.setattr(market, "get_marketplace_manager", lambda: SimpleNamespace(get_sources=list))
    ctl._refresh_local_state()
    assert ctl._version_map["mine"] == "1"
    ctl._refresh_row_states()
    ctl._rs_fetch_thread.join(timeout=3)
    write(local_scan._plugins_dir / "mine" / ".drifox-plugin" / "plugin.json", '{"version":"2"}')
    ctl.refresh(force=True)
    qtbot.waitUntil(lambda: not ctl._rs_running and not ctl._loading)
    assert ctl._version_map["mine"] == "2"
