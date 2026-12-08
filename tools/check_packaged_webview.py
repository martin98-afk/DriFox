"""在独立数据目录中启动打包的 DriFox，验证浏览器插件、Servo 和平台视频桥。"""

import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback


def register_ui(registry):
    """此文件作为一次性 UI 插件运行在待验证的发行包内。"""
    import ctypes
    from PyQt5.QtCore import QTimer, QUrl

    result = Path(os.environ["DRIFOX_WEBVIEW_CHECK_RESULT"])

    def report(text):
        pending = result.with_suffix(".tmp")
        pending.write_text(text, encoding="utf-8")
        pending.replace(result)

    def verify_document(value, card, view):
        clip = os.environ.get("DRIFOX_WEBVIEW_CHECK_VIDEO")
        if value != ["Servo", "已渲染"] or not clip:
            report(json.dumps(value))
            return
        from ui_plugin_browser.browser_view import _PLAYER

        card.show()
        player = view._select_view(_PLAYER)
        player.setUrl(QUrl("about:blank"))
        if player._error_label is not None:
            report(player._error_label.text())
            return
        encoded = base64.b64encode(Path(clip).read_bytes()).decode("ascii")
        script = """
        (() => {
            if (!document.body) return null;
            let video = document.querySelector("video");
            if (!video) {
                video = document.createElement("video");
                video.muted = true;
                video.playsInline = true;
                video.onloadedmetadata = () => { video.currentTime = 0.5; };
                document.body.appendChild(video);
                video.src = "data:video/mp4;base64," + %s;
            }
            return [video.readyState, video.currentTime, video.videoWidth, video.videoHeight, video.error?.code || 0];
        })()
        """ % json.dumps(encoded)
        deadline = time.monotonic() + 25

        def decoded(state):
            if isinstance(state, list) and len(state) == 5:
                ready, position, width, height, error = state
                if error:
                    report(f"系统播放器解码失败，MediaError={error}")
                    return
                if ready >= 2 and position >= 0.49 and [width, height] == [48, 32]:
                    report(json.dumps(value))
                    return
            if time.monotonic() >= deadline:
                report(f"系统播放器未解码测试帧，最后状态 {state!r}")
                return
            QTimer.singleShot(200, check_frame)

        def check_frame():
            player.runJavaScript(script, decoded)

        QTimer.singleShot(300, check_frame)

    def open_browser():
        try:
            from ui_plugin_browser.browser_window import BrowserWindowCard
            from app.widgets.servo_view import servo_host_path

            root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent / "lib"))
            bin_dir = root / "native/bin"
            host = servo_host_path()
            assert host and host.parent.samefile(bin_dir), host
            if sys.platform in ("win32", "darwin"):
                name = "drifox_browser_webview2.dll" if sys.platform == "win32" else "libdrifox_browser_webview2.dylib"
                bridge = ctypes.CDLL(str(bin_dir / name))
                for symbol in ("player_create", "player_command", "player_events", "player_destroy", "player_free_string"):
                    getattr(bridge, symbol)
            else:
                assert (root / "plugins/browser/ui/gtk_video_host.py").is_file()
            assert (root / "app/resources/web/servo-scrollbars.js").is_file()
            assert not any(root.rglob("*Qt5WebEngineCore*"))
            assert not any(root.rglob("QtWebEngineCore.framework"))
            card = BrowserWindowCard()
            registry._package_check_card = card
            view = card._current_view()
            url = QUrl.fromLocalFile(str(result.with_suffix(".html")))

            def read_page(ok):
                if view.url() == url:
                    if not ok:
                        report("Servo 文档加载失败：" + (view._view._error or view._view._stderr or url.toString()))
                        return
                    view.page().runJavaScript(
                        "[document.title, document.querySelector('p').textContent]",
                        lambda value: verify_document(value, card, view),
                    )

            view.loadFinished.connect(read_page)
            view.setUrl(url)
        except Exception:
            report(traceback.format_exc())

    QTimer.singleShot(1500, open_browser)


def check(executable, video=None):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        root = Path(directory)
        plugin = root / "plugins/package-check"
        (plugin / "ui").mkdir(parents=True)
        (plugin / ".drifox-plugin").mkdir()
        (plugin / ".drifox-plugin/plugin.json").write_text(json.dumps({
            "name": "package-check", "version": "1.0.0", "api_version": 2, "components": {"ui": True}
        }), encoding="utf-8")
        (plugin / "ui/__init__.py").write_bytes(Path(__file__).read_bytes())
        result = root / "result.json"
        result.with_suffix(".html").write_bytes("<!doctype html><meta charset=utf-8><title>Servo</title><p>已渲染</p>".encode())
        env = dict(os.environ, DRIFOX_DATA_DIR=directory, DRIFOX_WEBVIEW_CHECK_RESULT=str(result),
                   QT_QPA_PLATFORM="offscreen", LIBGL_ALWAYS_SOFTWARE="1")
        if video is not None:
            env["DRIFOX_WEBVIEW_CHECK_VIDEO"] = str(video.resolve(strict=True))
            env["QT_QPA_PLATFORM"] = {"win32": "windows", "darwin": "cocoa", "linux": "xcb"}[sys.platform]
        else:
            env.pop("DRIFOX_WEBVIEW_CHECK_VIDEO", None)
        for key in ("DRIFOX_SERVO_HOST", "PYTHONPATH", "PYTHONHOME"):
            env.pop(key, None)
        with (root / "startup.log").open("wb") as log:
            proc = subprocess.Popen([str(executable)], cwd=directory, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 90
                while not result.exists() and proc.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.1)
                if not result.exists():
                    tail = (root / "startup.log").read_text(encoding="utf-8", errors="replace")[-3000:]
                    raise RuntimeError(f"打包浏览器未返回结果（exit={proc.poll()}）\n{tail}")
                data = result.read_text(encoding="utf-8")
                try:
                    content = json.loads(data)
                except json.JSONDecodeError as exc:
                    raise RuntimeError(data) from exc
                if content != ["Servo", "已渲染"]:
                    raise RuntimeError(data)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
        print("打包浏览器已通过 Servo 加载测试文档并回读正文。")
        if video is not None:
            print("平台播放器已解码 H.264 测试视频并定位到 0.5 秒。")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("executable", type=Path)
    parser.add_argument("--video", type=Path, help="在隔离原生桌面中验证平台 H.264 解码")
    args = parser.parse_args()
    check(args.executable.resolve(), args.video)
