"""把助手卡片的渲染节拍投递给插件提供的原生正文控件。"""
from weakref import ref

from loguru import logger
from PySide6.QtWidgets import QWidget

from app.plugins.contracts.message_layout import message_view_snapshot
from app.widgets.markdown_block_viewer import MarkdownBlockViewer


class PluginMessageViewer(MarkdownBlockViewer):
    def __init__(self, card, factory):
        super().__init__(card)
        self._card = ref(card)
        self._plugin_widget = None
        widget = None
        try:
            widget = factory(self._body_box)
            if not isinstance(widget, QWidget) or not callable(getattr(widget, "render_message", None)):
                raise TypeError("view_factory 必须返回实现 render_message(snapshot) 的 QWidget")
            self._body_lay.insertWidget(0, widget)
            self._plugin_widget = widget
        except Exception:
            logger.exception("消息视图 {} 创建失败，回退原生正文", self._output_mode.id)
            if isinstance(widget, QWidget) and widget.parent() is self._body_box:
                widget.hide()
                widget.deleteLater()

    def cleanup(self):
        self._render_timer.stop()
        if hasattr(self, "_incr_timer"):
            self._incr_timer.stop()
        self._lazy_markdown_cb = None
        super().cleanup()

    def _sync_streaming_dock(self, active, collapse_after=False):
        if self._plugin_widget is None:
            super()._sync_streaming_dock(active)

    def _reconcile(self, force=False):
        widget = self._plugin_widget
        if widget is not None:
            card = self._card()
            if card is None:
                return
            card._solidify_text_blocks()
            try:
                widget.render_message(message_view_snapshot(
                    card._content_data or [], streaming=self._streaming, history=getattr(self, "_is_history", False)
                ))
                return
            except Exception:
                logger.exception("消息视图 {} 渲染失败，回退原生正文", self._output_mode.id)
                self._plugin_widget = None
                self._body_lay.removeWidget(widget)
                widget.hide()
                widget.deleteLater()
        super()._reconcile(force)
