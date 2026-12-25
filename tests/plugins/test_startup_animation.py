"""独立绘制、首尾一致、插件选择与启动交接。"""

from importlib import import_module
from math import cos, sin
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QProcess, Qt
from PyQt5.QtGui import QImage, QPainter

from app.plugins.managers.plugin_manager import PluginManager
from app.plugins.startup_animation import (
    StartupAnimation,
    _Player,
    animation_options,
    resolve_animation,
    start_animation,
)
from app.utils.design_tokens import Animations
from tools.eol_guard import write_text_keep_eol

fox = import_module("plugins.fox-startup.startup_animation")


def _frame(ms):
    image = QImage(*fox.SIZE, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    fox.paint(painter, ms)
    painter.end()
    return image


def test_rest_is_the_original_logo_before_and_after_the_run():
    resting = _frame(0)
    assert resting == _frame(150) == _frame(fox.DURATION_MS) == _frame(fox.DURATION_MS + 200)
    assert resting != _frame(1300)
    assert not resting.pixelColor(0, 0).alpha()
    assert resting.pixelColor(225, 250).alpha() == 255


def test_approach_look_both_ways_and_retreat():
    start, near, end = [fox._position(t) for t in (0, 2.25, fox.DURATION_MS / 1000)]
    assert start == end
    assert near[2] > 2.5 * start[2] and near[1] > start[1] + 150
    assert sin(fox._pose(1.3)[0]) > 0.95
    assert cos(fox._pose(2.25)[0]) < -0.3
    assert cos(fox._pose(2.94)[0]) > 0.3
    assert sin(fox._pose(4.3)[0]) < -0.95
    assert fox._position(0.54)[3] > 50 and fox._position(4.75)[3] > 50


def test_camera_and_turn_have_bounded_frame_steps():
    times = [i / 60 for i in range(round(fox.DURATION_MS * 0.06) + 1)]
    poses = [fox._pose(t) for t in times]
    positions = [fox._position(t) for t in times]
    assert max(abs(b[0] - a[0]) for a, b in zip(poses, poses[1:])) < 0.13
    assert max(abs(b[2] - a[2]) for a, b in zip(positions, positions[1:])) < 0.04
    assert max(abs(b[0] - a[0]) for a, b in zip(positions, positions[1:])) < 4


def test_logo_blend_stays_opaque_and_cheeks_do_not_flip():
    # 直接把两层半透明图叠在一起会使不透明的区域在中间帧闪暗。
    for ms in (160, 250, 340, 5080, 5175, 5270):
        assert _frame(ms).pixelColor(240, 210).alpha() >= 250
    # 视线越过正中时，白色面颊的左右轮廓应连续。
    before, after = _frame(1869), _frame(1871)
    changed = sum(
        abs(before.pixelColor(x, y).green() - after.pixelColor(x, y).green()) > 60
        for y in range(165, 355, 2)
        for x in range(116, 418, 2)
    )
    assert changed < 80


@pytest.fixture
def settings():
    return SimpleNamespace(
        ui_startup_animation=SimpleNamespace(value="system/fox-startup"),
        disabled_plugins=SimpleNamespace(value=[]),
        enabled_plugins=SimpleNamespace(value=[]),
        disabled_plugin_components=SimpleNamespace(value=[]),
    )


def test_launch_gates(settings, monkeypatch, qapp):
    assert resolve_animation(settings) == PluginManager._SYSTEM_PLUGIN_DIR / "fox-startup/startup_animation/__init__.py"
    settings.disabled_plugins.value = ["fox-startup"]
    assert resolve_animation(settings) is None
    settings.disabled_plugins.value = []
    settings.disabled_plugin_components.value = ["fox-startup:startup_animation"]
    assert resolve_animation(settings) is None
    settings.disabled_plugin_components.value = []
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    assert start_animation(qapp, settings) is None
    monkeypatch.setattr("app.utils.safe_mode.is_safe_mode", lambda: True)
    assert resolve_animation(settings) is None


@pytest.mark.parametrize("selection", ["off", "system/not-installed", "user/../../fox-startup", "other/fox-startup"])
def test_missing_or_invalid_choice(settings, selection):
    settings.ui_startup_animation.value = selection
    assert resolve_animation(settings) is None


def test_user_plugin_discovery_replacement_and_exit(tmp_path, monkeypatch, qapp, qtbot, settings):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    root = tmp_path / "plugins" / "sample"
    manifest = root / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    write_text_keep_eol(manifest, '{"name":"sample","display_name":{"zh":"示例"},"api_version":2}')
    entry = root / "startup_animation" / "__init__.py"
    entry.parent.mkdir()
    write_text_keep_eol(entry, "SIZE=(88,88)\nDURATION_MS=50\ndef paint(p,ms): p.drawPoint(40,40)\n")
    pm = PluginManager()
    plugin = pm._scan_one_plugin_dir(root, "user", activate=False)
    monkeypatch.setattr(PluginManager, "_instance", pm)
    monkeypatch.setattr(pm, "get_enabled_plugins", lambda: [plugin])
    assert {"label": "示例", "value": "user/sample"} in animation_options()
    settings.ui_startup_animation.value = "user/sample"
    assert resolve_animation(settings) is None
    settings.enabled_plugins.value = ["sample"]
    assert resolve_animation(settings) == entry.resolve()

    shows = []
    intro = StartupAnimation(qapp, entry)
    intro.show_after_playback(lambda: shows.append(True))
    assert not shows
    qtbot.waitUntil(lambda: bool(shows), timeout=5000)
    assert intro._process.exitStatus() == QProcess.NormalExit
    assert intro._process.exitCode() == 0
    intro.reveal()
    assert shows == [True]

    write_text_keep_eol(manifest, '{"name":"sample","api_version":999}')
    assert resolve_animation(settings) is None


def test_timeout_reveals_once_and_reaps_process(settings, qapp, qtbot):
    intro = StartupAnimation(qapp, resolve_animation(settings))
    shows = []
    intro.show_after_playback(lambda: shows.append(True))
    intro._timeout.start(60)
    qtbot.waitUntil(lambda: intro._process.state() == QProcess.NotRunning, timeout=3000)
    assert shows == [True]
    assert not intro._timeout.isActive()


def test_appearance_selection_is_persisted(settings, monkeypatch):
    from unittest.mock import Mock

    from app.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    choices = [{"value": "off", "label": "关闭"}, {"value": "user/sample", "label": "示例"}]
    monkeypatch.setattr("app.plugins.startup_animation.animation_options", lambda: choices)
    settings.set = Mock()
    card = Mock(cfg=settings)
    card._write_appearance_option = LLMSettingsCard._write_appearance_option.__get__(card)
    card._music_tracks.return_value = []
    card._music_section.return_value = None
    schema = LLMSettingsCard._appearance_schema(card)
    rows = [row for section in schema["sections"] for row in section["rows"]]
    row = next(row for row in rows if row["key"] == "startup_animation")
    assert row["options"] == choices
    LLMSettingsCard._appearance_writers(card)["startup_animation"]("user/sample")
    settings.set.assert_called_once_with(settings.ui_startup_animation, "user/sample", save=True)


def test_skip_and_render_error_close_the_player(qtbot):
    player = _Player(fox)
    qtbot.addWidget(player)
    player.show()
    qtbot.mouseClick(player, Qt.LeftButton)
    assert not player.isVisible()

    def fail(p, ms):
        raise ValueError("boom")

    broken = _Player(SimpleNamespace(SIZE=(120, 120), DURATION_MS=500, paint=fail))
    qtbot.addWidget(broken)
    broken.show()
    qtbot.waitUntil(lambda: not broken.isVisible())
