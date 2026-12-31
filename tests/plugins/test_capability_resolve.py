# -*- coding: utf-8 -*-
"""caps_for / pool_for —— 无 ctx 场景取能力的统一入口。

覆盖三件事：
1. 授权仍按 manifest 声明裁剪（不因为走 caps_for 就拿到声明外的能力）
2. host 解析：插件绑定窗口 > 活跃窗口（后台线程不再恒 host=None）
3. surface 推断：plugins/<name>/tools/ 与 hooks/ 下的调用走 tool surface
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def reg(monkeypatch):
    """干净的能力注册表 + 已注册 provider 的 bootstrap 就绪态。

    不手工 register provider：caps_for 内部会调 ensure_registered，若 bootstrap
    _READY 为 False 它会把真实 provider 注册进来（与生产一致），这里只保证
    从干净状态开始、结束后还原。
    """
    from drifox_zero.capabilities import bootstrap
    from plugins.extension_host.capabilities import resolve
    from drifox_zero.capabilities.registry import CapabilityRegistry

    resolve.reset_hosts()
    CapabilityRegistry.reset_instance()
    bootstrap.reset_bootstrap()
    yield CapabilityRegistry.get_instance()
    resolve.reset_hosts()
    CapabilityRegistry.reset_instance()
    bootstrap.reset_bootstrap()


def _fake_pm(monkeypatch, caps, api_version=2):
    """让 PluginManager.get_plugin 返回指定 manifest。"""
    from plugins.extension_host.managers import plugin_manager

    info = SimpleNamespace(
        manifest={"capabilities": caps, "api_version": api_version},
        path=str(_ROOT / "plugins" / "demo"),
    )
    monkeypatch.setattr(plugin_manager.PluginManager, "get_plugin", lambda self, name: info, raising=False)


def _fake_window(workdir="", session_id=""):
    """带 window.current / session.read 所需字段的替身窗口。

    真实 provider 只 getattr 若干字段，故 SimpleNamespace 足够。
    """
    return SimpleNamespace(
        _window_id="win-1",
        _current_project="demo",
        _current_workdir={"demo": workdir},
        _current_session_id=session_id,
        backend=SimpleNamespace(get_current_session=lambda: None),
        session_manager=None,
    )


@pytest.fixture()
def fake_tm(monkeypatch):
    """让 window.current provider 的 TabManagerWindow 单例解析返回假窗口。"""
    from plugins.qt_frontend.capabilities import ui_core
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    # set_main_widget 还会登记窗口 ID。还原主窗口后，测试替身不能继续充当其它插件的备用窗口。
    monkeypatch.setattr(UIPluginRegistry.get_instance(), "_window_main_widgets", {})
    holder = {}

    def _install(win):
        holder["win"] = win
        monkeypatch.setattr(ui_core, "_resolve_tab_window", lambda: win, raising=False)

    yield _install
    holder.clear()


def test_declared_capability_resolves_with_bound_host(reg, fake_tm, monkeypatch):
    from plugins.extension_host.capabilities import resolve

    _fake_pm(monkeypatch, ["window.current"])
    tm = SimpleNamespace(get_current_window=lambda: _fake_window(workdir="/tmp/proj"))
    fake_tm(tm)
    resolve.note_host("demo", _fake_window(workdir="/tmp/proj"))

    snap = resolve.caps_for("window.current", plugin="demo")()
    assert snap is not None
    assert snap["workdir"] == "/tmp/proj"


def test_undeclared_capability_returns_none(reg, monkeypatch):
    """声明裁剪依然生效：没声明就拿不到（不是抛异常，是 None）。"""
    from plugins.extension_host.capabilities import resolve

    _fake_pm(monkeypatch, ["window.current"])
    resolve.note_host("demo", _fake_window(session_id="s-1"))

    assert resolve.caps_for("session.read", plugin="demo") is None


def test_host_binding_used_for_host_bound_capability(reg, fake_tm, monkeypatch):
    """input.read 这类吃 host 的能力：必须拿到 note_host 登记的窗口，而非活跃窗口。

    这是 caps_for 相对旧样板（host=None）的实质修正：后台线程终于能摸到窗口。
    """
    from plugins.extension_host.capabilities import resolve

    _fake_pm(monkeypatch, ["input.read"])
    bound = _fake_window()
    bound.input_area = SimpleNamespace(toPlainText=lambda: "来自绑定窗口")
    resolve.note_host("demo", bound)

    read = resolve.caps_for("input.read", plugin="demo")
    assert read is not None
    assert read()["text"] == "来自绑定窗口"


def test_window_current_prefers_host_over_active(reg, fake_tm, monkeypatch):
    """window.current 必须回答 host 窗口快照；tm 选中窗口仅作无 host 时的兜底。

    回归：浮动卡开在窗口 A，用户切到标签 B——记忆/工作台页面曾读到 B 窗口
    的项目（旧 provider 无视 host，恒取 tm.get_current_window）。
    """
    from plugins.extension_host.capabilities import resolve

    _fake_pm(monkeypatch, ["window.current"])
    win_a = _fake_window(workdir="/proj-a", session_id="s-a")
    win_b = _fake_window(workdir="/proj-b", session_id="s-b")
    fake_tm(SimpleNamespace(get_current_window=lambda: win_b))
    resolve.note_host("demo", win_a)

    snap = resolve.caps_for("window.current", plugin="demo")()
    assert snap is not None
    assert snap["workdir"] == "/proj-a"
    assert snap["session_id"] == "s-a"


def test_window_current_ignores_non_window_host(reg, fake_tm, monkeypatch):
    """host 是带 _window_id 但无 backend 的容器假窗口（如 __global__ 容器）时，
    必须视为无效回退 tm 当前选中——只看 _window_id 会拿到空快照串错窗口。
    """
    from plugins.extension_host.capabilities import resolve

    _fake_pm(monkeypatch, ["window.current"])
    fake_container = SimpleNamespace(_window_id="__global__")  # 无 backend
    real_win = _fake_window(workdir="/current-tab")
    fake_tm(SimpleNamespace(get_current_window=lambda: real_win))

    pool = resolve.pool_for(surface="ui", host=fake_container, plugin="demo")
    snap = pool["window.current"]()
    assert snap is not None
    assert snap["workdir"] == "/current-tab"


def test_pool_for_explicit_host_wins(reg, fake_tm, monkeypatch):
    """pool_for 显式 host 优先于全局解析链：卡片实例归属窗口语义。

    多窗口各一份卡片实例时，卡片必须按实例归属取 window.current，
    而非 note_host 最后登记窗口（全局单值与多实例归属天然错配）。
    """
    from plugins.extension_host.capabilities import resolve

    _fake_pm(monkeypatch, ["window.current"])
    win_a = _fake_window(workdir="/proj-a", session_id="s-a")
    fake_tm(SimpleNamespace(get_current_window=lambda: _fake_window(workdir="/proj-b")))

    pool = resolve.pool_for(host=win_a)
    assert pool is not None and "window.current" in pool
    snap = pool["window.current"]()
    assert snap["workdir"] == "/proj-a"
    assert snap["session_id"] == "s-a"


def test_host_falls_back_to_active_window(reg, fake_tm, monkeypatch):
    """无绑定时退到活跃窗口 —— 原来 host=None 时这里必然拿到空。"""
    from plugins.extension_host.capabilities import resolve
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    _fake_pm(monkeypatch, ["window.current"])
    win = _fake_window(workdir="/active")
    fake_tm(SimpleNamespace(get_current_window=lambda: win))
    real = UIPluginRegistry.get_instance()
    prev = getattr(real, "_main_widget", None)
    real.set_main_widget(win)
    try:
        snap = resolve.caps_for("window.current", plugin="demo")()
    finally:
        real.set_main_widget(prev)
    assert snap is not None and snap["workdir"] == "/active"


def test_ungated_capability_always_available(reg, monkeypatch):
    from plugins.extension_host.capabilities import resolve

    _fake_pm(monkeypatch, [])
    # KV 总是授权，但存储属于当前窗口，不能依赖上一条用例遗留的宿主。
    resolve.note_host("demo", _fake_window())
    kv = resolve.caps_for("state.kv", plugin="demo")
    assert kv is not None and "get" in kv
    kv["set"]("theme", "light")
    assert kv["get"]("theme") == "light"


def test_surface_inferred_from_tools_dir(reg, monkeypatch, tmp_path):
    """plugins/<name>/tools/ 下的调用必须走 tool surface。"""
    import importlib.util

    _fake_pm(monkeypatch, ["tool.read"])
    tools_dir = tmp_path / "plugins" / "demo" / "tools"
    tools_dir.mkdir(parents=True)
    probe = tools_dir / "_caps_probe.py"
    probe.write_text(
        "def probe(plugin='demo'):\n"
        "    from drifox_zero.sdk import caps_for\n"
        "    api = caps_for('tool.read', plugin=plugin)\n"
        "    return api() if api is not None else None\n",
        encoding="utf-8",
    )
    spec = importlib.util.spec_from_file_location("demo_caps_surface_probe", probe)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    api = mod.probe(plugin="demo")
    assert api is not None and "names" in api


def test_surface_inferred_from_hooks_dir(reg, monkeypatch, tmp_path):
    """hooks/ 下的调用推断为 tool surface：tool-only 能力在 hook 内可用。"""
    import importlib.util

    _fake_pm(monkeypatch, ["tool.read"])
    hooks_dir = tmp_path / "plugins" / "demo" / "hooks"
    hooks_dir.mkdir(parents=True)
    probe = hooks_dir / "_caps_probe.py"
    probe.write_text(
        "def probe(plugin='demo'):\n"
        "    from drifox_zero.sdk import caps_for\n"
        "    api = caps_for('tool.read', plugin=plugin)\n"
        "    return api() if api is not None else None\n",
        encoding="utf-8",
    )
    spec = importlib.util.spec_from_file_location("demo_caps_hooks_probe", probe)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    api = mod.probe(plugin="demo")
    assert api is not None and "names" in api


def test_hooks_dir_ui_only_capability_denied(reg, monkeypatch, tmp_path):
    """hooks/ 推断为 tool surface 后，ui-only 能力拿不到（语义边界固化）。"""
    import importlib.util

    _fake_pm(monkeypatch, ["ui.notify", "tool.read"])
    hooks_dir = tmp_path / "plugins" / "demo" / "hooks"
    hooks_dir.mkdir(parents=True)
    probe = hooks_dir / "_caps_probe.py"
    probe.write_text(
        "def probe(plugin='demo'):\n"
        "    from drifox_zero.sdk import caps_for\n"
        "    return caps_for('ui.notify', plugin=plugin)\n",
        encoding="utf-8",
    )
    spec = importlib.util.spec_from_file_location("demo_caps_hooks_ui_probe", probe)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.probe(plugin="demo") is None


def test_pool_for_returns_view(reg, fake_tm, monkeypatch):
    from plugins.extension_host.capabilities import resolve

    _fake_pm(monkeypatch, ["window.current", "session.read"])
    win = _fake_window(workdir="/w")
    fake_tm(SimpleNamespace(get_current_window=lambda: win))
    resolve.note_host("demo", win)

    pool = resolve.pool_for(plugin="demo")
    assert pool is not None
    assert "window.current" in pool
    assert "session.read" in pool
    assert pool["window.current"]()["workdir"] == "/w"


def test_forget_host_clears_binding(reg, monkeypatch):
    from plugins.extension_host.capabilities import resolve

    _fake_pm(monkeypatch, ["window.current"])
    win = _fake_window(workdir="/w")
    resolve.note_host("demo", win)
    resolve.forget_host("demo", win)
    assert resolve._plugin_hosts.get("demo") is None


def test_caller_plugin_inferred_from_plugins_dir(reg, monkeypatch, tmp_path):
    """caps_for 不传 plugin 时按调用方文件路径推断（plugins/<name>/...）。

    marketplace 的 config.read 调用点就依赖这个：它在 ui/ 子目录下，同样能
    推断出 plugin-marketplace。
    """
    import importlib.util

    from plugins.extension_host.capabilities import resolve

    _fake_pm(monkeypatch, ["config.read"])
    nested = tmp_path / "plugins" / "demo-market" / "ui"
    nested.mkdir(parents=True)
    probe = nested / "_probe.py"
    probe.write_text(
        "def probe():\n    from drifox_zero.sdk import caps_for\n    return caps_for('config.read')\n",
        encoding="utf-8",
    )
    spec = importlib.util.spec_from_file_location("demo_market_probe", probe)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    read = mod.probe()
    assert read is not None, "未推断出插件名导致声明解析失败"
    # 非敏感标量可读
    assert read("marketplace_allowed_git_hosts", default=[]) == []
    # 密钥类字段一律拒绝
    assert read("api_key", default="X") == "X"
    assert resolve.declared_for(plugin="demo-market") is not None


def test_declared_for_reports_manifest(reg, monkeypatch):
    from plugins.extension_host.capabilities import resolve

    _fake_pm(monkeypatch, ["window.current"])
    declared = resolve.declared_for(plugin="demo")
    assert declared is not None and "window.current" in declared


def test_listener_uses_tool_owner_grants_and_tracks_revocation(reg, monkeypatch):
    from plugins.session_events import dependencies
    from plugins.session_events import session_events

    def callback(event, ctx):
        return {}

    tool = SimpleNamespace(source="plugin:demo", metadata={"session_event": callback})
    monkeypatch.setattr(dependencies, "tools_registry", lambda: SimpleNamespace(list=lambda: [tool, tool]))
    _fake_pm(monkeypatch, ["session.read", "session.send", "storage.data_dir"])
    assert list(session_events.listeners()) == [("demo", callback, frozenset({"session.read", "session.send"}))]

    _fake_pm(monkeypatch, ["session.interrupt"])
    reg.invalidate_declared("demo")
    assert not list(session_events.listeners())


def test_stale_bound_host_falls_back_to_active(reg, fake_tm, monkeypatch):
    """绑定窗口已销毁时必须回落活跃窗口，并清掉失效登记。

    实证 bug：标题生成控制器在插件加载时建池，host 固化；窗口重建后旧池
    指向已删窗口，model.config_for 抛 "wrapped C/C++ object ... has been
    deleted" → 标题回退成首条消息前 30 字（"/plugin-creator"）。
    """
    from plugins.extension_host.capabilities import resolve
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    _fake_pm(monkeypatch, ["window.current"])
    stale = _fake_window(workdir="/dead")
    stale._is_destroyed = True
    active = _fake_window(workdir="/alive")
    fake_tm(SimpleNamespace(get_current_window=lambda: None))
    real = UIPluginRegistry.get_instance()
    prev_main = getattr(real, "_main_widget", None)
    resolve.note_host("demo", stale)
    real.set_main_widget(active)
    try:
        snap = resolve.caps_for("window.current", plugin="demo")()
    finally:
        real.set_main_widget(prev_main)
    assert snap is not None and snap["workdir"] == "/alive"
    assert resolve._plugin_hosts.get("demo") is None

def test_resolve_active_host_falls_back_when_host_dead(reg, monkeypatch):
    """model.config_for / model.complete 的 host 已销毁时回落活跃窗口。

    回归：host 固化在能力池闭包里，窗口重建后 config_for 拿死对象解析，
    抛 "OpenAIChatToolWindow has been deleted" → 标题生成拿不到模型配置。
    """
    from plugins.extension_host.capabilities import resolve
    from plugins.qt_frontend.capabilities import ui_core

    alive = SimpleNamespace(_window_id="win-alive")
    stale = SimpleNamespace(_is_destroyed=True)
    monkeypatch.setattr(resolve, "active_main_widget", lambda: alive)
    assert ui_core._resolve_active_host(stale) is alive
    assert ui_core._resolve_active_host(alive) is alive

def test_active_main_widget_skips_destroyed_cached(reg, fake_tm, monkeypatch):
    """UIPluginRegistry 缓存的 _main_widget 已删时，遍历窗口表取存活者。"""
    from plugins.extension_host.capabilities import resolve
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    fake_tm(SimpleNamespace(get_current_window=lambda: None))
    alive = _fake_window(workdir="/alive")
    real = UIPluginRegistry.get_instance()
    prev_main = getattr(real, "_main_widget", None)
    prev_map = dict(getattr(real, "_window_main_widgets", {}) or {})
    stale = _fake_window(workdir="/dead")
    stale._is_destroyed = True
    try:
        real._main_widget = stale
        real._window_main_widgets = {"win-dead": stale, "win-alive": alive}
        assert resolve.active_main_widget() is alive
    finally:
        real._main_widget = prev_main
        real._window_main_widgets = prev_map

# ── P2-1：note_host 直连 destroyed，窗口销毁自动注销 ──────────

def test_note_host_forgets_on_destroyed(reg, monkeypatch):
    """A：真 QObject 登记后 emit destroyed → 绑定被清，caps_for 回落活跃窗口"""
    from PyQt5.QtCore import QObject

    from plugins.extension_host.capabilities import resolve

    _fake_pm(monkeypatch, ["window.current"])
    active = _fake_window(workdir="/active")
    monkeypatch.setattr(resolve, "active_main_widget", lambda: active)

    host = QObject()
    resolve.note_host("demo", host)
    assert resolve._plugin_hosts.get("demo") is host

    host.destroyed.emit()
    assert resolve._plugin_hosts.get("demo") is None
    snap = resolve.caps_for("window.current", plugin="demo")()
    assert snap is not None and snap["workdir"] == "/active"


def test_forget_after_destroyed_is_idempotent(reg):
    """B：destroyed 已清后再 forget_host 不抛、不误删后来登记的其它窗口"""
    from PyQt5.QtCore import QObject

    from plugins.extension_host.capabilities import resolve

    h1, h2 = QObject(), QObject()
    resolve.note_host("demo", h1)
    h1.destroyed.emit()
    resolve.forget_host("demo", h1)   # 幂等：已清，不抛
    resolve.note_host("demo", h2)
    resolve.forget_host("demo", h1)   # 身份比较：旧窗口不得误删 h2
    assert resolve._plugin_hosts.get("demo") is h2
    h2.destroyed.emit()


def test_note_host_tolerates_signal_less_host(reg):
    """C：SimpleNamespace 假窗无 destroyed 信号 → 登记仍生效且不抛"""
    from plugins.extension_host.capabilities import resolve

    fake = _fake_window()
    resolve.note_host("demo", fake)
    assert resolve._plugin_hosts.get("demo") is fake


def test_active_pool_keeps_original_window_and_manifest(reg, monkeypatch):
    from plugins.extension_host.capabilities import resolve

    _fake_pm(monkeypatch, ["input.read"])
    bound, selected = _fake_window(), _fake_window(session_id="selected")
    bound.input_area = SimpleNamespace(toPlainText=lambda: "旧窗口")
    selected.input_area = SimpleNamespace(toPlainText=lambda: "当前窗口")
    resolve.note_host("demo", bound)
    monkeypatch.setattr(resolve, "active_main_widget", lambda: selected)
    pool = resolve.pool_for("demo", "ui", active=True)
    assert "input.write" not in pool
    assert pool["input.read"](with_scope=True)["session_id"] == "selected"
    monkeypatch.setattr(resolve, "active_main_widget", lambda: None)
    assert pool["input.read"]() == {"text": "当前窗口", "attachments": []}
    assert resolve.pool_for("demo", "ui", active=True) is None
    assert resolve.pool_for("demo", "tool", active=True) is None
    assert resolve.caps_for("input.read", "demo", "ui")()["text"] == "旧窗口"


def test_input_subscription_released_with_ui_and_settings_link_revoked(reg, monkeypatch, qapp):
    from PyQt5.QtCore import QObject, pyqtSignal

    from plugins.extension_host.capabilities import resolve

    class Editor(QObject):
        textChanged = pyqtSignal()
        atTriggered = pyqtSignal(str)

    _fake_pm(monkeypatch, ["input.subscribe", "ui.settings.open"])
    editor = Editor()
    pool = resolve.pool_for("demo", "ui", host=SimpleNamespace(input_area=editor))
    assert "ui.settings.close" not in pool
    assert "input.read" not in pool
    jump = pool["ui.settings.open"]
    assert not jump(None)
    log = []
    subscribe = pool["input.subscribe"]
    sub = subscribe(changed=lambda: log.append("edit"), completion=lambda *args: log.append(("completion", args)))
    editor.textChanged.emit()
    editor.atTriggered.emit("a")
    sub.close()
    editor.textChanged.emit()
    subscribe(changed=lambda: log.append("new"))
    editor.textChanged.emit()
    reg.release_plugin("demo", surface="ui")
    editor.textChanged.emit()
    assert log == ["edit", ("completion", ()), "new"]
    with pytest.raises(PermissionError):
        jump("editor")


def test_ui_external_actions_limited_to_text_and_http(reg, monkeypatch, qapp):
    from PyQt5.QtGui import QDesktopServices
    from PyQt5.QtWidgets import QApplication

    from plugins.extension_host.capabilities import resolve

    _fake_pm(monkeypatch, ["ui.clipboard.write", "ui.url.open"])
    pool = resolve.pool_for("demo", "ui", host=_fake_window())
    sent = []
    monkeypatch.setattr(QApplication, "clipboard", lambda: SimpleNamespace(setText=sent.append))
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: sent.append(url.toString()) or True)
    copy = pool["ui.clipboard.write"]
    open_url = pool["ui.url.open"]
    assert not copy(42)
    assert copy("内容")
    for value in ("file:///tmp/no", "custom:open", "https:", "http:abc", None):
        assert not open_url(value)
    assert open_url("https://example.org/#/q-1")
    assert sent == ["内容", "https://example.org/#/q-1"]
    reg.release_plugin("demo", surface="ui")
    with pytest.raises(PermissionError):
        copy("撤权后")
    with pytest.raises(PermissionError):
        open_url("https://example.org/")
