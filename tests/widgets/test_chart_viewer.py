# -*- coding: utf-8 -*-
"""图表查看器测试：HTML 模板、b64 往返、payload 上限、弹窗回退、白名单注册
运行: python -m pytest tests/widgets/test_chart_viewer.py -v

注意：与 tests 既有 stub 风格一致——不初始化真实 QWebEngineProfile/WebEngine
（offscreen + pytest 下 profile 创建会卡死），信号链/compose 均用骨架 + stub 验证
Python 侧解析与像素合成逻辑，WebEngine 运行时行为需人工/集成验证。
"""

import base64
import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from plugins.qt_frontend.widgets.cards.settings.chart_viewer_card import (
    _MAX_PAYLOAD_B64,
    build_chart_viewer_html,
    decode_chart_payload,
)


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


class TestDecodePayload:
    def test_utf8_roundtrip(self):
        """b64 → UTF-8 中文往返无损"""
        src = '{"title": {"text": "脱硝效率 DAG 图"}}'
        assert decode_chart_payload(_b64(src)) == src

    def test_invalid_b64_returns_empty(self):
        """非法 b64 → 空串（不抛异常，调用方安全降级）"""
        assert decode_chart_payload("!!!not-b64!!!") == ""


class TestBuildHtml:
    def test_echarts_mode(self):
        """echarts 模式：含 vendor script、payload、导出入口、dark 主题、dataZoom 缩放"""
        html = build_chart_viewer_html("echarts", _b64('{"series": []}'))
        assert "echarts.min.js" in html
        assert "echarts.init" in html
        assert "'dark'" in html
        assert "window._exportChartPng" in html
        assert "dataZoom" in html  # 滚轮缩放 + 底部滑条（局部放大）
        assert _b64('{"series": []}') in html  # payload 原样嵌入

    def test_mermaid_mode(self):
        """mermaid 模式：不引 echarts，SVG 注入 + 自适应 CSS + canvas 导出 + 容器级平移缩放"""
        svg = '<svg width="800" height="600">'
        html = build_chart_viewer_html("mermaid", _b64(svg))
        assert "echarts.min.js" not in html
        assert "serializeToString(exportSvg)" in html  # SVG 由原生宿主导出 PNG
        assert "max-width: 100%" in html
        assert "_enablePanZoom(wrap" in html  # mermaid 用容器级平移缩放（dataZoom 不适用）
        assert "chart.setOption({ dataZoom:" not in html  # 不注入 echarts dataZoom

    def test_payload_too_large_rejected(self):
        """payload 超 8MB 上限 → ValueError（防御，JS 侧也有同限拦截）"""
        big = "A" * (_MAX_PAYLOAD_B64 + 1)
        with pytest.raises(ValueError):
            build_chart_viewer_html("echarts", big)

    def test_svg_mode_injects_theme_css_vars(self):
        """内联 SVG 依赖聊天骨架 :root 变量（var(--text)/var(--accent-soft) 等），
        预览页必须注入同名变量块：缺变量时 fill 解析无效回退 SVG 默认黑 → 整块黑
        （回归：曾导致 svg 全屏预览黑块 + 文字隐形）"""
        svg = '<svg width="10" height="10"><rect fill="var(--accent-soft)"/></svg>'
        for ctype in ("svg", "mermaid", "html"):
            html = build_chart_viewer_html(ctype, _b64(svg))
            assert ":root {" in html, f"{ctype} 缺 :root 变量块"
            for var in (
                "--text",
                "--text-secondary",
                "--text-muted",
                "--accent",
                "--accent-soft",
                "--accent-soft-strong",
                "--accent-text",
                "--accent-border-weak",
                "--panel",
                "--border",
                "--r-md",
            ):
                assert var + ":" in html, f"{ctype} 缺变量 {var}"

    def test_svg_mode_vars_survive_bg_formatting(self):
        """变量块拼在 %(bg)s 格式化之后：模板替换不得被变量值中的裸 % 破坏
        （% 格式化遇裸 % 会抛 ValueError/输出错乱），背景字面值必须原样落盘"""
        html = build_chart_viewer_html("svg", _b64("<svg/>"), is_dark=False)
        assert "background: #FFFFFF" in html
        html_dark = build_chart_viewer_html("svg", _b64("<svg/>"), is_dark=True)
        assert "background: #1B1E24" in html_dark

    def test_svg_mode_injects_viewbox_size_fallback(self):
        """按 viewBox 或显式尺寸等比缩放，同时约束预览区域的宽高。"""
        svg = '<svg viewBox="0 0 680 280" xmlns="http://www.w3.org/2000/svg"></svg>'
        for ctype in ("svg", "mermaid"):
            html = build_chart_viewer_html(ctype, _b64(svg))
            assert "svg.getAttribute('viewBox')" in html
            assert "_fitChartSvg(wrap, svg)" in html
            assert "window.addEventListener('resize', fit)" in html


