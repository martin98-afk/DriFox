"""通用页真实配置、通知投递和离屏 Servo 交互回归。"""

import json
import sys
import wave
from array import array
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest
from PyQt5.QtWidgets import QApplication, QFileDialog

from plugins.qt_frontend.utils import crash_handler
from plugins.qt_frontend.main_widget import OpenAIChatToolWindow, resolve_busy_behavior
from plugins.qt_frontend.tray_manager import TrayManager
from plugins.qt_frontend.qt import InfoBar
from plugins.qt_frontend.utils import notification_sounds as sounds
from plugins.foundation.utils.config import Settings
from plugins.qt_frontend.widgets.cards.settings import llm_settings_card
from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard


@pytest.fixture
def cfg(monkeypatch, tmp_path, qapp):
    settings = Settings.get_instance()
    monkeypatch.setattr(settings, "file", tmp_path / "app.config")
    monkeypatch.setattr(settings.secret_mode, "value", "none")
    for attr in (*LLMSettingsCard._COMMON_ITEMS.values(), "default_workspaces_dir"):
        item = getattr(settings, attr)
        monkeypatch.setattr(item, "value", item.defaultValue)
    return settings


def test_catalog_wav_contents_and_legacy_settings(cfg):
    assert cfg.llm_notify_sound.defaultValue == "short"
    assert cfg.llm_notify_sound.options == list(sounds.NOTIFICATION_SOUNDS)
    clips = set()
    for key in cfg.llm_notify_sound.options:
        cfg.set(cfg.llm_notify_sound, key, save=True)
        if key == "beep":
            cfg.save()
        cfg.llm_notify_sound.value = "none" if key != "none" else "beep"
        cfg.load()
        assert cfg.llm_notify_sound.value == key
        if key in ("beep", "none"):
            continue
        with wave.open(str(sounds._SOUND_DIR / f"{key}.wav")) as f:
            assert f.getnchannels() == 1 and f.getsampwidth() == 2
            assert f.getframerate() == 48000 and f.getcomptype() == "NONE"
            assert 0.1 <= f.getnframes() / f.getframerate() <= 1
            raw = f.readframes(f.getnframes())
            samples = array("h", raw)
            assert len(samples) == f.getnframes()
            assert samples[0] == samples[-1] == 0
            assert 1500 < max(map(abs, samples)) < 16384
            # 除了瞬时峰值，也要保证整段有足够的能量，避免极短的尖峰掩盖静音。
            rms = (sum(x * x for x in samples) / len(samples)) ** 0.5
            assert 750 < rms < 2000, (key, rms)
            assert raw not in clips
            clips.add(raw)
    assert len(clips) >= 8
    cfg.llm_notify_sound.value = "invalid"
    assert cfg.llm_notify_sound.value == "beep"


def test_player_switches_and_cancels_pending_audio(monkeypatch, qapp):
    monkeypatch.setattr(sounds, "_WINDOWS", False)
    monkeypatch.setattr(sounds, "_MAC", False)
    media = pytest.importorskip("PyQt5.QtMultimedia")
    effect = Mock(Ready=2, Error=3)
    effect.status.return_value = 1
    create = Mock(return_value=effect)
    monkeypatch.setattr(media, "QSoundEffect", create)
    monkeypatch.setattr(sounds, "_effect", None)
    monkeypatch.setattr(sounds, "_pending", False)
    beep = Mock()
    monkeypatch.setattr(QApplication, "beep", beep)
    sounds.play_notification_sound("short")
    loaded = effect.statusChanged.connect.call_args.args[0]
    assert effect.setSource.call_args.args[0].toLocalFile().endswith("short.wav")
    sounds.play_notification_sound("none")
    effect.status.return_value = 2
    loaded()
    beep.assert_not_called()
    effect.play.assert_not_called()
    sounds.play_notification_sound("wood")
    assert effect.setSource.call_args.args[0].toLocalFile().endswith("wood.wav")
    loaded()
    effect.play.assert_called_once()
    create.assert_called_once()
    sounds.play_notification_sound("beep")
    beep.assert_called_once()
    effect.status.return_value = 3
    sounds.play_notification_sound("bell")
    loaded()
    assert beep.call_count == 2
    effect.deleteLater.assert_called_once()
    effect.status.return_value = 2
    sounds.play_notification_sound("bell")
    assert create.call_count == 2
    assert effect.play.call_count == 2
    assert beep.call_count == 2


