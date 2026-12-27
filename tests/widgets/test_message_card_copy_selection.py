# -*- coding: utf-8 -*-
"""CodeWebViewer 右键复制选中优先逻辑测试。

修复背景：大模型卡片（CodeWebViewer）右键菜单「复制」
原先直接复制全文，未处理页面选中文本；现应优先复制 DOM 选区，
无选中时降级复制全文（与用户卡片 PlainTextViewer 行为一致）。

仅 mock page() 与 get_plain_text()，在离屏 Qt 剪贴板验证实际写入。
"""

from PyQt5.QtWidgets import QApplication

from plugins.qt_frontend.widgets.message_card import CodeWebViewer


def _make_viewer(selected: str, full_text: str) -> CodeWebViewer:
    """构造绕过 __init__ 的 CodeWebViewer，注入 mock page 与全文文本。"""
    viewer = CodeWebViewer.__new__(CodeWebViewer)

    class _FakePage:
        def selectedText(self):
            return selected

    viewer.page = lambda: _FakePage()
    viewer.get_plain_text = lambda: full_text
    return viewer


def _capture_clipboard_text(viewer: CodeWebViewer) -> str:
    """执行复制并读回离屏剪贴板。"""
    QApplication.clipboard().clear()
    viewer._copy_to_clipboard()
    return QApplication.clipboard().text()


def test_copy_prefers_selection(qapp):
    """有选中文本时，右键复制只复制选中内容而非全文。"""
    viewer = _make_viewer(selected="选中的文字", full_text="完整内容很长很长")
    assert _capture_clipboard_text(viewer) == "选中的文字"


def test_copy_normalizes_paragraph_separator(qapp):
    """WebEngine 选区中的块级分隔符 \\u2029 应规范化为 \\n。"""
    viewer = _make_viewer(selected="第一行\u2029第二行", full_text="全文")
    assert _capture_clipboard_text(viewer) == "第一行\n第二行"


def test_copy_falls_back_to_full_text_when_no_selection(qapp):
    """无选中文本时，降级复制全文（原有行为）。"""
    viewer = _make_viewer(selected="", full_text="完整内容")
    assert _capture_clipboard_text(viewer) == "完整内容"


def test_copy_empty_full_text_does_not_write(qapp):
    """选中与全文均为空时，不应写入剪贴板。"""
    viewer = _make_viewer(selected="", full_text="")
    QApplication.clipboard().setText("保留原内容")
    viewer._copy_to_clipboard()
    assert QApplication.clipboard().text() == "保留原内容"
