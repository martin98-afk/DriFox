# -*- coding: utf-8 -*-
"""[T37] 内容哨兵回归测试：pywebview_height 第 5 字段解析 + 白屏自愈触发逻辑。

背景：真机长会话（多工具 + 长回复）出现「viewer 全白、高度只剩骨架默认值」，
复现探针（tests/debug/stream_blank_collapse_probe.py）证实内容停在 Python→JS
链路的某一层后再无任何恢复路径。哨兵借 reportHeight 高频回传被动巡检：
markdown 积压 >800 字符、cp 可见文本 <200、think 未闭合排除 → 强制全量补渲，
3s 冷却防风暴。覆盖一切"内容丢失"型白屏（无论根因在哪一层）。

这些测试不加载页面（不触发 Chromium 导航），可在无 GPU CI 上运行。
"""

from unittest.mock import MagicMock

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication

QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)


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


@pytest.fixture()
def page(qapp):
    from plugins.qt_frontend.widgets.card_viewers import ConsoleMonitorPage

    p = ConsoleMonitorPage()
    yield p
    p.deleteLater()


class TestHeightPayloadParsing:
    """pywebview_height 载荷解析（纯函数）"""

    def test_full_five_fields(self):
        from plugins.qt_frontend.widgets.card_viewers import _parse_height_payload

        assert _parse_height_payload("1200|0|800|0|4567") == (1200, 0, 800, False, 4567, None)

    def test_four_fields(self):
        from plugins.qt_frontend.widgets.card_viewers import _parse_height_payload

        assert _parse_height_payload("1200|0|800|1") == (1200, 0, 800, True, None, None)

    def test_trailing_viewport_width_keeps_legacy_fields(self):
        from plugins.qt_frontend.widgets.card_viewers import _parse_height_payload

        assert _parse_height_payload("1200|0|800|1|4567|1|900") == (1200, 0, 800, True, 4567, True)

    def test_legacy_height_only(self):
        from plugins.qt_frontend.widgets.card_viewers import _parse_height_payload

        assert _parse_height_payload("1200") == (1200, 0, 0, None, None, None)

    def test_invalid(self):
        from plugins.qt_frontend.widgets.card_viewers import _parse_height_payload

        assert _parse_height_payload("abc") is None
        assert _parse_height_payload("") is None


