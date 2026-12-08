"""在独立数据目录中启动打包的 DriFox，验证浏览器插件、Servo 和平台视频桥。"""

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
                        report("文档加载失败")
                        return
                    view.page().runJavaScript(
                        "[document.title, document.querySelector('p').textContent]",
                        lambda value: report(json.dumps(value)),
                    )

            view.loadFinished.connect(read_page)
            view.setUrl(url)
        except Exception:
            report(traceback.format_exc())

    QTimer.singleShot(1500, open_browser)


def check(executable):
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


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve())