def test_mac_sound_replacement_and_failure(monkeypatch, qapp):
    from PyQt5 import QtCore

    from PyQt5 import sip

    def fake_player():
        player = QtCore.QObject()
        player.start = Mock()
        player.kill = Mock()
        player.finished = Mock()
        player.errorOccurred = Mock()
        player.deleteLater = Mock()
        return player

    first, second, third, closing = [fake_player() for _ in range(4)]
    process = Mock(side_effect=[first, second, third, closing], FailedToStart=1)
    monkeypatch.setattr(QtCore, "QProcess", process)
    monkeypatch.setattr(sounds.Path, "is_file", lambda self: True)
    monkeypatch.setattr(sounds, "_WINDOWS", False)
    monkeypatch.setattr(sounds, "_MAC", True)
    monkeypatch.setattr(sounds, "_mac_sound", None)
    monkeypatch.setattr(sounds, "_effect", None)
    monkeypatch.setattr(QApplication, "beep", Mock())
    sounds.play_notification_sound("short")
    first.start.assert_called_once_with("/usr/bin/afplay", [str(sounds._SOUND_DIR / "short.wav")])
    sounds.play_notification_sound("wood")
    first.kill.assert_called_once()
    first.finished.connect.call_args.args[0](1)
    assert sounds._mac_sound is second
    sounds.play_notification_sound("none")
    second.kill.assert_called_once()
    second.finished.connect.call_args.args[0](1)
    QApplication.beep.assert_not_called()
    sounds.play_notification_sound("wood")
    third.errorOccurred.connect.call_args.args[0](process.FailedToStart)
    QApplication.beep.assert_called_once()
    assert sounds._mac_sound is None
    for player in (first, second, third):
        player.deleteLater.assert_called_once()
    sounds.play_notification_sound("short")
    on_finished = closing.finished.connect.call_args.args[0]
    sip.delete(closing)
    on_finished(1)
    assert sounds._mac_sound is None
    closing.deleteLater.assert_not_called()
    QApplication.beep.assert_called_once()


@pytest.fixture
def windows_audio(monkeypatch, qapp):
    native = SimpleNamespace(PlaySound=Mock(), SND_FILENAME=0x20000, SND_ASYNC=1, SND_NODEFAULT=2)
    monkeypatch.setitem(sys.modules, "winsound", native)
    monkeypatch.setattr(sounds, "_WINDOWS", True)
    monkeypatch.setattr(sounds, "_windows_active", False)
    monkeypatch.setattr(sounds, "_effect", None)
    monkeypatch.setattr(sounds, "_pending", False)
    monkeypatch.setattr(QApplication, "beep", Mock())
    return native.PlaySound


def test_windows_native_all_sounds_and_cancel(windows_audio, monkeypatch, tmp_path):
    folder = tmp_path / "应用 安装目录"
    folder.mkdir()
    original = sounds._SOUND_DIR
    monkeypatch.setattr(sounds, "_SOUND_DIR", folder)
    monkeypatch.setitem(sys.modules, "PyQt5.QtMultimedia", None)
    expected = []
    for key in sounds.NOTIFICATION_SOUNDS:
        if key in ("none", "beep"):
            continue
        path = folder / f"{key}.wav"
        path.write_bytes((original / path.name).read_bytes())
        sounds.play_notification_sound(key)
        expected.append(call(str(path), 0x20003))
    sounds.play_notification_sound("none")
    sounds.play_notification_sound("none")
    assert windows_audio.call_args_list == [*expected, call(None, 0)]
    QApplication.beep.assert_not_called()
    sounds.play_notification_sound("short")
    sounds.play_notification_sound("beep")
    windows_audio.assert_called_with(None, 0)
    QApplication.beep.assert_called_once()