class TestSavePngFromB64:
    def test_user_cancel_returns_none(self, qapp, monkeypatch):
        """用户取消保存 → None"""
        from PyQt5.QtWidgets import QFileDialog

        from plugins.qt_frontend.widgets.ui_helpers import save_png_from_b64

        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            staticmethod(lambda *a, **k: ("", "")),
        )
        assert save_png_from_b64(None, _b64("x"), "n") is None

    def test_saves_and_appends_ext(self, qapp, monkeypatch, tmp_path):
        """正常保存 + 自动补 .png 后缀"""
        from PyQt5.QtWidgets import QFileDialog

        from plugins.qt_frontend.widgets.ui_helpers import save_png_from_b64

        target = tmp_path / "out"
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            staticmethod(lambda *a, **k: (str(target), "PNG 图片 (*.png)")),
        )
        import base64 as b64mod

        raw = b"\x89PNG fake"
        path = save_png_from_b64(None, base64.b64encode(raw).decode("ascii"), "n")
        assert path is not None
        assert path == str(tmp_path / "out.png")
        assert Path(path).read_bytes() == raw
        assert b64mod.b64encode(Path(path).read_bytes()).decode("ascii")


class TestRegistry:
    def test_replace_tab_bar_whitelist(self):
        """chart_viewer 进白名单 + 中文标题（标题栏出现可关闭「图表查看」tab）"""
        from plugins.qt_frontend.widgets.tab_manager_window import GLOBAL_REPLACE_TITLES, KNOWN_GLOBAL_REPLACE_CARDS

        assert "chart_viewer" in KNOWN_GLOBAL_REPLACE_CARDS
        assert GLOBAL_REPLACE_TITLES.get("chart_viewer") == "图表查看"

    def test_ui_helpers_exports(self):
        """ui_helpers 导出新顶层函数"""
        from plugins.qt_frontend.widgets import ui_helpers

        assert callable(ui_helpers.show_chart_viewer)
        assert callable(ui_helpers.save_png_from_b64)


class TestCardSkeletonHooks:
    def test_skeleton_contains_toolbar_js(self):
        """消息卡源码包含图表工具栏 JS 与导出/放大通道"""
        import inspect

        from plugins.qt_frontend.widgets import card_viewers

        src = inspect.getsource(card_viewers)
        assert "_attachChartToolbar" in src
        assert "pywebview_action:chart_expand:" in src
        assert "pywebview_action:save_chart_png:" in src
        assert "_chartInstance" in src

    def test_capture_has_fallback_chain(self):
        """整卡导出含稳健回退链：3x 健康检查 → 1x 完整路径 → 裸 grab"""
        import inspect

        from plugins.qt_frontend.widgets import card_viewers

        src = inspect.getsource(card_viewers)
        assert "_capture_looks_healthy" in src
        assert "_wait_render_stable" in src
        assert "_capture_full_content_1x" in src

    def test_skeleton_css_position_relative(self):
        """容器 CSS 含 position: relative（工具栏绝对定位前提）"""
        import inspect

        from plugins.qt_frontend.widgets import card_viewers

        src = inspect.getsource(card_viewers)
        assert ".chart-toolbar" in src
        assert "position: relative" in src


