# -*- coding: utf-8 -*-
"""切页首绘合并化的 QStackedWidget 派生类（#25）。

背景（plan #24 实测）：会话切换顿挫的 88% 成分是切页后整页首次 paint
（propagate 8.4ms / paint 61.8ms），show 传播本身占比很小。本类把首绘
推迟到事件循环下一拍：切页期间冻结 updates，下一拍恢复时 Qt 语义保证
schedule 一次完整重绘——传播与首绘不再同拍串联，多次切页的首绘自然合并。

env 开关 ``DRIFOX_TAB_SWITCH_DEFERRED_PAINT``：默认开；``0``/``false``/``no``
走原生路径（可回退）。import 期读取固化，进程内不热变，对齐
webview_pool._load_max_idle_per_bucket 先例。
"""

from __future__ import annotations

import os

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QStackedWidget


def _load_deferred_paint_enabled() -> bool:
    """实验开关读取：缺失/空/未知值一律默认开，显式 0/false/no 关闭。"""
    v = os.environ.get("DRIFOX_TAB_SWITCH_DEFERRED_PAINT", "").strip().lower()
    return v not in ("0", "false", "no")


# perf: (#25) import 期固化开关，进程内不热变（实验按进程设 env 启动）
DEFERRED_PAINT_ENABLED = _load_deferred_paint_enabled()


class DeferredPaintStack(QStackedWidget):
    """setCurrent* 首绘推迟到下一拍合并（#25）。

    切页动作包裹 ``setUpdatesEnabled(False)`` → 原生切换 → 下一拍恢复。
    恢复（True）即 Qt 调度一次整页重绘；半途再次切页时 False 幂等（Qt 的
    updates 标志非计数），恢复任务由下一次 singleShot 覆盖，无泄漏。
    """

    def setCurrentWidget(self, widget) -> None:  # noqa: N802 (Qt 命名)
        # 单窗口内切项目也会重新激活当前页。冻结同一页会让父窗口只画出背景。
        if not DEFERRED_PAINT_ENABLED or self.currentWidget() is widget:
            super().setCurrentWidget(widget)
            return
        # perf: (#25) 切页冻结 updates，下一拍合并整页首绘（paint 61.8ms 不再
        # 与 show 传播同拍串联）
        self.setUpdatesEnabled(False)
        try:
            super().setCurrentWidget(widget)
        finally:
            QTimer.singleShot(0, self._flush_deferred_paint)

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802 (Qt 命名)
        if not DEFERRED_PAINT_ENABLED or self.currentIndex() == index:
            super().setCurrentIndex(index)
            return
        # perf: (#25) 同 setCurrentWidget：冻结 + 下一拍合并首绘
        self.setUpdatesEnabled(False)
        try:
            super().setCurrentIndex(index)
        finally:
            QTimer.singleShot(0, self._flush_deferred_paint)

    def _flush_deferred_paint(self) -> None:
        """下一拍恢复 updates（恢复即触发一次合并重绘）；幂等。"""
        if not self.updatesEnabled():
            self.setUpdatesEnabled(True)

    _fade_overlay = None  # 快照遮罩层（淡出期间驻留，完成后销毁）

    def abort_fade_overlay(self) -> None:
        """立即销毁残留的淡出快照层（程序化切页前调用）。

        用户点击页签的淡出未结束（170ms）时若发生程序化激活，旧页快照仍叠在
        栈顶，新页会从旧页快照底下「渐显」。直接清理，避免错位。
        """
        overlay = self._fade_overlay
        self._fade_overlay = None
        if overlay is None:
            return
        try:
            # 先停动画：淡出动画 target 是 overlay 的 opacity effect，
            # 下面 setGraphicsEffect(None) 会销毁 effect；动画仍在跑时
            # 驱动已销毁对象是野指针路径。
            anim = getattr(overlay, "_fade_anim", None)
            if anim is not None:
                anim.stop()
                anim.deleteLater()
        except RuntimeError:
            pass
        try:
            overlay.setGraphicsEffect(None)
            overlay.close()
            overlay.deleteLater()
        except RuntimeError:
            pass

    def set_current_widget_faded(self, widget) -> None:
        """[ANIM #A4] 带淡出过渡的切页（用户点击页签路径专用）。

        时序与 #25 一拍合并协同：先绘制保留透明背景的旧页快照，
        再走 setCurrentWidget 的冻结+下一拍合并首绘，快照遮罩叠栈顶遮住当拍
        视觉；淡出时长（EXIT_MS）远大于 singleShot(0) 的首绘拍，揭底时首绘
        已就绪，不露白。程序化/启动恢复批量切换走原 setCurrentWidget 豁免。
        系统「减少动态效果」开启时 motion 直通终值：跳过遮罩直接切页。
        收尾纪律同 #A1/#A3：effect 移除 + 层销毁 + 记账清空。
        """
        try:
            from PyQt5.QtCore import Qt
            from PyQt5.QtGui import QPixmap
            from PyQt5.QtWidgets import QLabel, QWidget

            from app.utils.design_tokens import Animations
            from app.utils.motion import fade_widget

            # 上一次淡出未结束（快速连点页签）时先拆掉旧快照层：否则会叠两层
            # 遮罩，新层盖住旧层但旧层仍在栈顶区域参与合成。
            self.abort_fade_overlay()
            old = self.currentWidget()
            if old is None or old is widget or not Animations.motion_enabled():
                self.setCurrentWidget(widget)
                return
            # grab() 会用 Window 调色板填满透明页。只绘制页面自身内容与子控件，
            # 让底层主题背景在整个淡出过程中持续透出。
            dpr = old.devicePixelRatioF()
            pix = QPixmap(old.size() * dpr)
            pix.setDevicePixelRatio(dpr)
            pix.fill(Qt.transparent)
            old.render(pix, flags=QWidget.DrawChildren)
            self.setCurrentWidget(widget)  # 冻结 + 下一拍合并首绘
            overlay = QLabel(self)
            overlay.setPixmap(pix)
            overlay.setGeometry(self.rect())
            overlay.setScaledContents(True)
            overlay.setAttribute(Qt.WA_TransparentForMouseEvents)
            overlay.show()
            overlay.raise_()
            self._fade_overlay = overlay

            def _cleanup():
                try:
                    overlay.setGraphicsEffect(None)
                    overlay.close()
                    overlay.deleteLater()
                except RuntimeError:
                    pass
                if getattr(self, "_fade_overlay", None) is overlay:
                    self._fade_overlay = None

            fade_widget(overlay, 0.0, duration=Animations.EXIT_MS, on_finished=_cleanup)
        except Exception:
            # 过渡失败不影响切换功能：兜底直达目标页
            self.setCurrentWidget(widget)
