# -*- coding: utf-8 -*-
"""MaskDialog 关闭兜底回归测试

背景：qfluentwidgets 的 ``MaskDialogBase.done()`` 不直接关闭对话框，而是把
真正的 ``QDialog.done`` 推迟到淡出动画 ``finished``。effect 被替换/清除、
done 被重入重启动画时该信号永不发射 → ``exec_()`` 不返回、窗口保持模态，
表现为「按钮点不动、遮罩也点不掉」。

本文件锁定 ``app/utils/mask_dialog_guard.py`` 的兜底行为：
1. 正常路径不受影响（关闭仍由 100ms 淡出动画完成）；
2. effect 在淡出途中被清掉时，仍能在 ``FALLBACK_MS`` 内收尾；
3. ``done()`` 被重入（连点/按钮+遮罩）不重启动画，第一次即关；
4. 淡入动画收尾那一刻点击取消（真实自锁窗口）也能关掉；
5. 幂等安装。
"""

import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton
from PySide6.QtTest import QTest


def _ensure_guard():
    from app.utils.mask_dialog_guard import install_guard

    install_guard()


def _host():
    from PySide6.QtWidgets import QWidget

    host = getattr(_host, "_instance", None)
    if host is None:
        host = QWidget()
        host.resize(1400, 800)
        host.show()
        host.setAttribute(Qt.WA_DontShowOnScreen, True)
        _host._instance = host  # 挂引用：否则 Python 侧回收宿主会连带析构弹窗
    return host


def _dialog(**kwargs):
    from app.widgets.common_dialogs import ConfirmDialog

    _ensure_guard()
    return ConfirmDialog(
        title=kwargs.get("title", "删除服务商"),
        content=kwargs.get("content", "确定要删除吗？\n删除后将不再出现在列表中。"),
        confirm_text="删除",
        cancel_text="取消",
        parent=_host(),
    )


def _click_cancel(dlg):
    buttons = [b for b in dlg.widget.findChildren(QPushButton) if b.text() == "取消"]
    assert buttons, "找不到取消按钮"
    QTest.mouseClick(buttons[0], Qt.LeftButton)


def _run_with_actions(qapp, dlg, actions, timeout_ms=3000):
    """启动 exec_，按 (延迟 ms, 回调) 触发动作，返回 (用时, 是否仍可见)"""
    from PySide6.QtCore import QTimer

    for delay, callback in actions:
        QTimer.singleShot(delay, callback)
    start = time.time()
    # exec_ 期间用 watchdog 兜住测试自身：真的挂住时也能退出
    fired = {"timeout": False}

    def _watchdog():
        fired["timeout"] = True
        dlg.setGraphicsEffect(None)
        dlg.reject()

    QTimer.singleShot(timeout_ms, _watchdog)
    dlg.exec()
    return time.time() - start, fired["timeout"]