class TestBridgeDispatch:
    """console 桥分发：第 5 字段入库 + 旧格式兼容"""

    def test_five_fields_stored(self, page):
        page.heightReported = MagicMock()
        page.bodyGeometryReported = MagicMock()
        page.javaScriptConsoleMessage(0, "pywebview_height:1200|0|800|0|4567", 0, "")
        assert page._dom_text_len == 4567
        assert page.heightReported.emit.call_args[0][0] == 1200
        assert page.bodyGeometryReported.emit.call_args[0] == (1200, 0, 800)

    def test_pending_text_flag_is_scoped_to_one_report(self, page):
        page.javaScriptConsoleMessage(0, "pywebview_height:1200|0|800|0|84|0|680|2|1", 0, "")
        assert page._revealing_text and page._dom_text_len == 84
        page.javaScriptConsoleMessage(0, "pywebview_height:1200|0|800|0|96|0|680|2", 0, "")
        assert not page._revealing_text and page._dom_text_len == 96

    def test_reading_flag_not_corrupted_by_5th_field(self, page):
        # ⚠️ 解析 maxsplit 必须是 4：3 会把第 5 字段并进 parts[3] 破坏阅读标志
        page.heightReported = MagicMock()
        page.bodyGeometryReported = MagicMock()
        page.cardReadingChanged = MagicMock()
        page._last_card_reading = False
        page.javaScriptConsoleMessage(0, "pywebview_height:1200|0|800|1|4567", 0, "")
        assert page._last_card_reading is True

    def test_legacy_four_fields_dom_unknown(self, page):
        page.heightReported = MagicMock()
        page.bodyGeometryReported = MagicMock()
        page._dom_text_len = 99
        page.javaScriptConsoleMessage(0, "pywebview_height:900|0|600|0", 0, "")
        assert page._dom_text_len == -1  # 未知：哨兵不动作

    def test_height_only_no_geometry_signal(self, page):
        page.heightReported = MagicMock()
        page.bodyGeometryReported = MagicMock()
        n = page.bodyGeometryReported.emit.call_count
        page.javaScriptConsoleMessage(0, "pywebview_height:900", 0, "")
        assert page.bodyGeometryReported.emit.call_count == n

    def test_geometry_and_inner_scrollable_emitted_together(self, page):
        """回归：bodyGeometryReported 不得被第 6 字段挤掉。

        2026-10-14 新增第 6 字段时把 bodyGeometryReported.emit 替换成了
        bodyInnerScrollableChanged.emit → _body_geom_valid 恒 False →
        _inner_wheel_state 恒 unknown、_wheel_belongs_to_outer 恒 False →
        武装态卡片内滚到边界后内外双死锁（外层不接管）。
        两者必须同时发：几何是滚轮判据的总开关，内层可滚只是补充判据。
        """
        page.heightReported = MagicMock()
        page.bodyGeometryReported = MagicMock()
        page.bodyInnerScrollableChanged = MagicMock()
        page.javaScriptConsoleMessage(0, "pywebview_height:1200|0|800|0|4567|1", 0, "")
        assert page.bodyGeometryReported.emit.call_args[0] == (1200, 0, 800)
        assert page.bodyInnerScrollableChanged.emit.call_args[0] == (True,)

    def test_geometry_emitted_when_inner_field_absent(self, page):
        """五字段（无第 6 字段）载荷：几何信号照发，内层信号不发。"""
        page.heightReported = MagicMock()
        page.bodyGeometryReported = MagicMock()
        page.bodyInnerScrollableChanged = MagicMock()
        page.javaScriptConsoleMessage(0, "pywebview_height:1200|0|800|0|4567", 0, "")
        assert page.bodyGeometryReported.emit.call_args[0] == (1200, 0, 800)
        page.bodyInnerScrollableChanged.emit.assert_not_called()

    def test_viewer_geometry_cache_populated_from_console(self, viewer):
        """端到端守卫：console 载荷 → 信号 → viewer 几何缓存必须真的生效。

        单独测 page 的 emit 不够：上一道回归就是 emit 没了而 page 级单测
        （手动调 _on_body_geometry_reported）全绿。这里把 viewer.page() 当真实
        链路入口，验证 _body_geom_valid / _inner_scroll_range 端到端可用 ——
        这两个值是 _inner_wheel_state 与 _wheel_belongs_to_outer 的输入，
        一旦恒为初值，卡内滚到边界后外层永不接管。
        """
        page = viewer.page()
        assert page is not None
        viewer._body_geom_valid = False
        page.javaScriptConsoleMessage(0, "pywebview_height:1200|300|400|1|4567|1", 0, "")
        assert viewer._body_geom_valid is True
        assert viewer._inner_scroll_range() == (300, 800)
        assert viewer._inner_scrollable is True
        # body 自己还能往下滚 → 卡内的事（激活态放行给 Chromium）
        assert viewer._inner_wheel_state(-120) == "scroll"
        # 滚到底后继续下滚 → boundary，由 _route_wheel_armed 交外层（链式接管）
        page.javaScriptConsoleMessage(0, "pywebview_height:1200|800|400|1|4567|0", 0, "")
        assert viewer._inner_scroll_range() == (800, 800)
        assert viewer._inner_scrollable is False
        assert viewer._inner_wheel_state(-120) == "boundary"
        # _wheel_belongs_to_outer 只覆盖"body 完全不溢出"场景（max_scroll=0）：
        # 溢出态的边界接管由 _inner_wheel_state 的 boundary 分支负责，两者不重叠。
        page.javaScriptConsoleMessage(0, "pywebview_height:400|0|400|1|4567|0", 0, "")
        assert viewer._inner_scroll_range() == (0, 0)
        assert viewer._inner_wheel_state(-120) == "unknown"
        assert viewer._wheel_belongs_to_outer(-120) is True


