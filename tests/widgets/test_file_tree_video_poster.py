"""文件树视频：封面和播放器各自的生命周期，避免仅凭播放进度判断有画面。"""

import sys
import threading
from importlib import import_module
from pathlib import Path

import pytest
from PyQt5.QtCore import QBuffer, QIODevice, QSizeF, Qt
from PyQt5.QtGui import QColor, QImage
from PyQt5.QtMultimedia import QMediaPlayer

preview = import_module("plugins.file-tree.ui.preview")


def _png(color):
    image = QImage(160, 90, QImage.Format_RGB32)
    image.fill(QColor(color))
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    assert image.save(buf, "PNG")
    return bytes(buf.data())


@pytest.fixture
def view(qtbot, monkeypatch):
    # Qt5 的 AVFoundation 在 offscreen 上不能播放，测试仍走真实的布局、信号和后台任务。
    class Player(QMediaPlayer):
        playback = QMediaPlayer.StoppedState

        def setMedia(self, media):  # noqa: N802
            pass

        def state(self):
            return self.playback

        def play(self):
            self.playback = self.PlayingState
            self.stateChanged.emit(self.playback)

        def pause(self):
            self.playback = self.PausedState
            self.stateChanged.emit(self.playback)

    monkeypatch.setattr(preview, "QMediaPlayer", Player)
    page = preview.FilePreviewPage()
    qtbot.addWidget(page)
    page.resize(680, 440)
    page.show()
    yield page._media_view
    page.close()


def test_video_has_cover_before_play_and_on_revisit(view, qtbot, tmp_path, monkeypatch):
    calls = []
    clip = tmp_path / "开头有黑场 #1.mp4"
    clip.write_bytes(b"video")
    png = _png("#159863")

    def extract(path, *, max_side):
        calls.append((threading.get_ident(), path, max_side))
        return png

    monkeypatch.setattr(preview, "video_poster", extract)
    page = view.window()
    assert page.load(str(clip))

    def green():
        image = view._video_host.grab().toImage()
        return image.pixelColor(image.width() // 3, image.height() // 2).name() == "#159863"

    qtbot.waitUntil(green, timeout=1800)
    assert view._player.state() == QMediaPlayer.StoppedState
    assert len(calls) == 1 and calls[0][0] != threading.get_ident()
    assert calls[0][1:] == (str(clip), 1920)
    assert view._poster.isVisible()
    first = view._player
    page.hide()
    assert view.is_stopped() and not view._poster.isVisible()
    page.show()
    qtbot.waitUntil(green)
    assert len(calls) == 1
    if sys.platform == "darwin":
        assert view._player is not first
    clip.write_bytes(b"changed video")
    page.load(str(clip))
    qtbot.waitUntil(lambda: len(calls) == 2 and green())


def test_cover_prevents_stale_load_and_keeps_playback_visible(view, qtbot, tmp_path, monkeypatch):
    a, b = tmp_path / "a.mp4", tmp_path / "b.mp4"
    a.write_bytes(b"video a")
    b.write_bytes(b"video b")
    red, green = _png("red"), _png("green")
    entered, release, returned = threading.Event(), threading.Event(), threading.Event()

    def extract(path, *, max_side):
        if path == str(a):
            entered.set()
            release.wait(3)
            returned.set()
            return red
        return green

    monkeypatch.setattr(preview, "video_poster", extract)
    page = view.window()
    try:
        assert page.load(str(a))
        assert view.isVisible() and view._poster.isVisible()
        qtbot.waitUntil(entered.is_set, timeout=1800)
        assert page.load(str(b))
    finally:
        release.set()
    qtbot.waitUntil(returned.is_set)
    poster = view._poster
    qtbot.waitUntil(lambda: not poster.image.isNull())
    assert poster.image.pixelColor(0, 0) == QColor("green")
    qtbot.mouseClick(poster, Qt.LeftButton)
    assert view._player.state() == QMediaPlayer.PlayingState
    assert poster.isVisible()  # PlayingState 早于视频画面
    if isinstance(view._video, preview._SceneVideoView):
        view._video_output.nativeSizeChanged.emit(QSizeF(160, 90))
    else:
        view._on_position(120)
    qtbot.waitUntil(poster.isHidden)
    qtbot.keyClick(view, Qt.Key_Space)
    assert view._player.state() == QMediaPlayer.PausedState and poster.isHidden()
    view._on_status(QMediaPlayer.EndOfMedia)
    assert poster.isVisible() and poster.image.pixelColor(0, 0) == QColor("green")
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF mock audio")
    view.load(str(audio), "audio")
    assert poster.isHidden() and poster.image.isNull()
    assert view._audio_card.isVisible()


def test_decoder_unavailable_keeps_play_clickable_and_retries(view, qtbot, tmp_path, monkeypatch):
    clip = tmp_path / "sample.mp4"
    clip.write_bytes(b"video")
    results = iter([b"", _png("gold")])
    monkeypatch.setattr(preview, "video_poster", lambda *a, **k: next(results))
    page = view.window()
    assert page.load(str(clip))
    qtbot.waitUntil(lambda: view._poster_job is None)
    assert view._poster.isVisible() and view._poster.image.isNull()
    assert view._controls.isVisible() and not view._error_label.isVisible()
    qtbot.mouseClick(view._poster, Qt.LeftButton)
    assert view._player.state() == QMediaPlayer.PlayingState
    assert page.load(str(clip))
    qtbot.waitUntil(lambda: not view._poster.image.isNull())
    assert view._poster.image.pixelColor(0, 0) == QColor("gold")


def test_shared_extractor_skips_black_frames_and_limits_ffmpeg(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from plugins.qt_frontend.utils import video_poster

    clip = tmp_path / "中文 #1.webm"
    clip.touch()
    black, visible = _png("#030303"), _png("#174283")
    frames = iter([black, visible])
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        assert args[args.index("-i") + 1] == str(clip)
        assert args[args.index("-protocol_whitelist") + 1] == "file"
        assert "1920" in args[args.index("-vf") + 1]
        assert kwargs["timeout"] == 5
        return SimpleNamespace(returncode=0, stdout=next(frames))

    monkeypatch.setattr(video_poster, "_mac_poster", lambda *args: b"")
    monkeypatch.setenv("DRIFOX_FFMPEG", "/test/ffmpeg")
    monkeypatch.setattr(video_poster.subprocess, "run", run)
    assert video_poster.video_poster(clip, max_side=4096) == visible
    assert len(calls) == 2
    assert float(calls[1][calls[1].index("-ss") + 1]) > 0
    assert video_poster._choose([b"", black, b"bad image"]) == black


@pytest.mark.skipif(sys.platform != "darwin", reason="需要 AVFoundation")
def test_bundled_video_reaches_preview_before_play(view, qtbot):
    pytest.importorskip("AVFoundation")
    clip = Path(__file__).parents[1] / "fixtures/webview-h264.mp4"
    assert view.window().load(str(clip))
    qtbot.waitUntil(lambda: not view._poster.image.isNull(), timeout=5000)
    assert view._poster.image.size().width() == 48
    assert view._player.state() == QMediaPlayer.StoppedState
