# -*- coding: utf-8 -*-
"""MaskDialog 关闭兜底守卫：淡出动画失效时强制收尾

## 症状
遮罩弹窗（ConfirmDialog / InfoDialog / 各插件 MaskDialogBase 子类）打开后
按钮点不动、遮罩也点不掉，整窗卡在屏幕上，只能重启进程。

## 根因（qfluentwidgets/components/dialog_box/mask_dialog_base.py）

``MaskDialogBase.done()`` 不直接关窗，而是把真正的关闭推迟到淡出动画结束：

    opacityEffect = QGraphicsOpacityEffect(self)
    self.setGraphicsEffect(opacityEffect)
    opacityAni = QPropertyAnimation(opacityEffect, b'opacity', self)
    opacityAni.finished.connect(lambda: self._onDone(code))   # 唯一出口
    opacityAni.start()

动画只要不发出 ``finished``，``_onDone`` 不执行 → ``QDialog.done`` 永不调用
→ ``exec_()`` 不返回 → 窗口仍然可见且仍然是模态，按钮/遮罩全部「点了没反应」。

实测打断点（tmp 探针，逐条验证）：

1. **effect 被替换或清除**：``QWidget::setGraphicsEffect`` 析构旧 effect，
   动画的 targetObject 随之失效，``QPropertyAnimation`` 停止且**不发射
   finished**（实测：清掉 effect 后 2s，done 仍未调用）。
   触发源包括 ``MaskDialogBase.showEvent`` 自己（每次 show 都新建一个 effect，
   淡出期间若窗口又被 show 一次，正在跑的淡出动画立刻死掉）。
2. **done 被重入**：连点按钮 / 按钮加遮罩都会被各调一次 ``done()``；每次重入
   都新建 effect，把上一轮淡出动画杀掉重启。人手点得比 100ms 快时，
   动画一直在重启，窗口一直关不掉。

关闭完全依赖一个可能被打断的动效，属于结构性缺陷，必须兜底。

## 修法

patch 三个方法（不改进程内 venv 库，遵循宿主对 qfluentwidgets 的一贯做法）：

- ``showEvent``：重置本轮标记（每轮显示独立编号）
- ``done``：只让第一轮启动淡出动画，重复 done 直接忽略（防连点重启）；
  同时挂 ``FALLBACK_MS`` 兜底定时器
- ``_onDone``：标记本轮已正常收尾

兜底到点后仍满足「同一轮显示 + 未完成 + 仍可见」时，清掉 effect 并直接
``QDialog.done``，保证模态锁一定释放。正常路径下 effect 动画 ~100ms 完成，
定时器到点时窗口已不可见，零行为变化。
"""

from __future__ import annotations

from loguru import logger
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog

# 淡出动画 100ms；兜底留 4 倍余量，既让正常动画跑完，又不让用户等太久
FALLBACK_MS = 400


def install_guard() -> bool:
    """安装 MaskDialog 关闭兜底（幂等）。需 qfluentwidgets 已可导入。

    Returns:
        True = 本次已安装；False = 已装过
    """
    try:
        from qfluentwidgets import MaskDialogBase
    except Exception as e:  # noqa: BLE001 - 无 GUI 依赖的环境（CLI 分支）直接跳过
        logger.debug(f"[MaskDialogGuard] 跳过安装：{e}")
        return False

    if getattr(MaskDialogBase.done, "_drifox_guarded", False):
        return False

    original_done = MaskDialogBase.done
    original_on_done = MaskDialogBase._onDone
    original_show = MaskDialogBase.showEvent

    def _guarded_show(self, e):
        # 每轮显示独立编号：兜底只在「本轮显示仍未收尾」时生效，
        # 防止上一轮的定时器把复用实例的新一轮弹窗关掉。
        self._drifox_mask_show_token = object()
        self._drifox_mask_done_pending = False
        self._drifox_mask_done_finished = False
        return original_show(self, e)

    def _guarded_done(self, code):
        first = not getattr(self, "_drifox_mask_done_pending", False)
        self._drifox_mask_done_pending = True
        # 只有第一轮需要启动淡出动画：重入 done（连点 / 按钮+遮罩）
        # 若再走原实现会新建 effect 并杀掉正在跑的淡出动画，形成
        # 「动画一直重启、窗口一直关不掉」的自锁。
        if first:
            original_done(self, code)

        token = getattr(self, "_drifox_mask_show_token", None)

        def _ensure_closed():
            try:
                if getattr(self, "_drifox_mask_show_token", None) is not token:
                    return  # 已进入下一轮显示
                if getattr(self, "_drifox_mask_done_finished", False):
                    return  # 动画正常收尾
                if not self.isVisible():
                    return
                logger.warning(f"[MaskDialogGuard] 淡出动画未完成，强制关闭 {type(self).__name__} (code={code})")
                self.setGraphicsEffect(None)
                QDialog.done(self, code)
            except RuntimeError:
                # 对话框已销毁：无需收尾
                pass

        try:
            QTimer.singleShot(FALLBACK_MS, _ensure_closed)
        except RuntimeError:
            pass

    def _guarded_on_done(self, code):
        if getattr(self, "_drifox_mask_done_pending", False):
            self._drifox_mask_done_finished = True
        return original_on_done(self, code)

    # setattr 而非直接赋值：pyright 对 FunctionType 的自定义属性会报错
    setattr(_guarded_show, "_drifox_guarded", True)
    setattr(_guarded_done, "_drifox_guarded", True)
    setattr(_guarded_on_done, "_drifox_guarded", True)
    MaskDialogBase.showEvent = _guarded_show
    MaskDialogBase.done = _guarded_done
    MaskDialogBase._onDone = _guarded_on_done
    return True