class TestMaskDialogCloseGuard:
    def test_guard_install_idempotent(self, qapp):
        from qfluentwidgets import MaskDialogBase

        from app.utils.mask_dialog_guard import install_guard

        assert install_guard() in (True, False)
        assert install_guard() is False
        assert getattr(MaskDialogBase.done, "_drifox_guarded", False)

    def test_normal_close_unaffected(self, qapp):
        """正常关闭仍走淡出动画，不应等兜底定时器"""
        from app.utils.mask_dialog_guard import FALLBACK_MS

        dlg = _dialog()
        got = {"cancelled": False}
        dlg.cancelled.connect(lambda: got.__setitem__("cancelled", True))
        elapsed, timed_out = _run_with_actions(qapp, dlg, [(50, lambda: _click_cancel(dlg))])

        assert not timed_out
        assert got["cancelled"], "未发出 cancelled 信号"
        assert not dlg.isVisible(), "对话框仍然可见"
        assert elapsed * 1000 < FALLBACK_MS, f"走了兜底路径才对（{elapsed:.3f}s）"

    def test_effect_cleared_mid_fade_still_closes(self, qapp):
        """淡出动画被清 effect 打断：仍在 FALLBACK_MS 内收尾"""
        from app.utils.mask_dialog_guard import FALLBACK_MS

        dlg = _dialog()
        got = {"cancelled": False}
        dlg.cancelled.connect(lambda: got.__setitem__("cancelled", True))
        elapsed, timed_out = _run_with_actions(
            qapp,
            dlg,
            [
                (30, lambda: _click_cancel(dlg)),
                (45, lambda: dlg.setGraphicsEffect(None)),
            ],
        )

        assert not timed_out, "exec_ 未返回（兜底失效）"
        assert got["cancelled"]
        assert not dlg.isVisible()
        assert elapsed * 1000 < FALLBACK_MS + 400, f"兜底太慢：{elapsed:.3f}s"

    def test_reentrant_done_does_not_stall(self, qapp):
        """done 重入（连点）不重启淡出动画，窗口必须关掉"""
        dlg = _dialog(title="连点", content="连点取消")
        got = {"count": 0}
        dlg.cancelled.connect(lambda: got.__setitem__("count", got["count"] + 1))

        def spam():
            for _ in range(6):
                _click_cancel(dlg)
                qapp.processEvents()

        elapsed, timed_out = _run_with_actions(qapp, dlg, [(40, spam)])

        assert not timed_out
        assert got["count"] > 0
        assert not dlg.isVisible(), "重入 done 后窗口仍未关闭"
        assert elapsed < 1.0, f"重入 done 导致关闭变慢：{elapsed:.3f}s"

    def test_fallback_not_triggered_on_next_show(self, qapp):
        """复用同一实例再次显示时，上一轮的兜底不得关掉新一轮弹窗"""
        from PySide6.QtCore import QTimer

        from app.utils.mask_dialog_guard import FALLBACK_MS

        dlg = _dialog(title="复用", content="第一轮")
        got = {"count": 0}
        dlg.cancelled.connect(lambda: got.__setitem__("count", got["count"] + 1))

        QTimer.singleShot(30, lambda: _click_cancel(dlg))
        first_elapsed, first_timeout = _run_with_actions(qapp, dlg, [])
        assert not first_timeout and not dlg.isVisible()

        # 立刻重新显示：上一轮的兜底定时器仍在排队，不能把新窗口关掉
        def recheck():
            dlg.show()
            qapp.processEvents()

        QTimer.singleShot(0, recheck)
        deadline = time.time() + (FALLBACK_MS / 1000) * 2
        while time.time() < deadline:
            qapp.processEvents()
            time.sleep(0.01)
        assert dlg.isVisible(), "上一轮的兜底把新一轮弹窗关掉了"
        dlg.setGraphicsEffect(None)
        dlg.reject()

    def test_click_at_fade_in_finish(self, qapp):
        """在淡入动画收尾瞬间点击取消：真实自锁窗口，仍必须关得掉

        实测（无守卫对照，tmp 探针）：淡入 200ms，点击落在 185~200ms 之间时
        ``showEvent`` 的淡入动画 finished 回调执行 ``setGraphicsEffect(None)``，
        正好把 done() 刚挂上的淡出动画连带杀掉 → done 永不调用、窗口卡死。
        该区间 4/4 复现，区间外 0/5。装守卫后同一区间 10/10 正常。
        """
        dlg = _dialog(title="淡入收尾点击", content="确定要删除吗？")
        got = {"cancelled": False}
        dlg.cancelled.connect(lambda: got.__setitem__("cancelled", True))

        elapsed, timed_out = _run_with_actions(qapp, dlg, [(190, lambda: _click_cancel(dlg))])

        assert not timed_out, "exec_ 未返回（淡入/淡出竞态导致自锁）"
        assert got["cancelled"]
        assert not dlg.isVisible(), "窗口仍卡在屏幕上"
        assert elapsed < 1.2, f"关闭被兜底拖慢：{elapsed:.3f}s"