def test_windows_native_failure_retries_same_file_and_cancels_stale_qt(windows_audio, monkeypatch):
    media = pytest.importorskip("PyQt5.QtMultimedia")
    effect = Mock(Ready=2, Error=3)
    effect.status.return_value = 2
    monkeypatch.setattr(media, "QSoundEffect", Mock(return_value=effect))
    sounds.play_notification_sound("short")
    windows_audio.side_effect = [RuntimeError("busy"), None, OSError("device changed"), None]
    sounds.play_notification_sound("bass")
    windows_audio.assert_called_with(None, 0)
    assert effect.setSource.call_args.args[0].toLocalFile() == (sounds._SOUND_DIR / "bass.wav").as_posix()
    effect.play.assert_called_once()

    effect.status.return_value = 1
    sounds.play_notification_sound("glass")
    assert sounds._pending
    sounds.play_notification_sound("bubble")
    effect.status.return_value = 2
    effect.statusChanged.connect.call_args.args[0]()
    effect.play.assert_called_once()
    QApplication.beep.assert_not_called()


def test_windows_missing_backends_do_not_break_notification(windows_audio, monkeypatch):
    monkeypatch.setitem(sys.modules, "winsound", None)
    monkeypatch.setitem(sys.modules, "PyQt5.QtMultimedia", None)
    sounds.play_notification_sound("wood")
    sounds.play_notification_sound("none")
    QApplication.beep.assert_called_once()


@pytest.mark.parametrize(
    "enabled,skip,focused,minimized,sound,expected",
    [
        (False, False, False, False, "double", False),
        (True, True, True, False, "short", False),
        (True, True, True, True, "glass", True),
        (True, False, True, False, "none", True),
        (True, True, False, False, "bubble", True),
    ],
)
def test_delivery_gates_sound_and_banner(cfg, monkeypatch, enabled, skip, focused, minimized, sound, expected):
    cfg.llm_notify_enabled.value = enabled
    cfg.llm_notify_skip_focused.value = skip
    cfg.llm_notify_sound.value = sound
    chat = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    chat.cfg = cfg
    chat.homepage = None
    window = Mock()
    window.isVisible.return_value = True
    window.isMinimized.return_value = minimized
    chat.window = lambda: window
    chat._is_window_in_foreground_native = lambda _: focused
    tray = Mock()
    tray.notify_chat_completion.return_value = False
    monkeypatch.setattr(TrayManager, "get_instance", lambda: tray)
    play = Mock()
    monkeypatch.setattr(sounds, "play_notification_sound", play)
    chat._notify_if_inactive("会话", "内容", reply_session_id="original")
    if expected:
        play.assert_called_once_with(sound)
        tray.notify_chat_completion.assert_called_once_with("会话", "内容", chat, "original", allow_reply=True)
        tray.notify.assert_called_once_with("会话", "内容", window=window, session_id="original")
    else:
        play.assert_not_called()
        assert not tray.mock_calls


def test_focus_fallback_checks_application_state(monkeypatch, cfg):
    from PyQt5.QtCore import Qt

    chat = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    chat.cfg = cfg
    host = Mock()
    host.isVisible.return_value = True
    host.isMinimized.return_value = False
    chat.window = lambda: host
    chat._is_window_in_foreground_native = lambda _: None
    app = Mock()
    app.activeWindow.return_value = host
    monkeypatch.setattr(QApplication, "instance", lambda: app)
    app.applicationState.return_value = Qt.ApplicationActive
    assert not chat._should_show_inactive_notification()
    # 切到其他应用后 Qt 可能仍返回旧的 activeWindow。
    app.applicationState.return_value = Qt.ApplicationInactive
    assert chat._should_show_inactive_notification()
    host.isVisible.return_value = False
    app.applicationState.return_value = Qt.ApplicationActive
    assert chat._should_show_inactive_notification()


def test_agent_question_without_reply_and_hook_exclusion(monkeypatch, cfg):
    cfg.llm_notify_skip_focused.value = False
    chat = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    chat.cfg = cfg
    chat._current_session_id = "current"
    tray = Mock()
    tray.notify_chat_completion.return_value = True
    monkeypatch.setattr(TrayManager, "get_instance", lambda: tray)
    monkeypatch.setattr(sounds, "play_notification_sound", Mock())
    chat._notify_completed_session(SimpleNamespace(messages=[{"role": "assistant", "_hook_event": "startup"}]))
    chat._notify_if_inactive("提问", "问题")
    tray.notify_chat_completion.assert_called_once_with("提问", "问题", chat, "current", allow_reply=False)
    tray.notify.assert_not_called()