class TestSignalChain:
    """console 消息解析 → 信号发射（stub 信号收集，不初始化真实 WebEngine）"""

    @staticmethod
    def _make_page_with_stub_signals():
        from plugins.qt_frontend.widgets.card_viewers import ConsoleMonitorPage

        from PyQt5.QtCore import QObject, pyqtSignal

        class Page(QObject):
            chartExpandRequested = pyqtSignal(str, str)
            saveChartPngRequested = pyqtSignal(str, str)
            javaScriptConsoleMessage = ConsoleMonitorPage.javaScriptConsoleMessage

        page = Page()
        expand_events = []
        png_events = []
        page.chartExpandRequested.connect(lambda kind, data: expand_events.append((kind, data)))
        page.saveChartPngRequested.connect(lambda name, data: png_events.append((name, data)))
        return page, expand_events, png_events

    def test_console_message_emits_chart_expand(self, qapp):
        """console 消息 chart_expand → ConsoleMonitorPage 信号 (type, payload)"""
        page, expand_events, _ = self._make_page_with_stub_signals()
        page.javaScriptConsoleMessage(0, "pywebview_action:chart_expand:echarts:eyJhIjoxfQ==", 0, "")  # type: ignore[arg-type]
        qapp.processEvents()
        assert expand_events == [("echarts", "eyJhIjoxfQ==")]

    def test_console_message_emits_chart_expand_mermaid(self, qapp):
        """mermaid 类型同样放行"""
        page, expand_events, _ = self._make_page_with_stub_signals()
        page.javaScriptConsoleMessage(0, "pywebview_action:chart_expand:mermaid:PHN2Zz48L3N2Zz4=", 0, "")  # type: ignore[arg-type]
        qapp.processEvents()
        assert expand_events == [("mermaid", "PHN2Zz48L3N2Zz4=")]

    def test_console_message_emits_save_png(self, qapp):
        """console 消息 save_chart_png → (name, png_b64) 信号"""
        page, _, png_events = self._make_page_with_stub_signals()
        page.javaScriptConsoleMessage(0, "pywebview_action:save_chart_png:aGVsbG8=:UENHXg==", 0, "")  # type: ignore[arg-type]
        qapp.processEvents()
        assert png_events == [("aGVsbG8=", "UENHXg==")]  # page 层透传原始 b64，name 解码在 MessageCard 槽

    def test_oversize_payload_rejected(self, qapp):
        """超 8MB payload 拒绝发射"""
        from plugins.qt_frontend.widgets.message_card import _MAX_CHART_PAYLOAD_B64

        page, expand_events, _ = self._make_page_with_stub_signals()
        payload = "pywebview_action:chart_expand:echarts:" + "A" * (_MAX_CHART_PAYLOAD_B64 + 1)
        page.javaScriptConsoleMessage(
            0,  # type: ignore[arg-type]
            payload,
            0,
            "",
        )
        qapp.processEvents()
        assert expand_events == []

    def test_unknown_chart_type_rejected(self, qapp):
        """非 echarts/mermaid 类型拒绝发射"""
        page, expand_events, _ = self._make_page_with_stub_signals()
        page.javaScriptConsoleMessage(0, "pywebview_action:chart_expand:evil:AAAA", 0, "")  # type: ignore[arg-type]
        qapp.processEvents()
        assert expand_events == []


class TestComposeWithDpr:
    """_compose_with_solid_bg 的 dpr 物理像素行为（__new__ 骨架 + stub 背景色，不初始化真实 WebEngine）"""

    @staticmethod
    def _make_viewer_with_stub_bg():
        from plugins.qt_frontend.widgets.message_card import CodeWebViewer

        viewer = CodeWebViewer.__new__(CodeWebViewer)
        from PyQt5.QtGui import QColor

        viewer._get_card_bg_color = lambda: QColor("#2B2B2B")  # stub：沿父链找卡色需完整控件树
        return viewer

    def test_compose_scales_physical_pixels(self, qapp):
        """compose 带 dpr=3 → 输出物理像素 3x、逻辑尺寸还原"""
        from PyQt5.QtGui import QPixmap

        viewer = self._make_viewer_with_stub_bg()
        src = QPixmap(30, 20)
        out = viewer._compose_with_solid_bg(src, 100, 50, dpr=3.0)
        assert out.width() == 300 and out.height() == 150
        assert abs(out.devicePixelRatio() - 3.0) < 1e-6
        assert out.width() / out.devicePixelRatio() == 100  # 逻辑宽还原

    def test_compose_default_dpr_unchanged(self, qapp):
        """dpr 缺省 1.0 行为与旧版一致"""
        from PyQt5.QtGui import QPixmap

        viewer = self._make_viewer_with_stub_bg()
        out = viewer._compose_with_solid_bg(QPixmap(), 80, 40)
        assert out.width() == 80 and out.height() == 40

    def test_compose_dpr_below_one_clamped(self, qapp):
        """dpr<1 被钳制为 1.0（防止导出反而降采样）"""
        from PyQt5.QtGui import QPixmap

        viewer = self._make_viewer_with_stub_bg()
        out = viewer._compose_with_solid_bg(QPixmap(), 60, 30, dpr=0.5)
        assert out.width() == 60 and out.height() == 30
        assert abs(out.devicePixelRatio() - 1.0) < 1e-6


