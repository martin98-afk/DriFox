"""从工程根运行 python -m tests.perf.probe_desktop_residency，在隔离数据目录启动完整应用。"""

import os
import sys
import tempfile
import traceback
from time import perf_counter
from unittest.mock import patch

import psutil

from tests._desktop_isolation import isolate_desktop


def _scenario(report):
    # 等应用自己完成初始化。提前导入窗口模块会把本应测到的开销移出启动过程。
    deadline = perf_counter() + 40
    while perf_counter() < deadline:
        yield 100
        if "plugins.qt_frontend.main_widget" not in sys.modules:
            continue
        from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

        tm = TabManagerWindow.get_instance()
        chat = tm.get_current_window() if tm else None
        if chat and chat.isVisible() and not chat._initialization_in_progress:
            break
    else:
        raise TimeoutError("主窗口未完成初始化")

    from plugins.extension_host.managers.plugin_manager import PluginManager

    count = len(PluginManager.get_instance().list_plugins())
    yield 1500
    report(f"就绪，发现 {count} 个插件")
    for index, rounds in enumerate((20, 200, 200), 1):
        current = chat.session_manager.create_new_session()
        for i in range(rounds):
            current.messages.append({"role": "user", "content": f"问题 {i}：请回复一段较长的说明文本。" * 3})
            current.messages.append(
                {"role": "assistant", "content": f"回答 {i}：" + "这是用于撑起批次与滚动的填充内容。" * 20}
            )
        chat._display_current_session()
        chat._release_inactive_session_messages()
        yield 1800
        report(f"会话 {index}，{rounds} 轮")
    yield 9000
    report("空闲 9 秒")


def _run():
    isolate_desktop()
    from PyQt5.QtCore import QTimer, Qt
    from PyQt5.QtWidgets import QApplication

    import main

    process = psutil.Process()
    original = QApplication.exec_
    complete = False

    def execute():
        assert QApplication.platformName() == "offscreen"
        ticks = [perf_counter()]
        heartbeat = QTimer()
        heartbeat.setTimerType(Qt.TimerType.PreciseTimer)
        heartbeat.timeout.connect(lambda: ticks.append(perf_counter()))
        heartbeat.start(8)

        def report(stage):
            ticks.append(perf_counter())
            gaps = sorted((b - a) * 1000 for a, b in zip(ticks, ticks[1:]))
            memory = process.memory_info()
            private = f" private={memory.private / 1e6:.1f} MB" if hasattr(memory, "private") else ""
            peak = getattr(memory, "peak_wset", None)
            high_water = f" peakRSS={peak / 1e6:.1f} MB" if peak is not None else ""
            print(
                f"[desktop] {stage} RSS={memory.rss / 1e6:.1f} MB{private}{high_water} "
                f"p95={gaps[int(len(gaps) * 0.95)]:.1f} ms max={max(gaps):.1f} ms "
                f"超过 32 ms 共 {sum(gap > 32 for gap in gaps)} 次",
                flush=True,
            )
            ticks[:] = [perf_counter()]

        steps = _scenario(report)

        def advance():
            nonlocal complete
            try:
                delay = next(steps)
            except StopIteration:
                complete = True
                QApplication.quit()
            except Exception:
                traceback.print_exc()
                QApplication.exit(1)
            else:
                QTimer.singleShot(delay, advance)

        advance()
        result = original()
        return result if complete else 1

    with patch.object(QApplication, "exec_", staticmethod(execute)):
        main.main()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="drifox-probe-", ignore_cleanup_errors=True) as data:
        os.environ.update(
            DRIFOX_DATA_DIR=data,
            DRIFOX_UI_VISIBLE="0",
            DRIFOX_UI_TEST_SERVER="",
            DRIFOX_NO_CODEBUDDY_REFRESH="1",
            DRIFOX_SERVO_SWEEP="0",
            LOGURU_LEVEL="ERROR",
        )
        _run()