def test_startup_crash_banner_and_mute_button(qtbot, tmp_path, cfg):
    from plugins.qt_frontend.qt import PushButton
    from PyQt5.QtWidgets import QWidget

    parent = QWidget()
    qtbot.addWidget(parent)
    parent.show()
    log = tmp_path / "crash" / "crash_a.log"
    log.parent.mkdir()
    log.write_bytes(b"Fatal Python error: Segmentation fault\n")
    cfg.llm_notify_enabled.value = False
    crash_handler.report_pending_crashes(tmp_path, enabled=cfg.crash_notify_on_startup.value, parent=parent)
    bar = parent.findChild(InfoBar)
    assert bar and bar.isVisible()
    next(b for b in bar.findChildren(PushButton) if b.text() == "后续不再显示").click()
    assert not cfg.crash_notify_on_startup.value
    assert not json.loads(cfg.file.read_bytes())["General"]["CrashNotifyOnStartup"]
    second = log.with_name("crash_b.log")
    second.write_bytes(b"Windows fatal exception: access violation")
    crash_handler.report_pending_crashes(tmp_path, enabled=cfg.crash_notify_on_startup.value, parent=parent)
    assert len(list(log.parent.glob("*.reported"))) == 2
    assert not any(b.isVisible() for b in parent.findChildren(InfoBar))