class TestThemeIpcGate:
    """[T24] refresh_theme 图表 IPC 门控：无图卡零图表 IPC，有图卡两段合并一次"""

    @staticmethod
    def _make_viewer_stub(has_charts: bool, visible: bool):
        from types import MethodType

        from plugins.qt_frontend.widgets.message_card import CodeWebViewer

        class _StubPage:
            def __init__(self):
                self.js_calls = []

            def runJavaScript(self, js_code, callback=None):
                self.js_calls.append(js_code)

        v = CodeWebViewer.__new__(CodeWebViewer)
        v._last_theme_version = -1
        v._render_seq = 0
        # 图表卡重渲分支会读改写这两个序号，桩必须预置：
        # PyQt5 wrapper 未跑 __init__ 时读缺失属性抛 RuntimeError 而非 AttributeError
        v._final_render_seq = 0
        v._final_render_inflight = False
        v._stub_page = _StubPage()
        v.page = MethodType(lambda self: self._stub_page, v)
        v.isVisible = MethodType(lambda self: visible, v)
        v._has_charts = has_charts
        return v

    @staticmethod
    def _bump_version(monkeypatch, value=7):
        from plugins.qt_frontend.utils.theme_refresh import ThemeRefreshCoordinator

        monkeypatch.setattr(ThemeRefreshCoordinator, "get_version", classmethod(lambda cls: value))

    def test_no_chart_card_skips_chart_ipc(self, qapp, monkeypatch):
        """无图可见卡：仅发一次 IPC（常量串 + CSS 变量），无 vault/echarts 重置段

        [T28] 常量与重活解耦：无图卡也要收 echarts init 主题常量（流式新增
        图表用新主题 init），但跳过 vault dispose 重活。
        """
        self._bump_version(monkeypatch)
        from plugins.qt_frontend.utils.theme_refresh import ThemeRefreshCoordinator

        ThemeRefreshCoordinator._current_theme_id = None  # 强制版本推进
        v = self._make_viewer_stub(has_charts=False, visible=True)
        v.refresh_theme()
        assert v._stub_page.js_calls, "常量串 + CSS 变量注入仍应发出"
        assert len(v._stub_page.js_calls) == 1, "常量应并入 CSS 段，仍一次 IPC"
        js = v._stub_page.js_calls[0]
        assert "_applyChartTheme" in js, "常量串（echarts init 主题）必须发"
        assert "--panel" in js, "CSS 变量段应保留"
        assert "__chartVault" not in js, "无图卡不应发 vault/echarts 释放重活"

    def test_no_chart_hidden_card_sends_const_only(self, qapp, monkeypatch):
        """[T28] 无图隐藏卡：仅发轻量常量串（语义变化：T24 的零 IPC → 常量串）"""
        self._bump_version(monkeypatch)
        from plugins.qt_frontend.utils.theme_refresh import ThemeRefreshCoordinator

        ThemeRefreshCoordinator._current_theme_id = None
        v = self._make_viewer_stub(has_charts=False, visible=False)
        v.refresh_theme()
        assert len(v._stub_page.js_calls) == 1, "仅发一次常量串"
        js = v._stub_page.js_calls[0]
        assert "_applyChartTheme" in js and "_MMD_THEME_VARS" in js
        assert "__chartVault" not in js and "--panel" not in js, "无重置段、无 CSS 段"
        assert v._theme_css_pending is True

    def test_chart_card_merges_both_segments_in_one_ipc(self, qapp, monkeypatch):
        """有图卡（可见）：常量+重置+CSS 三段合并为一次 runJavaScript"""
        self._bump_version(monkeypatch)
        from plugins.qt_frontend.utils.theme_refresh import ThemeRefreshCoordinator

        ThemeRefreshCoordinator._current_theme_id = None
        v = self._make_viewer_stub(has_charts=True, visible=True)
        v.refresh_theme()
        assert len(v._stub_page.js_calls) == 1, f"三段应合并为一次 IPC，实际 {len(v._stub_page.js_calls)} 次"
        merged = v._stub_page.js_calls[0]
        assert "_applyChartTheme" in merged and "__chartVault" in merged, "常量+重置段应保留"
        assert "--panel" in merged, "CSS 变量段应保留"
        assert merged.count("try{") == 3, "三段应各自 try/catch 包裹（异常域隔离）"

    def test_hidden_chart_card_sends_reset_only(self, qapp, monkeypatch):
        """有图卡（隐藏）：常量+重置合并一次（vault 必须释放），CSS 走 pending 补注入"""
        self._bump_version(monkeypatch)
        from plugins.qt_frontend.utils.theme_refresh import ThemeRefreshCoordinator

        ThemeRefreshCoordinator._current_theme_id = None
        v = self._make_viewer_stub(has_charts=True, visible=False)
        v.refresh_theme()
        assert len(v._stub_page.js_calls) == 1, "隐藏有图卡只发一次（常量+重置）"
        js = v._stub_page.js_calls[0]
        assert "_applyChartTheme" in js and "__chartVault" in js
        assert "--panel" not in js, "CSS 不应出现（走 pending 补注入）"
        assert v._theme_css_pending is True

    def test_no_chart_card_theme_const_covers_late_charts(self, qapp, monkeypatch):
        """[T28 B1 场景] 无图卡切主题收常量串 → 流式新增图表 → 用新主题常量 init

        明暗错配回归：无图卡切浅色（is_dark=False），常量串必须携带
        _applyChartTheme(false)；随后流式新增图表块置位 _has_charts，
        其后 echarts init 读到的运行时常量已是新主题。
        """
        from plugins.qt_frontend.utils.theme_manager import theme_manager as tm_mod

        monkeypatch.setattr(tm_mod, "is_light_theme", lambda theme_id=None: True)  # 浅色
        self._bump_version(monkeypatch)
        from plugins.qt_frontend.utils.theme_refresh import ThemeRefreshCoordinator

        ThemeRefreshCoordinator._current_theme_id = None
        v = self._make_viewer_stub(has_charts=False, visible=False)  # 隐藏无图卡
        v.refresh_theme()
        const_js = v._stub_page.js_calls[0]
        assert "window._applyChartTheme(false);" in const_js, "浅色主题常量应为 is_dark=false"

        # 模拟流式新增图表块（差量置位路径）：标记置位后，后续 init 用新常量
        assert v._has_charts is False
        v._mark_has_charts('<div class="echarts-container"></div>')
        assert v._has_charts is True
        # 常量串已先于图表落地送达 renderer（_stub_page.js_calls 顺序即投递序）
        assert const_js in v._stub_page.js_calls

    def test_mark_has_charts_latches(self, qapp):
        """_mark_has_charts 只置不清：命中任一图表标记置位，普通 HTML 不置位"""
        from plugins.qt_frontend.widgets.message_card import CodeWebViewer

        v = CodeWebViewer.__new__(CodeWebViewer)
        v._has_charts = False
        v._mark_has_charts("<p>plain text</p>")
        assert v._has_charts is False
        v._mark_has_charts('<div class="echarts-container"></div>')
        assert v._has_charts is True
        v._has_charts = False
        v._mark_has_charts('<div class="mermaid-block"></div>')
        assert v._has_charts is True
        v._has_charts = False
        v._mark_has_charts('<div class="chart-streaming"></div>')
        assert v._has_charts is True

    def test_mark_has_charts_split_equals_join(self, qapp):
        """[项3] 拆分调用等价：两段分别调用与拼接后单次调用置位结果一致。

        只置不清语义下 (A+B) 含标记 ⟺ A 或 B 含标记，逐块调用与
        拼接单次调用对 _has_charts 的效果完全相同（差量路径去拼接的依据）。
        """
        from plugins.qt_frontend.widgets.message_card import CodeWebViewer

        segs = [
            "<p>plain</p>",
            '<div class="echarts-container"></div>',
            '<div class="mermaid-block"></div>',
            '<div class="chart-streaming"></div>',
        ]
        for a in segs:
            for b in segs:
                v_join = CodeWebViewer.__new__(CodeWebViewer)
                v_join._has_charts = False
                v_join._mark_has_charts(a + b)
                v_split = CodeWebViewer.__new__(CodeWebViewer)
                v_split._has_charts = False
                v_split._mark_has_charts(a)
                v_split._mark_has_charts(b)
                assert v_join._has_charts == v_split._has_charts, f"拆分与拼接不等价: {a!r} + {b!r}"