class TestContentSentinel:
    """白屏自愈触发逻辑（读 page 的 _dom_text_len）"""

    def _arm(self, viewer):
        viewer.isVisible = MagicMock(return_value=True)
        viewer._streaming = True
        viewer._is_js_ready = True
        viewer._markdown_text = "x" * 5000
        viewer._sentinel_last_ts = 0.0
        viewer._render_deferred = False
        viewer._schedule_render = MagicMock()
        viewer.page()._dom_text_len = 10

    def test_blank_content_triggers_full_render(self, viewer):
        self._arm(viewer)
        viewer._content_sentinel_check()
        assert viewer._schedule_render.called
        kwargs = viewer._schedule_render.call_args.kwargs or viewer._schedule_render.call_args[1]
        assert kwargs.get("immediate") is True

    @pytest.mark.parametrize("stop", ["stalled", "drained", "blank"])
    def test_active_reveal_preserves_progress_but_does_not_mask_blank(self, viewer, stop):
        self._arm(viewer)
        page = viewer.page()
        page._revealing_text = True
        viewer._v2_first_reveal_until = 0.0  # 首包之后已过 600 ms，页面仍在逐帧追加
        for size in (8, 84, 121):
            page._dom_text_len = size
            viewer._content_sentinel_check()
            viewer._schedule_render.assert_not_called()
        if stop == "stalled":
            viewer._sentinel_stall_ts -= 4.1
        elif stop == "drained":
            page._revealing_text = False
        else:
            page._dom_text_len = 0
        viewer._content_sentinel_check()
        viewer._schedule_render.assert_called_once_with(immediate=True)

    def test_hidden_blank_content_defers_full_render(self, viewer):
        self._arm(viewer)
        viewer.isVisible.return_value = False
        viewer._content_sentinel_check()
        assert viewer._render_deferred
        viewer._schedule_render.assert_not_called()

    def test_cooldown_suppresses_repeat(self, viewer):
        self._arm(viewer)
        viewer._content_sentinel_check()
        viewer._schedule_render.reset_mock()
        viewer._content_sentinel_check()
        assert not viewer._schedule_render.called  # 3s 冷却内

    def test_healthy_content_no_trigger(self, viewer):
        self._arm(viewer)
        viewer.page()._dom_text_len = 3000
        viewer._content_sentinel_check()
        assert not viewer._schedule_render.called

    def test_unclosed_think_silence_is_by_design(self, viewer):
        # think 未闭合期间正文静默累积是设计行为（防 spinner 闪烁），不得触发
        self._arm(viewer)
        viewer._markdown_text = "x" * 5000 + "<think>未闭合"
        viewer._content_sentinel_check()
        assert not viewer._schedule_render.called

    def test_unknown_dom_len_no_trigger(self, viewer):
        # 旧骨架（无第 5 字段 → -1）：哨兵失效但不误触发
        self._arm(viewer)
        viewer.page()._dom_text_len = -1
        viewer._content_sentinel_check()
        assert not viewer._schedule_render.called

    def test_not_streaming_no_trigger(self, viewer):
        self._arm(viewer)
        viewer._streaming = False
        viewer._content_sentinel_check()
        assert not viewer._schedule_render.called


class TestBlankContentCollapse:
    """[T38] 空正文折叠：长工具循环期间正文无内容时不得留一块"假白屏"空白"""

    def _core_text(self):
        from pathlib import Path

        return (
            Path(__file__).resolve().parents[2] / "plugins" / "qt_frontend" / "widgets" / "card_render_core.py"
        ).read_text(encoding="utf-8")

    def test_css_collapses_blank_content_in_dock(self):
        t = self._core_text()
        selector = 'body.streaming-dock.cp-blank:not(.dfx-grouped) #content-placeholder'
        assert selector in t, '只有工具独立显示时才能隐藏空正文'
        assert 'display: none' in t.split(selector)[1][:200]

    def test_report_height_maintains_blank_flag(self):
        from pathlib import Path

        t = (
            Path(__file__).resolve().parents[2] / "plugins" / "qt_frontend" / "widgets" / "card_viewers.py"
        ).read_text(encoding="utf-8")
        assert "cp-blank" in t, "reportHeight 未维护 cp-blank"
        # 必须有实体内容白名单（图片/公式/表格/图表/代码块），否则只有图片的正文会被误折叠
        assert "img,video,canvas,table,pre,svg" in t

    def test_reuse_reset_clears_blank_flag(self):
        # 池化复用必须复位 cp-blank，否则新卡片一开始就隐藏正文区
        t = self._core_text()
        reset = t.split("_RESET_CONTENT_FOR_REUSE_JS")[1][:2500]
        assert "cp-blank" in reset