def test_unsupported_options_and_cancel_are_not_saved(cfg, monkeypatch, qtbot):
    card = LLMSettingsCard.__new__(LLMSettingsCard)
    from PyQt5.QtWidgets import QFrame
    from plugins.foundation.utils import desktop_process

    QFrame.__init__(card)
    qtbot.addWidget(card)
    card.cfg = cfg
    card.commonWebSection = Mock()
    card.window = lambda: None
    monkeypatch.setattr(InfoBar, "error", Mock())
    monkeypatch.setattr(desktop_process, "sys", SimpleNamespace(platform="unsupported"))
    for key in ("auto_start", "lock_screen_remote"):
        card._write_common_value(key, "true")
        card.commonWebSection.push_value.assert_called_with(key, False)
    monkeypatch.setattr(desktop_process, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr("plugins.foundation.utils.startup_manager.get_registered_command", lambda: None)
    monkeypatch.setattr("plugins.foundation.utils.startup_manager.build_startup_command", lambda: "drifox")
    from plugins.foundation.utils.startup_manager import AutoStartCancelled

    request = Mock(side_effect=AutoStartCancelled())
    monkeypatch.setattr("plugins.foundation.utils.startup_manager.request_auto_start_update", request)
    card._write_common_value("auto_start", "true")
    qtbot.waitUntil(lambda: not desktop_process._login_pending.locked())
    request.assert_called_once_with(True)
    assert not cfg.auto_start.value
    card._on_lock_remote_toggled = Mock(side_effect=RuntimeError("power request failed"))
    card._write_common_value("lock_screen_remote", "true")
    assert not cfg.lock_screen_remote_enabled.value
    assert not cfg.file.exists()
    request.side_effect = None
    card._write_common_value("auto_start", "true")
    qtbot.waitUntil(lambda: not desktop_process._login_pending.locked())
    assert not cfg.auto_start.value  # helper 返回但注册表没有变化
    monkeypatch.setattr("plugins.foundation.utils.startup_manager.get_registered_command", Mock(side_effect=[None, "drifox"]))
    card._write_common_value("auto_start", "true")
    qtbot.waitUntil(lambda: not desktop_process._login_pending.locked())
    assert cfg.auto_start.value and json.loads(cfg.file.read_bytes())["General"]["AutoStart"]


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_login_and_remote_round_trip_in_common_settings(cfg, tmp_path, monkeypatch, platform, qtbot):
    from pathlib import Path

    from plugins.foundation.utils import startup_manager as startup
    from plugins.integrations.system import lock_screen_remote

    card = LLMSettingsCard.__new__(LLMSettingsCard)
    from PyQt5.QtWidgets import QFrame
    from plugins.foundation.utils import desktop_process

    QFrame.__init__(card)
    qtbot.addWidget(card)
    card.cfg = cfg
    card.commonWebSection = Mock()
    card.window = lambda: None
    runtime = SimpleNamespace(platform=platform, executable=sys.executable)
    monkeypatch.setattr(llm_settings_card, "sys", runtime)
    monkeypatch.setattr(startup, "sys", runtime)
    monkeypatch.setattr(startup, "_is_windows", lambda: False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    mgr = Mock()
    mgr.enable.return_value = {"enabled": True}
    monkeypatch.setattr(lock_screen_remote, "get_lock_screen_remote_manager", lambda: mgr)
    for enabled in (True, False):
        for key in ("auto_start", "lock_screen_remote"):
            card._write_common_value(key, str(enabled).lower())
            qtbot.waitUntil(lambda: not desktop_process._login_pending.locked())
            assert card._common_values()[key] is enabled
        assert startup._login_path().exists() is enabled
        data = json.loads(cfg.file.read_bytes())
        assert data["General"]["AutoStart"] is enabled
        assert data["System"]["LockScreenRemote"] is enabled
    mgr.enable.assert_called_once_with(lock_now=False, keep_display_on=True)
    mgr.disable.assert_called_once_with()


def test_visual_preference_persists_and_refreshes_open_sessions(cfg, monkeypatch):
    from plugins.session_backend.core.conversation.backend import ChatBackend

    sessions = {key: SimpleNamespace(system_prompt="old", _system_prompt_agent="build") for key in ("a", "b")}
    backend = ChatBackend()
    backend._session_manager = SimpleNamespace(get_all_sessions=lambda: list(sessions.values()))
    monkeypatch.setattr(ChatBackend, "active_instances", lambda: (backend,))
    card = LLMSettingsCard.__new__(LLMSettingsCard)
    card.cfg = cfg
    card.commonWebSection = Mock()
    item = cfg.llm_visual_preference
    assert item.defaultValue is True and card._common_values()["visual_preference"] is True
    card._write_common_value("visual_preference", "false")
    assert item.value is False and json.loads(cfg.file.read_bytes())["LLM"]["VisualPreference"] is False
    assert all(not s.system_prompt and not s._system_prompt_agent for s in sessions.values())
    item.value = True
    cfg.load()
    assert card._common_values()["visual_preference"] is False
    sessions["a"].system_prompt = "text"
    card._write_common_value("visual_preference", "false")
    assert sessions["a"].system_prompt == "text"
    card._write_common_value("visual_preference", "true")
    assert item.value is True and not sessions["a"].system_prompt


def test_existing_cards_follow_switch_without_viewer_replacement(cfg, qtbot):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    for role in ("user", "assistant"):
        card = MessageCard(role, animate_entry=False)
        qtbot.addWidget(card)
        original = card.viewer
        assert card._identity_header is None
        cfg.ui_message_identity.value = True
        header = card._identity_header
        assert header and card.layout().indexOf(header) == 0 and not header.isHidden()
        cfg.ui_message_identity.value = False
        assert header.isHidden() and card.viewer is original
        cfg.ui_message_identity.value = True
        assert card._identity_header is header and not header.isHidden()
        cfg.ui_message_identity.value = False


def test_servo_common_settings_write_preview_and_reopen(qtbot, cfg, monkeypatch):
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    play = Mock()
    monkeypatch.setattr(sounds, "play_notification_sound", play)
    scan = Mock()
    monkeypatch.setattr(OpenAIChatToolWindow, "trigger_auto_archive_check", scan)
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(940, 720)
    card._set_active_page("common")
    card.show()
    page = card.commonWebSection
    index = card._settings_search_index()
    for title, key in (("窗口置顶", "window_always_on_top"), ("锁屏远程", "lock_screen_remote"), ("开机自启", "auto_start")):
        result = index.results([title], [])[0]
        assert (result.tab, result.key) == ("common", key)
    qtbot.waitUntil(lambda: bool(page._view and page._committed_height), timeout=12000)

    def js(code):
        results = []
        page._view.runJavaScript("(()=>{" + code + "})()", results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=5000)
        return results[0]

    visual_checked = """return document.querySelector('[data-key="visual_preference"]').getAttribute('aria-checked')"""
    assert js(visual_checked) == "true"
    assert js("return document.querySelectorAll('button.switch').length") == 11
    expected_disabled = 0 if sys.platform in ("win32", "darwin", "linux") else 2
    assert js("return document.querySelectorAll('button.switch:disabled').length") == expected_disabled
    for key in (
        "window_always_on_top",
        "notify_skip_focused",
        "notify_enabled",
        "crash_notify",
        "single_instance",
        "remember_desktop_state",
        "message_identity",
        "visual_preference",
        "ctrl_enter_send",
    ):
        item = getattr(cfg, card._COMMON_ITEMS[key])
        before = item.value
        js(f"""document.querySelector('[data-key="{key}"]').click()""")
        qtbot.waitUntil(lambda: item.value != before)
    assert cfg.ctrl_enter_send.value is True
    for key, value in (
        ("agent_runtime", "fox-runtime"), ("busy_enter", "queue"),
        ("session_auto_archive_days", "14"), ("notify_sound", "wood"),
    ):
        js(f"""
            const box = document.querySelector('[data-key="{key}"]');
            box.querySelector('.select').click();
            box.querySelector('[data-value="{value}"]').click();
        """)
        qtbot.waitUntil(lambda: page.snapshot()["values"][key] == value)
    assert resolve_busy_behavior(cfg.busy_enter_behavior.value, False) == "queue"
    assert resolve_busy_behavior(cfg.busy_enter_behavior.value, True) == "interject"
    scan.assert_called_once()
    play.assert_not_called()
    js("""document.querySelector('[data-action="preview_notify_sound"]').click()""")
    qtbot.waitUntil(lambda: play.called)
    play.assert_called_once_with("wood")
    on_disk = json.loads(cfg.file.read_bytes())
    for attr in card._COMMON_ITEMS.values():
        item = getattr(cfg, attr)
        assert on_disk[item.group][item.name] == item.value
    assert js(visual_checked) == "false"
    from plugins.qt_frontend.widgets.cards.settings.personal_account_row import _PersonalMorePopup

    topmost = """return document.querySelector('[data-key="window_always_on_top"]').getAttribute('aria-checked')"""
    assert js(topmost) == "true"
    _PersonalMorePopup._on_topmost_toggled(SimpleNamespace(_cfg=cfg), False)
    qtbot.waitUntil(lambda: js(topmost) == "false")
    assert not json.loads(cfg.file.read_bytes())["UI"]["WindowAlwaysOnTop"]
    cfg.llm_visual_preference.value = True
    qtbot.waitUntil(lambda: js(visual_checked) == "true")
    cfg.llm_agent_runtime.value = "builtin"
    cfg.llm_notify_sound.value = "none"
    qtbot.waitUntil(lambda: js("""return document.querySelector('[data-action="preview_notify_sound"]').disabled"""))
    cfg.load()
    qtbot.waitUntil(lambda: js(visual_checked) == "false")
    qtbot.waitUntil(
        lambda: js("""return document.querySelector('[data-key="notify_sound"] .select').textContent""") == "木敲"
    )
    qtbot.waitUntil(
        lambda: js("""return document.querySelector('[data-key="agent_runtime"] .select').textContent""") == "Fox Runtime"
    )
    from plugins.runtime_service.registries import agent_runtime_registry as runtimes

    drivers = runtimes._available()
    drivers["third"] = SimpleNamespace(id="third", label="Third")
    monkeypatch.setattr(runtimes, "_available", lambda: drivers)
    card._on_plugin_changed({"agent_runtimes": True})
    qtbot.waitUntil(lambda: any(row["value"] == "third" for row in card._agent_runtime_options), timeout=5000)
    qtbot.waitUntil(lambda: not page._loading)
    qtbot.waitUntil(
        lambda: js("""return document.querySelector('[data-key="agent_runtime"] .select')?.textContent""") == "Fox Runtime"
    )
    assert js("""
        const box = document.querySelector('[data-key="agent_runtime"]');
        box.querySelector('.select').click();
        box.querySelector('[data-value="third"]').click();
        return box.querySelector('.select').textContent;
    """) == "Third"
    qtbot.waitUntil(lambda: cfg.llm_agent_runtime.value == "third")
    drivers.pop("third")
    card._refresh_runtime_options()
    assert "暂用Fox Runtime" in card._agent_runtime_options[-1]["label"]
    assert cfg.llm_agent_runtime.value == "third"
    card.hide()
    page._view.shutdownRenderer()


def test_workspace_change_and_reset_use_effective_path(monkeypatch, cfg, tmp_path):
    card = LLMSettingsCard.__new__(LLMSettingsCard)
    card.cfg = cfg
    card.window = lambda: None
    from pathlib import Path

    from plugins.session_backend.services.clients import _activation_workspace

    def effective_root():
        return Path(card._common_values()["workspaces_dir"])

    select = Mock(return_value=str(tmp_path))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", select)
    monkeypatch.setattr(InfoBar, "success", Mock())
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path / "isolated"))
    card._pick_workspaces_dir()
    select.assert_not_called()
    assert effective_root() == (tmp_path / "isolated" / "workspaces").resolve()

    monkeypatch.delenv("DRIFOX_DATA_DIR")
    monkeypatch.setattr("plugins.foundation.utils.app_state.set", Mock())
    default = effective_root()
    card._pick_workspaces_dir()
    assert effective_root() == tmp_path
    backend = SimpleNamespace(memory_manager=None, current_project="other")
    location, _, _ = _activation_workspace(backend, {"project": "demo"}, "")
    assert Path(location) == tmp_path / "demo" and Path(location).is_dir()
    card._reset_workspaces_dir()
    assert effective_root() == default
    assert json.loads(cfg.file.read_bytes())["General"]["DefaultWorkspacesDir"] == ""


