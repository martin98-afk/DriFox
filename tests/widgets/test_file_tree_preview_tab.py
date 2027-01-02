# -*- coding: utf-8 -*-
"""file-tree：双击可预览文件改为打开独立工作台页签（window.workbench.open_tab）。"""
import importlib.util
import sys
from pathlib import Path

import pytest
from PyQt5.QtWidgets import QApplication

_QAPP = QApplication.instance() or QApplication(sys.argv)
_PLUGIN_UI = Path(__file__).resolve().parent.parent.parent / "plugins" / "file-tree" / "ui"


def _load_ui():
    name = "file_tree_preview_tab_ui"
    if name in sys.modules:
        return sys.modules[f"{name}.cards"]
    spec = importlib.util.spec_from_file_location(
        name, _PLUGIN_UI / "__init__.py", submodule_search_locations=[str(_PLUGIN_UI)]
    )
    pkg = importlib.util.module_from_spec(spec)
    sys.modules[name] = pkg
    spec.loader.exec_module(pkg)
    spec2 = importlib.util.spec_from_file_location(f"{name}.cards", _PLUGIN_UI / "cards.py")
    mod = importlib.util.module_from_spec(spec2)
    sys.modules[f"{name}.cards"] = mod
    spec2.loader.exec_module(mod)
    return mod


def _ctx():
    return {
        "project_root": str(Path(__file__).parent.parent.parent),
        "font_family": "Microsoft YaHei",
        "font_size": 14,
        "is_dark": True,
        "plugin_icon": {},
        "colors": {},
    }


class _FakePreview:
    instances = []

    def __init__(self, tree, path, tab_id):
        self.tree = tree
        self.path = path
        self.tab_id = tab_id
        self.deleted = False
        _FakePreview.instances.append(self)

    def confirm_close(self):
        return True

    def deleteLater(self):
        self.deleted = True


def test_double_click_preview_opens_standalone_tab(monkeypatch, tmp_path):
    cards = _load_ui()
    _FakePreview.instances.clear()
    card = cards.FileTreeCard()
    card.set_context(_ctx())
    path = tmp_path / "demo.txt"
    path.write_text("hello", encoding="utf-8")
    calls = []

    def open_tab(tab_id, title, widget=None, *, activate=True, on_close=None):
        calls.append((tab_id, title, widget, activate, on_close))
        return widget is not None  # 首次查重返回 False，带页内容才真正创建

    fake_wb = {"open_tab": open_tab}
    monkeypatch.setattr(cards, "caps_for", lambda *a, **k: fake_wb)
    monkeypatch.setattr(cards, "PreviewTabPage", _FakePreview)
    fallback = []
    monkeypatch.setattr(card, "_open_preview", lambda p: fallback.append(p))

    card._on_file_activated(str(path))

    assert fallback == [], "双击应开独立页签，不再走卡片内预览"
    assert len(calls) == 2
    assert calls[0][2] is None and calls[0][3] is True
    page = calls[1][2]
    assert isinstance(page, _FakePreview)
    assert calls[1][0] == calls[0][0]
    assert calls[1][1] == "demo.txt"
    assert calls[1][3] is True
    assert calls[1][4] == page.confirm_close
    assert page.path == str(path)


def test_preview_tab_passes_unified_scrollbar_qss(monkeypatch, tmp_path):
    import drifox_zero.sdk as sdk

    cards = _load_ui()
    monkeypatch.setattr(
        sdk,
        "get_unified_scrollbar_style",
        lambda width=6: f"QScrollBar:vertical {{ width: {width}px; }}",
        raising=False,
    )
    card = cards.FileTreeCard()
    card.set_context(_ctx())
    path = tmp_path / "demo.py"
    path.write_text("print(1)\n", encoding="utf-8")
    try:
        page = cards.PreviewTabPage(card, str(path), "preview-test")
        assert "QScrollBar:vertical" in page._page._code_view.styleSheet()
        page.deleteLater()
    finally:
        card._cleanup_worker()
        card.deleteLater()
        QApplication.processEvents()


def test_double_click_preview_falls_back_to_inline_without_capability(monkeypatch, tmp_path):
    cards = _load_ui()
    card = cards.FileTreeCard()
    card.set_context(_ctx())
    path = tmp_path / "demo.txt"
    path.write_text("hello", encoding="utf-8")
    monkeypatch.setattr(cards, "caps_for", lambda *a, **k: None)
    fallback = []
    monkeypatch.setattr(card, "_open_preview", lambda p: fallback.append(p))

    card._on_file_activated(str(path))

    assert fallback == [str(path)]


def test_preview_tab_retains_background_during_viewport_resize(tmp_path, qtbot):
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要 Servo 宿主")
    cards = _load_ui()
    card = cards.FileTreeCard()
    qtbot.addWidget(card)
    card.set_context(_ctx())
    path = tmp_path / "resize.html"
    path.write_text(
        "<!doctype html><html><head><style>"
        "html { background: #405060 }"
        "@media (min-width: 580px) { html { background: #283848 } }"
        "</style></head><body>Resize preview</body></html>",
        encoding="utf-8",
    )
    page = cards.PreviewTabPage(card, str(path), "preview-resize")
    qtbot.addWidget(page)
    page.resize(530, 330)
    page.show()
    qtbot.waitUntil(lambda: page._page._md_web is not None, timeout=5000)
    view = page._page._md_web._view

    def edge_color():
        image = view.grab().toImage()
        return image.pixelColor(image.width() - 12, image.height() - 12).name()

    narrow, wide = "#405060", "#283848"
    qtbot.waitUntil(lambda: edge_color() == narrow, timeout=10000)
    observed = []
    view.framePresented.connect(lambda: observed.append(edge_color()))
    for _ in range(2):
        for width, height, before, after in ((650, 400, narrow, wide), (530, 330, wide, narrow)):
            page.resize(width, height)
            # 新 viewport 尚未绘制，窗口新出现的区域也应该沿用旧页面背景。
            assert edge_color() == before
            qtbot.waitUntil(lambda: edge_color() == after, timeout=5000)
    assert observed and set(observed) <= {narrow, wide}
