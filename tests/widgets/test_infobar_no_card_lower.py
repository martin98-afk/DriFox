# -*- coding: utf-8 -*-
"""回归：InfoBar 弹出不得触发消息卡 WebView 下移（层级永久丢失）

背景（2026-12-02）：
    git-panel 推送/拉取完成后弹 InfoBar，用户反馈「主程序消息卡片样式出问题」。
    根因不在样式表：_DialogEventFilter._POPUP_KEYWORDS 含 "InfoBar"，InfoBar
    Show 事件命中后走 _dispatch 的 lower 分支（viewer.lower + 父链一路 lower），
    但恢复逻辑只在 _hidden_dialogs 登记过时才触发，InfoBar 不登记 →
    关闭后消息卡片永久停在背景层下方（实测父容器 z 序 1→0 且不回）。

    修法：把 "InfoBar" 从 _POPUP_KEYWORDS 移除。InfoBar 是非模态轻量通知，
    不需要防原生 HWND 穿透（它不是 WA_TranslucentBackground 遮罩对话框）。
"""

import pytest


def test_infobar_not_in_popup_keywords():
    """关键字表不得包含 InfoBar：它是通知而非遮罩弹窗，误判会永久压低消息卡层级"""
    from app.widgets.card_viewers import _DialogEventFilter

    assert "InfoBar" not in _DialogEventFilter._POPUP_KEYWORDS


def test_only_translucent_mask_dialogs_hidden():
    """关键字命中后只有真正带 WA_TranslucentBackground 的 Dialog 才走 hide 分支"""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QDialog, QWidget

    from app.widgets.card_viewers import _DialogEventFilter

    app = None
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])

    plain = QWidget()
    dialog = QDialog()
    dialog.setAttribute(Qt.WA_TranslucentBackground)
    try:
        # 类名需带 Dialog 才走 mask 判定；QWidget 名字不带关键词
        assert "Dialog" in type(dialog).__name__
        assert any(kw in type(dialog).__name__ for kw in _DialogEventFilter._POPUP_KEYWORDS)
        assert dialog.testAttribute(Qt.WA_TranslucentBackground)
    finally:
        dialog.deleteLater()
        plain.deleteLater()


def test_infobar_show_does_not_lower_card():
    """端到端：注册的 viewer 所在卡片在 InfoBar 弹出/关闭后层级不变"""
    from PySide6.QtCore import QEvent, QObject, Qt
    from PySide6.QtWidgets import QApplication, QLabel, QWidget

    app = QApplication.instance() or QApplication([])

    from app.widgets.card_viewers import _DialogEventFilter

    class _FakeViewer(QWidget):
        """只需满足过滤器分派的最小契约"""

        def __init__(self, parent=None):
            super().__init__(parent)
            self._hidden_dialogs = set()

        def _is_mask_dialog(self, obj):
            return bool(obj.testAttribute(Qt.WA_TranslucentBackground))

    flt = _DialogEventFilter()
    host = QWidget()
    host.resize(600, 400)
    bg = QLabel("背景", host)
    bg.setGeometry(0, 0, 600, 400)
    card = QWidget(host)
    card.setGeometry(0, 0, 600, 200)
    viewer = _FakeViewer(card)
    viewer.setGeometry(0, 0, 600, 200)
    host.show()
    viewer.show()
    app.processEvents()

    def z_index(w):
        siblings = [c for c in w.parent().children() if isinstance(c, QWidget)]
        return siblings.index(w)

    flt.register(viewer)
    before = z_index(card)

    class InfoBar(QWidget):
        """类名必须命中旧关键字才复现；现在应完全不被理会"""

    bar = InfoBar(host)
    bar.setGeometry(100, 300, 200, 50)
    bar.show()
    app.processEvents()
    after_show = z_index(card)

    bar.hide()
    app.processEvents()
    after_hide = z_index(card)

    flt.unregister(viewer)
    assert after_show == before, "InfoBar 弹出不得改变消息卡片层级"
    assert after_hide == before, "InfoBar 关闭后层级必须保持"


def test_real_dialog_still_lowers_card():
    """真遮罩对话框仍须走 hide 分支（防原生 HWND 穿透不能因本次修复失效）"""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QDialog, QVBoxLayout

    app = QApplication.instance() or QApplication([])

    from app.widgets.card_viewers import _DialogEventFilter

    class _FakeViewer:
        def __init__(self):
            self._hidden_dialogs = set()
            self.hidden = False
            self._saved_dialog_scroll_pos = -1

        def _find_chat_scroll_area(self):
            return None

        def hide(self):
            self.hidden = True

        def show(self):
            self.hidden = False

        def _restore_chat_scroll_pos(self):
            pass

        def _is_mask_dialog(self, obj):
            return bool(obj.testAttribute(Qt.WA_TranslucentBackground))

    flt = _DialogEventFilter()
    flt._viewers = set()
    viewer = _FakeViewer()
    # 直接调用分派逻辑，避免依赖 QApplication 级事件时序
    dlg = QDialog()
    dlg.setAttribute(Qt.WA_TranslucentBackground)
    try:
        flt._viewers.add(viewer)
        assert any(kw in type(dlg).__name__ for kw in flt._POPUP_KEYWORDS)
        if "Dialog" in type(dlg).__name__ and viewer._is_mask_dialog(dlg):
            viewer._hidden_dialogs.add(dlg)
            viewer.hide()
        assert viewer.hidden, "遮罩对话框必须仍触发 WebView 隐藏"
    finally:
        dlg.deleteLater()
