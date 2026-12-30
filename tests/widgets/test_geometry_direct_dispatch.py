# -*- coding: utf-8 -*-
"""[族⑤-3] 几何/阅读信号直投 viewer 回归。

背景（2026-11-30 00:50:03 打包版，minidump 已确认）：
``card_viewers.py:458 self.heightReported.emit(h)`` 在 Chromium
``javaScriptConsoleMessage`` 回调栈内同步进 Qt 信号链，激活走到 PyQt 槽
代理时读空指针 → ``ACCESS_VIOLATION``（RIP=``QtCore.pyd+0x14C342``，
C 栈 ``QMetaObject::activate → 槽代理 → READ 0x0``）。同栈在 22:47 已复现
过一次。

修复：height/group_height/body_geom/inner_scrollable/card_reading 五个高频
信号不再把 viewer 挂到 page 的 Qt 连接表上，改为「直投 viewer」——
弱引用 + ``sip.isdeleted`` 存活检查的 Python 调用，语义与 DirectConnection
等价、帧时序不变；Qt 信号保留给外部观察者（性能探针/单测）。
"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def viewer(qapp):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    v = CodeWebViewer()
    yield v
    v.deleteLater()


class TestGeometryDirectDispatch:
    def test_geometry_signals_have_no_qt_receiver(self, viewer):
        """生产链路不得在 page 的 Qt 连接表上留 receiver（AV 的唯一来源）。"""
        page = viewer._page
        for sig in (
            page.heightReported,
            page.groupHeightReported,
            page.bodyGeometryReported,
            page.bodyInnerScrollableChanged,
            page.cardReadingChanged,
        ):
            with pytest.raises(TypeError):
                # 无连接时 PyQt5 的 disconnect() 抛 TypeError
                sig.disconnect()

    def test_dispatch_reaches_viewer_without_signal(self, viewer):
        """直投生效：Qt 信号零连接也能把高度送进 viewer。"""
        page = viewer._page
        hits = []
        viewer._on_height_reported = lambda h: hits.append(h)
        page._dispatch_geometry("height", 1234)
        assert hits == [1234]

    def test_restored_document_height_reaches_card_before_resize(self, viewer):
        viewer.setFixedHeight(615)
        reports = []
        viewer.contentHeightChanged.connect(reports.append)
        for h in (613, 6, 613, 613):
            viewer._page.javaScriptConsoleMessage(0, f"pywebview_height:{h}|0|{h}|0|10|0", 0, "")
        assert reports == [615, 8, 615]

    def test_dispatch_survives_missing_target(self, viewer):
        """target 已注销时静默跳过，不得抛（销毁窗口期容忍）。"""
        page = viewer._page
        page.set_geometry_target(None)
        page._dispatch_geometry("height", 10)
        page._dispatch_geometry("body_geom", 10, 0, 5)

    def test_console_path_updates_viewer_geometry(self, viewer):
        """端到端：console 载荷 → 直投 → viewer 文档高度缓存。"""
        page = viewer._page
        page.javaScriptConsoleMessage(0, "pywebview_height:1200|0|800|0|4567|1", 0, "")
        assert viewer._document_height == 1200

    def test_rejects_stale_width_and_previous_card_before_dispatch(self, viewer):
        page = viewer.page()
        width = viewer.width()
        epoch = viewer._geometry_epoch
        reports = []
        viewer.contentHeightChanged.connect(reports.append)
        viewer.groupHeightChanged.connect(reports.append)

        def report(h, w, generation, *, prefix="height"):
            page.javaScriptConsoleMessage(0, f"pywebview_{prefix}:{h}|12|400|1|4567|1|{w}|{generation}", 0, "")

        report(900, width - 40, epoch)
        report(900, 1, epoch, prefix="group_height")
        assert reports == [] and not viewer._body_geom_valid
        report(500, width, epoch)
        assert reports == [502] and viewer._body_geom_valid
        viewer.reset_for_reuse()
        report(700, width, epoch)
        viewer.resume_geometry_after_reuse()
        report(800, width, epoch, prefix="group_height")
        assert reports == [502]
        assert viewer._document_height == 0 and not viewer._body_geom_valid
        assert not viewer._user_reading_inside and viewer._inner_scrollable is None
        assert page._dom_text_len == -1
        report(610, width, viewer._geometry_epoch)
        assert reports == [502, 612] and viewer._inner_scroll_range() == (12, 210)

    def test_width_change_waits_for_current_measurement_even_when_height_matches(self, viewer):
        from plugins.qt_frontend.widgets.message_card import MessageCard

        viewer.set_full_card_height(True)
        viewer.setFixedSize(936, 800)
        card = MessageCard(role="assistant")
        card.viewer = viewer
        card._viewer_async_height = True
        card._last_applied_viewer_height = 800

        def measure(width):
            payload = f"pywebview_height:798|0|800|0|4567|1|{width}|{viewer._geometry_epoch}"
            viewer.page().javaScriptConsoleMessage(0, payload, 0, "")

        try:
            measure(936)
            assert card.is_layout_height_settled()
            viewer.setFixedWidth(512)
            measure(936)
            assert not card.is_layout_height_settled()
            measure(512)
            assert card.is_layout_height_settled()
            viewer.reset_for_reuse()
            assert "_last_reported_width" not in viewer.__dict__
        finally:
            card.viewer = None
            card.deleteLater()

    def test_empty_rebuild_does_not_publish_a_temporary_height(self, viewer):
        viewer._markdown_text = "旧正文" * 120
        reports = []
        viewer.contentHeightChanged.connect(reports.append)
        page = viewer.page()
        page.javaScriptConsoleMessage(0, "pywebview_height:900|0|900|0|360|0", 0, "")
        page.javaScriptConsoleMessage(0, "pywebview_height:11|0|11|0|0|0", 0, "")
        assert reports == [902]
        assert viewer._document_height == 900
        page.javaScriptConsoleMessage(0, "pywebview_height:840|0|840|0|360|0", 0, "")
        assert reports == [902, 842]

    def test_short_history_keeps_placeholder_until_content_arrives(self, viewer):
        from PyQt5.QtWidgets import QWidget

        card = QWidget()
        viewer.setParent(card)
        card.viewer = viewer
        text = "第 6 个回答：\n\n这是一段短回复。"
        card._source_message = {"role": "assistant", "content": text}
        card._content_data = [{"type": "text", "text": text}]
        viewer._is_history = True
        viewer._streaming = False
        viewer._markdown_text = text
        reports = []
        viewer.contentHeightChanged.connect(reports.append)
        page = viewer.page()
        try:
            page.javaScriptConsoleMessage(0, "pywebview_height:11|0|11|0|0|0", 0, "")
            assert not reports and not viewer._body_geom_valid
            # 真实单行文字即便也低于 40px，仍须及时传递给布局。
            page.javaScriptConsoleMessage(0, "pywebview_height:29|0|29|0|15|0", 0, "")
            assert reports == [31] and viewer._body_geom_valid
            page.javaScriptConsoleMessage(0, "pywebview_group_height:11|0|11|0|0|0", 0, "")
            assert viewer._document_height == 11
            viewer._markdown_text = "---"
            page.javaScriptConsoleMessage(0, "pywebview_height:16|0|16|0|0|0", 0, "")
            assert reports[-1] == 18
        finally:
            viewer.setParent(None)
