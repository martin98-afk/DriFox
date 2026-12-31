"""独立绘制、首尾一致、插件选择与启动交接。"""

import sys
from importlib import import_module
from types import SimpleNamespace

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QProcess, Qt
from PyQt5.QtGui import QImage, QPainter

from plugins.extension_host.managers.plugin_manager import PluginManager
from plugins.qt_frontend.startup_animation import (
    StartupAnimation,
    _Player,
    animation_options,
    resolve_animation,
    start_animation,
)
from plugins.qt_frontend.utils.design_tokens import Animations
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


def test_approach_follow_the_star_and_retreat():
    start, near, end = [fox._position(t) for t in (0, 2.25, fox.DURATION_MS / 1000)]
    assert start == end
    assert near[2] > 2.5 * start[2] and near[1] > start[1] + 150
    high, low = fox._pose(2.3), fox._pose(3.04)
    assert high.pitch < -20 and low.pitch > 8
    assert high.gaze > 0.9 and low.gaze < -0.9
    assert high.flick > 9 and low.flick < -9
    assert fox._position(0.54)[3] > 50 and fox._position(5.15)[3] > 50


def _profile_frame(t):
    image = QImage(286, 275, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.translate(143, 137.5)
    painter.scale(2, 2)
    fox._fox(painter, fox._pose(t))
    painter.end()
    return image


def test_profile_keeps_logo_contour_and_blinks_in_close_up():
    # 以原图的耳、额头、吻部和卷尾为参照，跳过气泡所在的行。
    def edges(image, y):
        xs = [x for x in range(image.width()) if image.pixelColor(x, y).alpha() > 127]
        return min(xs), max(xs)

    vector = _profile_frame(0)
    for y in (12, 25, 38, 64, 109, 128, 140, 159, 195, 223, 243, 259):
        width = 159 if y < 137 else 286
        actual = edges(vector.copy(0, 0, width, 275), y)
        original = edges(fox._LOGO.copy(0, 0, width, 275), y)
        assert max(abs(a - b) for a, b in zip(actual, original)) <= 4

    def eye(t):
        image = _profile_frame(t)
        pixels = [
            (x, y)
            for y in range(110)
            for x in range(42, 180)
            if image.pixelColor(x, y).alpha() > 180 and image.pixelColor(x, y).red() < 110
        ]
        xs, ys = zip(*pixels)
        assert max(xs) - min(xs) < 26  # 单只眼睛的宽度，防止切回双眼正脸。
        return len(pixels), sum(ys) / len(ys)

    raised, closed, lowered = eye(2.30), eye(3.2), eye(3.04)
    assert 0 < closed[0] < min(raised[0], lowered[0]) / 3
    assert raised[1] + 15 < lowered[1]


def test_fox_investigates_then_touches_the_star():
    # 远耳先转，头才抬起。试探、收回、再次靠近时落点和景深保持不动。
    listening = fox._pose(1.975)
    assert listening.far_ear < -18 and abs(listening.pitch) < 1
    sniff, pause, touch, smile = [fox._pose(t) for t in (2.755, 2.89, 3.06, 3.2)]
    assert pause.lean < sniff.lean < touch.lean
    assert touch.turn == 1 and touch.blink == 0
    assert smile.blink == 1 and smile.lean < touch.lean
    assert all(fox._position(ms / 1000) == fox._position(2) for ms in range(2000, 3600, 10))

    # 检查鼻尖到星心之间的实际像素。相碰的一刻才连成一片，光晕不能算作接触。
    def gap_alpha(ms):
        frame = _frame(ms)
        return min(frame.pixelColor(x, 253).alpha() for x in range(310, 331))

    assert gap_alpha(2890) < 50
    assert gap_alpha(3060) > 110
    assert gap_alpha(3200) < 70


def test_return_jumps_and_folds_back_into_the_logo():
    times = [i / 60 for i in range(225, 329)]
    positions = [fox._position(t) for t in times]
    assert all(a[2] >= b[2] for a, b in zip(positions, positions[1:]))
    assert fox._position(4.64)[0] < -95
    assert fox._position(4.79)[0] < fox._position(5.13)[0] < fox._position(5.48)[0]
    assert fox._pose(5.13).free > 0.95
    assert fox._pose(5.48).free == 0
    for t in (3.89, 4.34, 4.79, 5.47):
        assert fox._position(t)[3] == 0
        assert _frame(round(t * 1000)) != _frame(0)


def test_landings_anchor_the_belly_while_the_body_settles():
    # 直接检查绘制出来的狐狸，排除半透明的阴影、远景光点和气泡。
    def silhouette(ms):
        frame = _frame(ms)
        center = round(frame.width() / 2 + fox._position(ms / 1000)[0])
        rows = [
            y
            for y in range(frame.height())
            if any(
                color.alpha() > 200 and color.red() > 220 and color.green() < 165
                for x in range(center - 75, center + 26, 4)
                for color in (frame.pixelColor(x, y),)
            )
        ]
        return min(rows), max(rows)

    for start, end in ((790, 890), (1210, 1300), (1650, 1900), (4340, 4425), (4790, 4890), (5405, 5610)):
        times = range(start, end + 1, 10)
        contacts = [fox._position(ms / 1000) for ms in times]
        assert all(pos[:3] == contacts[0][:3] and pos[3] == 0 for pos in contacts)
        top, bottom = zip(*(silhouette(ms) for ms in times))
        assert max(bottom) - min(bottom) <= 1, start
        assert max(top) - min(top) >= 4, start


def test_landing_follow_through_and_return_pose():
    # 近景落地：先压肩，再甩耳，最后尾尖回弹。
    times = range(1650, 1890, 5)
    poses = {ms: fox._pose(ms / 1000) for ms in times}
    shoulder = min(times, key=lambda ms: poses[ms].lift)
    ear = max(times, key=lambda ms: poses[ms].flick)
    tail = min(times, key=lambda ms: poses[ms].wave)
    assert shoulder + 30 <= ear and ear + 30 <= tail
    # 去程探头，回程收颈卷尾，最后一跃再探头。
    approach, retreat, last = (fox._pose(t) for t in (1.42, 4.17, 5.08))
    assert min(approach.lean, last.lean) > 15 and retreat.lean < -10
    assert approach.curl == last.curl == 0 and retreat.curl > 0.9


def test_camera_and_turn_have_bounded_frame_steps():
    times = [i / 60 for i in range(round(fox.DURATION_MS * 0.06) + 1)]
    poses = [fox._pose(t) for t in times]
    positions = [fox._position(t) for t in times]
    assert max(abs(b.pitch - a.pitch) for a, b in zip(poses, poses[1:])) < 3
    assert max(abs(b[2] - a[2]) for a, b in zip(positions, positions[1:])) < 0.04
    assert max(abs(b[0] - a[0]) for a, b in zip(positions, positions[1:])) < 4


def test_logo_blend_stays_opaque_and_neck_is_continuous():
    # 直接把两层半透明图叠在一起会使不透明的区域在中间帧闪暗。
    for ms in (160, 202, 245, 5605, 5662, 5720):
        assert _frame(ms).pixelColor(240, 210).alpha() >= 250
    # 靠近后抬头的第一帧不应出现轮廓跳变。
    before, after = _frame(1869), _frame(1871)
    changed = sum(
        abs(before.pixelColor(x, y).green() - after.pixelColor(x, y).green()) > 60
        for y in range(165, 355, 2)
        for x in range(116, 418, 2)
    )
    assert changed < 80


def test_belly_and_curled_tail_form_a_single_silhouette():
    # 去掉镜头变换，横向扫描腹部下缘，靠近、张望、回跃时都只有一段连续的轮廓。
    for ms in (900, 1150, 1325, 1900, 2300, 2570, 3000, 3060, 3200, 3500, 3700, 3900, 4100):
        image = QImage(320, 320, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(160, 160)
        fox._fox(painter, fox._pose(ms / 1000))
        painter.end()
        for y in (26, 32, 38):
            row = [x for x in range(-130, 131) if image.pixelColor(x + 160, y + 160).alpha() > 180]
            assert len(row) > 20, (ms, y)
            assert len(row) == row[-1] - row[0] + 1, (ms, y)


@pytest.fixture
def settings():
    return SimpleNamespace(
        ui_startup_animation=SimpleNamespace(value="system/fox-startup"),
        ui_early_entry=SimpleNamespace(value=False),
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
    monkeypatch.setattr("plugins.foundation.utils.safe_mode.is_safe_mode", lambda: True)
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

    from plugins.qt_frontend.dependencies import ui_sources

    assert ui_sources.animation_entry(entry) == entry.resolve()
    assert ui_sources.animation_entry(root / "ui" / "__init__.py") is None
    assert ui_sources.animation_entry(tmp_path / "outside/startup_animation/__init__.py") is None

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
    assert ui_sources.animation_entry(entry) is None


def test_default_intro_waits_for_the_entire_fox_animation(settings, qapp, qtbot, monkeypatch, tmp_path):
    from PyQt5.QtCore import QElapsedTimer

    from plugins.foundation.utils.config import Settings

    from plugins.foundation.utils.config_items import QConfig

    class IntroSettings(QConfig):
        ui_early_entry = Settings.ui_early_entry

    assert Settings.ui_early_entry.defaultValue is False
    config_path = tmp_path / "app.config"
    write_text_keep_eol(config_path, '{"UI":{"StartupAnimation":"system/fox-startup","FullStartupAnimation":false}}')
    prefs = IntroSettings()
    prefs.load(config_path)
    assert prefs.ui_early_entry.value is False
    settings.ui_early_entry = prefs.ui_early_entry
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    clock = QElapsedTimer()
    clock.start()
    intro = start_animation(qapp, settings)
    shows = []
    intro.show_after_playback(lambda: shows.append(clock.elapsed()))
    qtbot.waitUntil(lambda: intro._process.state() == QProcess.Running, timeout=3000)
    intro.desktop_ready()
    assert not shows
    qtbot.waitUntil(lambda: bool(shows), timeout=8000)
    assert len(shows) == 1 and shows[0] >= fox.DURATION_MS
    assert intro._process.exitStatus() == QProcess.NormalExit
    assert intro._process.exitCode() == 0


def test_ready_shows_window_once_and_finishes_intro_normally(settings, qapp, qtbot, monkeypatch):
    settings.ui_early_entry.value = True
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    intro = start_animation(qapp, settings)
    shows = []
    intro.show_after_playback(lambda: shows.append(True))
    qtbot.waitUntil(lambda: intro._process.state() == QProcess.Running, timeout=3000)
    qtbot.wait(300)
    assert not shows
    intro.desktop_ready()
    intro.desktop_ready()
    assert shows == [True]
    qtbot.waitUntil(lambda: intro._process.state() == QProcess.NotRunning, timeout=2000)
    assert intro._process.exitStatus() == QProcess.NormalExit
    assert intro._process.exitCode() == 0
    assert shows == [True]


def test_late_playback_signals_after_process_teardown(qapp, monkeypatch, tmp_path):
    # 模拟 Qt 退出时，QProcess 的原生对象先于排队的 finished/errorOccurred 释放。
    monkeypatch.setattr(QProcess, "start", lambda *_: None)
    intro = StartupAnimation(qapp, tmp_path / "intro.py")
    shows = []
    intro.show_after_playback(lambda: shows.append(True))
    sip.delete(intro._process)
    intro.reveal()
    intro.cancel()
    assert intro._show is None
    assert not shows


def test_timeout_reveals_once_and_reaps_process(settings, qapp, qtbot):
    intro = StartupAnimation(qapp, resolve_animation(settings))
    shows = []
    intro.show_after_playback(lambda: shows.append(True))
    intro.desktop_ready()
    assert not shows
    intro._timeout.start(60)
    qtbot.waitUntil(lambda: intro._process.state() == QProcess.NotRunning, timeout=3000)
    assert shows == [True]
    assert not intro._timeout.isActive()


def test_appearance_selection_is_persisted(settings, monkeypatch):
    from unittest.mock import Mock

    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    choices = [{"value": "off", "label": "关闭"}, {"value": "user/sample", "label": "示例"}]
    monkeypatch.setattr("plugins.qt_frontend.startup_animation.animation_options", lambda: choices)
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
    assert next(row for row in rows if row["key"] == "early_entry")["type"] == "switch"
    settings.set.reset_mock()
    card._write_early_entry = LLMSettingsCard._write_early_entry.__get__(card)
    LLMSettingsCard._appearance_writers(card)["early_entry"]("false")
    settings.set.assert_not_called()
    LLMSettingsCard._appearance_writers(card)["early_entry"]("true")
    settings.set.assert_called_once_with(settings.ui_early_entry, True, save=True)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 的启动面板默认在应用失焦时隐藏")
def test_macos_player_keeps_showing_when_main_process_takes_focus(qtbot):
    player = _Player(fox)
    qtbot.addWidget(player)
    # 离屏平台没有 NSPanel，检查创建原生窗口之前交给 Cocoa 的属性。
    assert player.testAttribute(Qt.WA_MacAlwaysShowToolWindow)
    assert player.testAttribute(Qt.WA_ShowWithoutActivating)
    assert player.windowFlags() & Qt.WindowDoesNotAcceptFocus


def test_player_is_forced_topmost(qtbot, monkeypatch):
    player = _Player(fox)
    qtbot.addWidget(player)
    if sys.platform == "darwin":
        # macOS：Qt.SplashScreen 原生层级已是 NSPopUpMenuWindowLevel(101)，
        # 加 WindowStaysOnTopHint 会被 Qt 反降到 NSModalPanelWindowLevel(8)。
        assert not (player.windowFlags() & Qt.WindowStaysOnTopHint)
    else:
        assert player.windowFlags() & Qt.WindowStaysOnTopHint

    calls = []
    monkeypatch.setattr(_Player, "_force_topmost", lambda self: calls.append(self))
    player.show()
    assert calls == [player]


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
