# -*- coding: utf-8 -*-
"""页面批注（Codex 风格）：页面内 DOM 浮层 + 编号标注 + 底部工具条 + 备注编辑。

交互全部在页面里完成（annot.js）：点击元素或位置留下编号标注，底部出现
「正在批注 · N / 隐藏 / 清空 / 发送 / 关闭」工具条；点标注编号可编辑备注。
控制器只负责注入脚本、轮询事件队列、把批注整理成对话引用。
"""
from PyQt5 import sip
from PyQt5.QtCore import QObject, QTimer
from loguru import logger

from .design_mode_core import (
    build_annotations_prompt,
    js_annotation_install,
    js_annotation_poll,
    js_annotation_stop,
)


class DesignMode(QObject):
    """页面批注模式控制器（对外保持旧 DesignMode 接口）。"""

    POLL_MS = 120

    def __init__(self, card):
        super().__init__(card)
        self._card = card
        self._view = None
        self._active = False
        self._note = ""
        self._polling = False
        self._timer = QTimer(self)
        self._timer.setInterval(self.POLL_MS)
        self._timer.timeout.connect(self._poll)

    # ── 生命周期 ──

    def is_active(self):
        return self._active

    def toggle(self):
        if self._active:
            self.stop()
        else:
            self.start()

    def start(self, note=""):
        view = self._card._current_view()
        if view is None or sip.isdeleted(view):
            self._card._set_status("当前标签不可用")
            return
        if self._active:
            self._stop_internal()
        self._view = view
        self._active = True
        self._note = note or ""
        self._polling = False
        view.setFocus()
        try:
            view.page().runJavaScript(js_annotation_install())
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[browser] 注入批注脚本失败: {e}")
        self._timer.start()
        self._card._set_status("点击页面元素或位置添加批注（Esc 退出）")
        self._sync_button()

    def stop(self):
        if not self._active:
            return
        self._stop_internal()
        self._card._set_status("已退出批注模式")

    def _stop_internal(self):
        self._active = False
        self._polling = False
        self._timer.stop()
        view = self._view
        self._view = None
        if view is not None and not sip.isdeleted(view):
            try:
                view.page().runJavaScript(js_annotation_stop())
            except Exception:
                pass
        self._sync_button()

    def _sync_button(self):
        self._card._changed()

    # ── 页面事件轮询 ──

    def _poll(self):
        if not self._active or self._polling:
            return
        view = self._view
        if view is None or sip.isdeleted(view):
            self._stop_internal()
            return
        self._polling = True
        try:
            view.page().runJavaScript(
                js_annotation_poll(), lambda result, v=view: self._on_poll_result(v, result)
            )
        except Exception:
            self._polling = False

    def _on_poll_result(self, view, result):
        self._polling = False
        if view is not self._view or not self._active:
            return
        if not isinstance(result, list) or not result:
            return
        for event in result:
            if not self._active:
                break
            self._handle_event(event)

    def _handle_event(self, event):
        if not isinstance(event, dict):
            return
        etype = event.get("type")
        if etype == "send":
            self._handle_send(event)
        elif etype == "close":
            self._stop_internal()
            self._card._set_status("已退出批注模式")

    def _handle_send(self, event):
        items = event.get("items")
        if not isinstance(items, list) or not items:
            self._stop_internal()
            return
        url = str(event.get("url") or self._card.current_url() or "")
        title = str(event.get("title") or "")
        note = self._note
        self._note = ""
        # 先退出批注态：attach_context 以 is_active 决定是否聚焦输入框
        self._stop_internal()
        text = build_annotations_prompt(url=url, title=title, items=items)
        label = f"页面批注 · {len(items)} 处"
        if self._card.attach_context(label, text, note):
            self._card._set_status(f"已将 {len(items)} 处批注发送到输入框")
        else:
            self._card._set_status("批注已整理，但输入框写入失败")
