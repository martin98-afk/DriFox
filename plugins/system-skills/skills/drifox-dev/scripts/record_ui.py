"""把一个使用 ui_app 的 pytest 用例录成带原始帧时间的 PNG 序列。"""

import argparse
import sys
import time
from pathlib import Path

import pytest


class WindowRecording:
    def __init__(self, directory, interval_ms, tail_ms, capture_type):
        self.directory = directory
        self.interval_ms = interval_ms
        self.tail_ms = tail_ms
        self.capture_type = capture_type

    def pytest_collection_modifyitems(self, items):
        if len(items) != 1 or "ui_app" not in items[0].fixturenames:
            raise pytest.UsageError("请指定唯一的、使用 ui_app 的测试节点（参数化用例需要带 [参数]）。")

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_call(self, item):
        import cv2
        from PyQt5 import sip
        from PyQt5.QtTest import QTest
        from PyQt5.QtWidgets import QApplication

        window = item.funcargs["ui_app"]["tm"]
        old_geometry = window.saveGeometry()
        rows = []
        events = []
        bar = item.funcargs["ui_app"]["chat_window"].chat_scroll_area.verticalScrollBar()

        def pressed():
            events.append(("press", time.perf_counter_ns(), bar.sliderPosition()))

        def released():
            events.append(("release", time.perf_counter_ns(), bar.sliderPosition()))

        bar.sliderPressed.connect(pressed)
        bar.sliderReleased.connect(released)
        errors = []
        controller = None
        try:
            window.showNormal()
            window.move(QApplication.primaryScreen().availableGeometry().topLeft())
            capture = self.capture_type(
                window_hwnd=int(window.winId()), cursor_capture=False, minimum_update_interval=self.interval_ms
            )

            @capture.event
            def on_frame_arrived(frame, control):
                try:
                    received = time.perf_counter_ns()
                    name = f"frame-{len(rows):05d}.png"
                    # 回调结束后底层缓冲失效，在回调内编码。Path 支持中文目录。
                    ok, encoded = cv2.imencode(".png", frame.frame_buffer[:, :, :3], [cv2.IMWRITE_PNG_COMPRESSION, 1])
                    if not ok:
                        raise OSError("PNG 编码失败")
                    (self.directory / name).write_bytes(encoded.tobytes())
                    rows.append((name, frame.timespan, received))
                except Exception as exc:
                    errors.append(str(exc))
                    control.stop()

            @capture.event
            def on_closed():
                pass

            controller = capture.start_free_threaded()
            result = yield
            # 断言通过时桌面可能仍显示上一合成帧，继续泵真实事件循环。
            if self.tail_ms:
                QTest.qWait(self.tail_ms)
        finally:
            try:
                if controller is not None:
                    controller.stop()
            finally:
                if not sip.isdeleted(bar):
                    bar.sliderPressed.disconnect(pressed)
                    bar.sliderReleased.disconnect(released)
                if not sip.isdeleted(window):
                    window.restoreGeometry(old_geometry)
                if rows:
                    self.save_timeline(rows, events)
        if errors or not rows:
            pytest.fail("窗口录制失败：" + ("。".join(errors) or "没有收到窗口帧"))
        return result

    def save_timeline(self, rows, events):
        csv = ["file,elapsed_ms,received_ms"]
        origin = rows[0][2]
        playlist = ["ffconcat version 1.0"]
        for i, (name, stamp, received) in enumerate(rows):
            csv.append(f"{name},{(stamp - rows[0][1]) / 10000:.3f},{(received - origin) / 1e6:.3f}")
            playlist.extend([f"file '{name}'", "option framerate 1000"])
            if i + 1 < len(rows):
                playlist.append(f"duration {(rows[i + 1][1] - stamp) / 10000000:.7f}")
        actions = ["slider_event,received_ms,position"]
        actions.extend(f"{name},{(stamp - origin) / 1e6:.3f},{pos}" for name, stamp, pos in events)
        (self.directory / "actions.csv").write_text("\n".join(actions) + "\n", encoding="utf-8")
        (self.directory / "frames.csv").write_text("\n".join(csv) + "\n", encoding="utf-8")
        (self.directory / "frames.ffconcat").write_text("\n".join(playlist) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", help="tests/ui/文件.py::用例名[参数]")
    parser.add_argument("--out", required=True, type=Path, help="新的输出目录")
    parser.add_argument("--interval-ms", type=int, default=33, help="请求的最小帧间隔，0 表示不主动限帧")
    parser.add_argument("--tail-ms", type=int, default=300, help="用例通过后继续捕获窗口的毫秒数")
    args = parser.parse_args()
    if sys.platform != "win32" or min(args.interval_ms, args.tail_ms) < 0:
        parser.error("需要 Windows 桌面，帧间隔和尾段时长必须为非负整数")
    try:
        from windows_capture import WindowsCapture
    except ImportError:
        parser.error("请给测试解释器安装 windows-capture")
    if not Path("tests/ui/conftest.py").is_file():
        parser.error("请在 DriFox 仓库根目录运行")
    if args.out.exists():
        parser.error("输出目录已存在，请为本次录制指定新目录")
    args.out.mkdir(parents=True)
    sys.path.insert(0, str(Path.cwd()))
    recording = WindowRecording(args.out.resolve(), args.interval_ms, args.tail_ms, WindowsCapture)
    return pytest.main(["-q", "-p", "no:cacheprovider", args.node], plugins=[recording])


if __name__ == "__main__":
    sys.exit(main())