def test_auto_start_sync_reads_device_state_without_elevation(cfg, monkeypatch):
    from plugins.foundation.utils import startup_manager as startup

    monkeypatch.setattr(Settings, "_config_loaded", True)
    monkeypatch.setattr(startup, "_is_windows", lambda: True)
    monkeypatch.setattr(startup, "build_startup_command", lambda: "drifox")
    monkeypatch.setattr(startup, "get_registered_command", Mock(side_effect=["drifox", PermissionError(), None]))
    monkeypatch.setattr(startup, "request_auto_start_update", Mock())
    startup.sync_auto_start_from_config()
    assert cfg.auto_start.value
    startup.sync_auto_start_from_config()
    assert cfg.auto_start.value
    startup.sync_auto_start_from_config()
    assert not cfg.auto_start.value
    startup.request_auto_start_update.assert_not_called()


def test_windows_power_failure_releases_partial_request_and_rolls_back(monkeypatch):
    from plugins.integrations.system import lock_screen_remote as remote

    mgr = remote.LockScreenRemoteManager()
    monkeypatch.setattr(remote, "sys", SimpleNamespace(platform="win32"))
    win = Mock(available=True, _power_handle=None)
    mgr._win = win
    win.create_request.return_value = True
    win.set_request.side_effect = [True, False]
    win.set_thread_execution.return_value = False
    assert not mgr.enable()["enabled"]
    assert mgr._reassert_timer is None
    win.clear_request.assert_called_once_with(remote._POWER_REQUEST_SYSTEM_REQUIRED)
    win.close_request.assert_called_once()
    win.create_request.return_value = False
    win.set_thread_execution.return_value = True
    try:
        assert mgr.enable(keep_display_on=False)["enabled"]
        win.set_thread_execution.assert_called_with(remote._ES_CONTINUOUS | remote._ES_SYSTEM_REQUIRED)
    finally:
        mgr.disable()
    win.set_thread_execution.assert_called_with(remote._ES_CONTINUOUS)


def test_archive_scan_obeys_disabled_and_excludes_current_window(cfg, monkeypatch):
    from plugins.qt_frontend import window_registry

    chat = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    chat._is_destroyed = False
    chat._current_session_id = "current"
    chat._displayed_session_id = "displayed"
    chat.history_manager = Mock()
    chat.history_manager.configured_auto_archive.return_value = []
    monkeypatch.setattr(window_registry, "alive_window_instances", lambda: [chat])
    chat.trigger_auto_archive_check()
    cfg.session_auto_archive_days.value = "14"
    chat.trigger_auto_archive_check()
    # The backend owns the setting and threshold. No days or storage options leave Qt.
    scan = chat.history_manager.configured_auto_archive
    assert scan.call_count == 2
    for receipt in scan.call_args_list:
        assert receipt.args == ()
        assert receipt.kwargs["exclude_ids"] == {"current", "displayed"}
    chat.history_manager.auto_archive_scan.assert_not_called()
