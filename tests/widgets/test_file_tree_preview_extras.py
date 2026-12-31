# -*- coding: utf-8 -*-
"""file-tree 插件：预览增强回归测试（语法高亮 / 自动换行 / 打开方式）

覆盖：
- 语法高亮分桶（样式键命中、行号对齐、未知类型与超大文件降级）
- 代码视图开关（高亮关闭后 spans 清空、换行状态可切、字号可缩放）
- 打开方式（命令行占位符实例化、无占位符追加路径、无平台适配时空列表）
"""

import importlib.util
import os
import sys
from pathlib import Path

import pytest
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QColor, QImage
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QWidget

_QAPP = QApplication.instance() or QApplication(sys.argv)

_PLUGIN_UI = Path(__file__).resolve().parent.parent.parent / "plugins" / "file-tree" / "ui"


def _load_package():
    if "file_tree_extras_ui" in sys.modules:
        return
    spec = importlib.util.spec_from_file_location(
        "file_tree_extras_ui", _PLUGIN_UI / "__init__.py", submodule_search_locations=[str(_PLUGIN_UI)]
    )
    pkg = importlib.util.module_from_spec(spec)
    sys.modules["file_tree_extras_ui"] = pkg
    spec.loader.exec_module(pkg)


_load_package()
import file_tree_extras_ui.highlight as highlight_mod  # noqa: E402
import file_tree_extras_ui.openwith as openwith_mod  # noqa: E402
import file_tree_extras_ui.preview as preview_mod  # noqa: E402
from plugins.qt_frontend.widgets.servo_view import servo_host_path  # noqa: E402

_HAS_PYGMENTS = importlib.util.find_spec("pygments") is not None


# ── 语法高亮 ──

class TestHighlightSpans:
    @pytest.mark.skipif(not _HAS_PYGMENTS, reason="环境无 pygments")
    def test_python_styles_and_lines(self, tmp_path):
        src = 'import os\n\n# 注释\ndef run():\n    return "文本"\n'
        p = tmp_path / "a.py"
        p.write_text(src, encoding="utf-8")
        spans, language, skipped = highlight_mod.analyze(str(p), src)
        assert skipped == ""
        assert "Python" in language
        assert len(spans) == src.count("\n") + 1
        styles = {style for line in spans for _s, _e, style in line}
        assert {"keyword", "comment", "string"} <= styles
        # 第一行 "import" 命中关键字，且列范围落在 import 内
        import_spans = [s for s in spans[0] if s[2] == "keyword"]
        assert import_spans and import_spans[0][0] == 0 and import_spans[0][1] == len("import")

    def test_unknown_extension_degrades(self, tmp_path):
        p = tmp_path / "a.unknownext"
        text = "hello\nworld\n"
        p.write_text(text, encoding="utf-8")
        spans, language, skipped = highlight_mod.analyze(str(p), text)
        assert spans == [] and language == ""
        assert skipped in {"unknown", "failed"}

    @pytest.mark.skipif(not _HAS_PYGMENTS, reason="环境无 pygments")
    def test_oversize_bytes_degrades(self, tmp_path):
        p = tmp_path / "big.py"
        text = "x = 1\n" * 10
        p.write_text(text, encoding="utf-8")
        orig = highlight_mod.HIGHLIGHT_MAX_BYTES
        highlight_mod.HIGHLIGHT_MAX_BYTES = 4
        try:
            _spans, _lang, skipped = highlight_mod.analyze(str(p), text)
        finally:
            highlight_mod.HIGHLIGHT_MAX_BYTES = orig
        assert skipped == "too_large"

    @pytest.mark.skipif(not _HAS_PYGMENTS, reason="环境无 pygments")
    def test_oversize_lines_degrades(self, tmp_path):
        p = tmp_path / "long.py"
        text = "x = 1\n" * 10
        p.write_text(text, encoding="utf-8")
        orig = highlight_mod.HIGHLIGHT_MAX_LINES
        highlight_mod.HIGHLIGHT_MAX_LINES = 3
        try:
            _spans, _lang, skipped = highlight_mod.analyze(str(p), text)
        finally:
            highlight_mod.HIGHLIGHT_MAX_LINES = orig
        assert skipped == "too_many_lines"


# ── 代码视图开关 ──

class TestCodeViewToggles:
    def _view(self):
        view = preview_mod._CodeView()
        view.apply_theme(
            text_color=QColor(230, 230, 230),
            gutter_text=QColor(150, 150, 150),
            gutter_bg=QColor(255, 255, 255, 16),
            selection=QColor(80, 150, 220, 70),
            font_pixel_size=13,
            is_dark=True,
        )
        return view

    @pytest.mark.skipif(not _HAS_PYGMENTS, reason="环境无 pygments")
    def test_set_source_highlights_and_toggle_clears(self, tmp_path, qtbot):
        p = tmp_path / "b.py"
        text = "def f():\n    return 1\n"
        p.write_text(text, encoding="utf-8")
        view = self._view()
        try:
            _lang, skipped = view.set_source(str(p), text)
            assert skipped == ""
            qtbot.waitUntil(view._highlighter.has_spans)
            view.set_highlight_enabled(False)
            assert not view._highlighter.has_spans()
            view.set_highlight_enabled(True)
            qtbot.waitUntil(view._highlighter.has_spans)
        finally:
            view.deleteLater()

    def test_wrap_toggle(self):
        view = self._view()
        try:
            assert view.wrap_enabled() is False
            view.set_wrap(True)
            assert view.wrap_enabled() is True
            view.set_wrap(False)
            assert view.wrap_enabled() is False
        finally:
            view.deleteLater()

    def test_font_size_clamped(self):
        view = self._view()
        try:
            view.set_font_pixel_size(100)
            assert view.font_pixel_size() == 32
            view.set_font_pixel_size(1)
            assert view.font_pixel_size() == 10
        finally:
            view.deleteLater()


# ── 预览页控件可见性 ──

class TestPreviewControls:
    def _page(self):
        page = preview_mod.FilePreviewPage()
        page.set_colors(
            {
                "text": QColor(230, 230, 230),
                "text_secondary": QColor(150, 150, 150),
                "accent": QColor(80, 150, 220),
                "border": QColor(255, 255, 255, 40),
                "is_dark": True,
                "font_family": "Microsoft YaHei",
                "font_size": 14,
            }
        )
        return page

    def test_repeated_markdown_load_releases_old_documents(self, tmp_path, monkeypatch):
        from PyQt5.QtCore import QCoreApplication, QEvent
        from PyQt5.QtGui import QTextDocument

        path = tmp_path / "note.md"
        page = self._page()
        # 强制 Qt 回退路径：验证 QTextDocument 重复加载不泄漏旧文档
        monkeypatch.setattr(page, "_ensure_md_web", lambda: None)
        try:
            for i in range(8):
                path.write_bytes(f"# Revision {i}".encode())
                assert page.load(str(path))
                QApplication.processEvents()
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                assert page._md_view.toPlainText() == f"Revision {i}"
                assert len(page._md_view.findChildren(QTextDocument)) == 1
        finally:
            page.deleteLater()

    def test_preview_toolbar_icons_are_painted(self, qtbot):
        page = self._page()
        qtbot.addWidget(page)
        bar = page._find_bar
        for button in (page._wrap_btn, page._diff_btn, bar._prev_btn, bar._next_btn, bar._close_btn):
            assert not button.text()
            image = button.icon().pixmap(16, 16).toImage()
            assert not image.isNull()
            assert any(image.pixelColor(x, y).alpha() for x in range(image.width()) for y in range(image.height()))

    def test_text_shows_view_controls(self, tmp_path):
        p = tmp_path / "c.txt"
        p.write_text("hello\n", encoding="utf-8")
        page = self._page()
        try:
            assert page.load(str(p))
            assert page._wrap_btn.isVisible() or not page.isVisible()  # 未 show 时 isVisible 为 False
            assert page._wrap_btn.isHidden() is False
            assert page._highlight_btn.isHidden() is False
        finally:
            page.deleteLater()

    def test_image_hides_text_controls(self, tmp_path):
        p = tmp_path / "d.png"
        img = QImage(60, 40, QImage.Format_RGB32)
        img.fill(QColor("#3366cc"))
        assert img.save(str(p), "PNG")
        page = self._page()
        try:
            assert page.load(str(p))
            assert page._wrap_btn.isHidden() is True
            assert page._highlight_btn.isHidden() is True
            assert page._zoom_in_btn.isHidden() is False
        finally:
            page.deleteLater()

    def test_open_with_signal_emits_path(self, tmp_path):
        p = tmp_path / "e.txt"
        p.write_text("x\n", encoding="utf-8")
        page = self._page()
        got = []
        page.open_with_requested.connect(got.append)
        try:
            page.load(str(p))
            page._emit_open_with()
            assert got == [str(p)]
        finally:
            page.deleteLater()


# ── 打开方式 ──

class TestOpenWith:
    def test_build_args_replaces_placeholder(self):
        opener = openwith_mod.Opener(label="X", exe="C:/x/x.exe", command='"C:/x/x.exe" "%1"')
        assert openwith_mod.build_args(opener, "D:/a b/c.py") == ["C:/x/x.exe", "D:/a b/c.py"]

    def test_build_args_appends_when_no_placeholder(self):
        opener = openwith_mod.Opener(label="X", exe="C:/x/x.exe", command="C:/x/x.exe")
        assert openwith_mod.build_args(opener, "D:/c.py") == ["C:/x/x.exe", "D:/c.py"]

    def test_build_args_without_command(self):
        opener = openwith_mod.Opener(label="X", exe="C:/x/x.exe")
        assert openwith_mod.build_args(opener, "D:/c.py") == ["C:/x/x.exe", "D:/c.py"]

    def test_list_openers_smoke(self, tmp_path):
        p = tmp_path / "f.py"
        p.write_text("x\n", encoding="utf-8")
        openers = openwith_mod.list_openers(str(p))
        assert isinstance(openers, list)
        if os.name != "nt" and sys.platform != "darwin":
            assert openers == []
            return
        # Windows 和 macOS 读取本机关联，逐项检查字段完整性
        for opener in openers:
            assert opener.label
            assert opener.exe
            assert opener.command

    def test_list_openers_unknown_extension_empty(self, tmp_path):
        p = tmp_path / "g.zzzunknown"
        p.write_text("x\n", encoding="utf-8")
        assert openwith_mod.list_openers(str(p)) == []


class TestWebMediaPreview:
    def test_video_document_uses_local_media_url(self, tmp_path):
        path = tmp_path / "demo clip.mp4"
        path.write_bytes(b"video")

        document, kind = preview_mod.build_media_document(str(path))

        assert kind == "video"
        assert "<video controls preload=\"metadata\"" in document
        assert "file:///" in document
        assert "此视频格式无法由当前运行环境播放" in document

    def test_obj_document_embeds_model_and_webgl_controls(self, tmp_path):
        path = tmp_path / "triangle.obj"
        path.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="utf-8")

        document, kind = preview_mod.build_media_document(str(path))

        assert kind == "model"
        assert "<canvas>" in document
        assert "data-model" in document
        assert "拖动旋转 · 滚轮缩放" in document

    def test_media_extensions_are_detected(self, tmp_path):
        video = tmp_path / "clip.webm"
        model = tmp_path / "mesh.stl"
        glb = tmp_path / "scene.glb"
        video.write_bytes(b"video")
        model.write_bytes(b"solid empty\nendsolid empty\n")
        glb.write_bytes(b"glTF")

        assert preview_mod.detect_kind(str(video)) == "video"
        assert preview_mod.detect_kind(str(model)) == "model"
        assert preview_mod.detect_kind(str(glb)) == "model"


# ── markdown / HTML 渲染态（插件 WebView）──

class _FakeWebPage:
    def __init__(self, view):
        self._view = view
        self.channel = None

    def setWebChannel(self, channel):
        self.channel = channel


class _FakeWebView(QWidget):
    loadFinished = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.html = None
        self.base_url = None
        self._page = _FakeWebPage(self)

    def page(self):
        return self._page

    def setHtml(self, html, baseUrl=None):
        self.html = html
        self.base_url = baseUrl


class TestRichPreviewWebView:
    def _page(self):
        page = preview_mod.FilePreviewPage()
        page.set_colors(
            {
                "text": QColor(230, 230, 230),
                "text_secondary": QColor(150, 150, 150),
                "accent": QColor(80, 150, 220),
                "border": QColor(255, 255, 255, 40),
                "is_dark": True,
                "font_family": "Microsoft YaHei",
                "font_size": 14,
            }
        )
        return page

    def test_markdown_renders_via_webview(self, tmp_path, monkeypatch):
        import drifox_zero.sdk as sdk
        from PyQt5.QtCore import QUrl

        monkeypatch.setattr(sdk, "WebView", _FakeWebView, raising=False)
        p = tmp_path / "note.md"
        p.write_text(
            "# 标题\n\n| 列A | 列B |\n|---|---|\n| 1 | 2 |\n\n```python\nprint(1)\n```\n\n[链接](https://example.com)\n",
            encoding="utf-8",
        )
        page = self._page()
        try:
            assert page.load(str(p))
            QApplication.processEvents()
            web = page._md_web
            assert isinstance(web, _FakeWebView)
            assert "<h1>标题</h1>" in web.html
            assert "<table>" in web.html
            assert "codehilite" in web.html
            assert "openLink" in web.html
            assert "--drifox-scrollbar-size: 6px" in web.html
            assert web.base_url == QUrl.fromLocalFile(str(tmp_path) + os.sep)
            # 主题切换：重新生成 HTML（浅色滚动条 thumb）
            old = web.html
            page.set_colors(
                {
                    "text": QColor(20, 20, 20),
                    "text_secondary": QColor(100, 100, 100),
                    "accent": QColor(30, 100, 200),
                    "border": QColor(0, 0, 0, 40),
                    "is_dark": False,
                    "font_family": "Microsoft YaHei",
                    "font_size": 14,
                }
            )
            assert web.html != old
            assert "rgba(0,0,0,0.22)" in web.html
        finally:
            page.deleteLater()
            QApplication.processEvents()

    def test_html_renders_via_webview_with_utf8_and_scripts(self, tmp_path, monkeypatch):
        import drifox_zero.sdk as sdk

        monkeypatch.setattr(sdk, "WebView", _FakeWebView, raising=False)
        p = tmp_path / "page.html"
        p.write_text(
            '<html><head><meta charset="gbk"><title>t</title></head><body><h1>你好</h1></body></html>',
            encoding="utf-8",
        )
        page = self._page()
        try:
            assert page.load(str(p))
            QApplication.processEvents()
            web = page._md_web
            assert isinstance(web, _FakeWebView)
            assert "<h1>你好</h1>" in web.html
            assert '<meta charset="utf-8">' in web.html
            assert "gbk" not in web.html
            assert "openLink" in web.html
            assert "--drifox-scrollbar-size:6px" in web.html
            # 三态循环：渲染 → 源码高亮 → 纯文本 → 渲染
            page._on_code_button()
            assert page._md_mode == "source_hl"
            page._on_code_button()
            assert page._md_mode == "source_plain"
            page._on_code_button()
            assert page._md_mode == "render"
        finally:
            page.deleteLater()
            QApplication.processEvents()

    @pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")
    def test_html_preview_renders_in_servo(self, tmp_path):
        import time

        p = tmp_path / "page.html"
        p.write_text("<html><body><h1>Servo HTML 预览</h1></body></html>", encoding="utf-8")
        page = self._page()
        page.resize(600, 400)
        page.show()
        try:
            assert page.load(str(p))
            deadline = time.monotonic() + 15
            texts = []
            while time.monotonic() < deadline:
                QApplication.processEvents()
                web = page._md_web
                if web is not None:
                    web.page().toPlainText(texts.append)
                for _ in range(5):
                    QApplication.processEvents()
                    time.sleep(0.01)
                if any(t and "Servo HTML 预览" in t for t in texts):
                    break
            assert any(t and "Servo HTML 预览" in t for t in texts)
        finally:
            page.deleteLater()
            QApplication.processEvents()


def _minimal_glb() -> bytes:
    import json as _json
    import struct as _struct

    positions = _struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0)
    indices = _struct.pack("<3H", 0, 1, 2)
    bin_data = positions + indices
    doc = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5123, "count": 3, "type": "SCALAR"},
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": 36},
            {"buffer": 0, "byteOffset": 36, "byteLength": 6},
        ],
        "buffers": [{"byteLength": len(bin_data)}],
    }
    js = _json.dumps(doc).encode("utf-8")
    js += b" " * ((4 - len(js) % 4) % 4)
    bin_data += b"\x00" * ((4 - len(bin_data) % 4) % 4)
    total = 12 + 8 + len(js) + 8 + len(bin_data)
    return (
        _struct.pack("<4sII", b"glTF", 2, total)
        + _struct.pack("<II", len(js), 0x4E4F534A)
        + js
        + _struct.pack("<II", len(bin_data), 0x004E4942)
        + bin_data
    )


class TestMediaAndRichKinds:
    def _page(self):
        page = preview_mod.FilePreviewPage()
        page.set_colors(
            {
                "text": QColor(230, 230, 230),
                "text_secondary": QColor(150, 150, 150),
                "accent": QColor(80, 150, 220),
                "border": QColor(255, 255, 255, 40),
                "is_dark": True,
                "font_family": "Microsoft YaHei",
                "font_size": 14,
            }
        )
        return page

    def test_audio_document(self, tmp_path):
        p = tmp_path / "tone.wav"
        p.write_bytes(b"RIFF")
        doc, kind = preview_mod.build_media_document(str(p))
        assert kind == "audio"
        assert '<audio controls preload="metadata"' in doc
        assert "file:///" in doc
        assert "此音频格式无法由当前运行环境播放" in doc

    def test_stl_and_glb_models(self, tmp_path):
        stl = tmp_path / "tri.stl"
        stl.write_text(
            "solid t\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid t\n",
            encoding="utf-8",
        )
        doc, kind = preview_mod.build_media_document(str(stl))
        assert kind == "model"
        assert "<canvas>" in doc and "data-model" in doc
        assert "拖动旋转 · 滚轮缩放" in doc
        assert "data-positions=" in doc
        glb = tmp_path / "tri.glb"
        glb.write_bytes(_minimal_glb())
        doc2, kind2 = preview_mod.build_media_document(str(glb))
        assert kind2 == "model"
        assert 'data-model="glb"' in doc2

    def test_mindmap_formats(self, tmp_path):
        import json as _json
        import zipfile as _zipfile

        mm = tmp_path / "plan.mm"
        mm.write_text(
            '<map version="1.0.1"><node TEXT="根"><node TEXT="分支A"><node TEXT="叶子"/></node><node TEXT="分支B"/></node></map>',
            encoding="utf-8",
        )
        doc, kind = preview_mod.build_media_document(str(mm))
        assert kind == "mindmap"
        assert "根" in doc and "叶子" in doc and "mm-tree" in doc
        opml = tmp_path / "plan.opml"
        opml.write_text('<opml><body><outline text="Root"><outline text="Child"/></outline></body></opml>', encoding="utf-8")
        doc2, kind2 = preview_mod.build_media_document(str(opml))
        assert kind2 == "mindmap" and "Child" in doc2
        xmind = tmp_path / "plan.xmind"
        with _zipfile.ZipFile(xmind, "w") as zf:
            zf.writestr(
                "content.json",
                _json.dumps([{"rootTopic": {"title": "X根", "children": {"attached": [{"title": "X子"}]}}}]),
            )
        doc3, kind3 = preview_mod.build_media_document(str(xmind))
        assert kind3 == "mindmap" and "X根" in doc3 and "X子" in doc3

    def test_web_media_kind_renders_via_webview_and_hides_text_controls(self, tmp_path, monkeypatch):
        import drifox_zero.sdk as sdk

        monkeypatch.setattr(sdk, "WebView", _FakeWebView, raising=False)
        p = tmp_path / "tri.obj"
        p.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="utf-8")
        page = self._page()
        try:
            assert page.load(str(p))
            QApplication.processEvents()
            web = page._md_web
            assert isinstance(web, _FakeWebView)
            assert "<canvas>" in web.html
            assert page._edit_btn.isHidden()
            assert page._highlight_btn.isHidden()
        finally:
            page.deleteLater()
            QApplication.processEvents()

    def test_gif_animates_in_image_view_and_releases_on_switch(self, tmp_path):
        from PyQt5.QtGui import QMovie
        from PyQt5.QtTest import QSignalSpy

        # 两帧循环 GIF，无需 Pillow 或 Servo。
        path = tmp_path / "动图 #1.GIF"
        path.write_bytes(
            bytes.fromhex(
                "4749463839610200020081000012ab3400000000000000000021ff0b4e45545343415045322e300301000000"
                "21f904000c0000002c000000000200020000080600010804101000"
                "21f904010c0001002c000000000200020081be41760000000000000000000806000108041010003b"
            )
        )
        page = self._page()
        try:
            assert page.load(str(path))
            view = page._image_view
            assert page._content.currentWidget() is view and page._md_web is None
            movie = view._movie
            assert movie.cacheMode() == QMovie.CacheNone
            assert movie.state() == QMovie.Paused
            page.show()
            view.zoom_in()
            first = view._pixmap.toImage().pixelColor(0, 0)
            assert QSignalSpy(movie.frameChanged).wait(1500)
            assert view._pixmap.toImage().pixelColor(0, 0) != first
            assert view.zoom == 1.25
            page.hide()
            assert movie.state() == QMovie.Paused
            page.show()
            assert movie.state() == QMovie.Running
            static = tmp_path / "frame.png"
            assert view._pixmap.save(str(static))
            assert page.load(str(static))
            assert movie.state() == QMovie.NotRunning
            assert view._movie is None and view.has_image()
        finally:
            page.close()
            page.deleteLater()

    def test_bad_or_oversized_gif_shows_error(self, tmp_path, monkeypatch):
        path = tmp_path / "bad.gif"
        path.write_bytes(b"invalid")
        page = self._page()
        try:
            assert not page.load(str(path))
            assert page._content.currentWidget().isAncestorOf(page._msg_label)
            assert page._image_view._movie is None
            monkeypatch.setattr(preview_mod, "IMAGE_MAX_BYTES", 1)
            assert not page.load(str(path))
            assert "图片过大" in page._msg_label.text()
            assert page._image_view._movie is None
        finally:
            page.deleteLater()

    def test_empty_webm_skips_decoder(self, tmp_path):
        video = tmp_path / "empty.webm"
        video.touch()
        page = self._page()
        try:
            assert page.load(str(video))
            view = page._media_view
            assert view._player is None
            assert "0 字节" in view._error_label.text()
            assert not view._error_label.isHidden()
            assert view._controls.isHidden()
        finally:
            page.deleteLater()
            QApplication.processEvents()

    def test_video_and_audio_use_qt_player(self, tmp_path):
        video = tmp_path / "clip.mp4"
        video.write_bytes(b"\x00" * 64)
        audio = tmp_path / "tone.wav"
        audio.write_bytes(b"RIFF" + b"\x00" * 64)
        page = self._page()
        try:
            assert page.load(str(video))
            assert page._content.currentIndex() == preview_mod._PAGE_PLAYER
            assert page._media_view._kind == "video"
            assert page._media_view.is_stopped() is False
            assert page._edit_btn.isHidden()
            assert page._highlight_btn.isHidden()
            assert page.load(str(audio))
            assert page._media_view._kind == "audio"
            assert page._media_view._audio_card.isHidden() is False
            assert page._media_view._video_host.isHidden() is True
            # 错误提示：InvalidMedia / error 时隐藏控件显示提示
            page._media_view._on_error(preview_mod.QMediaPlayer.InvalidMedia)
            assert page._media_view._error_label.isHidden() is False
            assert page._media_view._controls.isHidden() is True
            # 隐藏释放：停止并卸下媒体（未显示过的控件 hide 不触发 hideEvent）
            page.resize(400, 300)
            page.show()
            QApplication.processEvents()
            page._media_view.load(str(audio), "audio")
            page.hide()
            QApplication.processEvents()
            assert page._media_view.is_stopped() is True
        finally:
            page.deleteLater()
            QApplication.processEvents()

    @pytest.mark.skipif(sys.platform not in ("darwin", "win32"), reason="原生视频输出回归")
    @pytest.mark.parametrize("extension", ["webm", "mp4"])
    def test_media_playback_keeps_video_in_qt_scene(self, tmp_path, monkeypatch, extension):
        from PyQt5.QtMultimediaWidgets import QGraphicsVideoItem

        active_outputs = []
        plays = []
        real_player = preview_mod.QMediaPlayer

        class Player(real_player):
            def setVideoOutput(self, output):  # noqa: N802
                active_outputs.append(output)
                super().setVideoOutput(output)

            def setMedia(self, _media):  # noqa: N802
                pass

            def play(self):
                plays.append(active_outputs[-1] if active_outputs else None)

        monkeypatch.setattr(preview_mod, "QMediaPlayer", Player)
        page = self._page()
        page.resize(480, 360)
        page.show()
        try:
            player_view = page._media_view
            a = tmp_path / "sample.wav"
            v = tmp_path / f"sample.{extension}"
            for path in (a, v):
                path.write_bytes(b"mock media")
            for path in (a, v, a):
                assert page.load(str(path))
                QApplication.processEvents()
                assert player_view._play_btn.isVisible()
                assert not player_view.testAttribute(Qt.WA_NativeWindow)
                QTest.mouseClick(player_view._play_btn, Qt.LeftButton)
            assert len(plays) == 3
            assert plays[0] is None
            item = player_view._video_output
            assert isinstance(item, QGraphicsVideoItem)
            # Windows 必须在场景首绘前连接已有表面，切回音频仍应解绑。
            assert plays[1] is (item.videoSurface() if sys.platform == "win32" else item)
            assert plays[2] is None
            assert active_outputs == [plays[1], None]
            assert page.load(str(v))
            QApplication.processEvents()
            QTest.mouseClick(player_view._video.viewport(), Qt.LeftButton)
            assert plays[-1] is plays[1] and len(plays) == 4
        finally:
            page.hide()
            page.deleteLater()
            QApplication.processEvents()

    def test_svg_csv_json_render_via_webview(self, tmp_path, monkeypatch):
        import drifox_zero.sdk as sdk
        from PyQt5.QtGui import QTextDocument

        monkeypatch.setattr(sdk, "WebView", _FakeWebView, raising=False)
        page = self._page()
        try:
            svg = tmp_path / "icon.svg"
            svg.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle cx="5" cy="5" r="4"/></svg>',
                encoding="utf-8",
            )
            assert page.load(str(svg))
            QApplication.processEvents()
            assert "<circle" in page._md_web.html
            csv_path = tmp_path / "data.csv"
            csv_path.write_text("name,value\nalpha,1\nbeta,2\n", encoding="utf-8")
            assert page.load(str(csv_path))
            QApplication.processEvents()
            assert "<table>" in page._md_web.html and "<th>name</th>" in page._md_web.html
            json_path = tmp_path / "data.json"
            json_path.write_text('{"a": [1, true, null, {"b": "x"}, {}, []]}', encoding="utf-8")
            assert page.load(str(json_path))
            QApplication.processEvents()
            html = page._md_web.html
            assert "<details open>" in html and "j-key" in html
            # 展开的嵌套容器要逐层闭合，空容器仍然只显示一对括号。
            doc = QTextDocument()
            doc.setHtml(html)
            assert "".join(c for c in doc.toPlainText() if c in "{}[]") == "{[{}{}[]]}"
            page._on_code_button()
            assert page._md_mode == "source_hl"
        finally:
            page.deleteLater()
            QApplication.processEvents()

    def test_hide_releases_webview_and_show_rerenders(self, tmp_path, monkeypatch):
        import drifox_zero.sdk as sdk

        monkeypatch.setattr(sdk, "WebView", _FakeWebView, raising=False)
        p = tmp_path / "note.md"
        p.write_text("# 标题\n", encoding="utf-8")
        page = self._page()
        try:
            page.resize(400, 300)
            page.show()
            assert page.load(str(p))
            QApplication.processEvents()
            first = page._md_web
            assert isinstance(first, _FakeWebView)
            page.hide()
            QApplication.processEvents()
            assert page._md_web is None
            assert page._md_web_released is True
            page.show()
            QApplication.processEvents()
            assert isinstance(page._md_web, _FakeWebView)
            assert page._md_web is not first
            assert "<h1>标题</h1>" in page._md_web.html
        finally:
            page.deleteLater()
            QApplication.processEvents()

    def test_reopened_preview_ignores_failure_from_released_view(self, qtbot, monkeypatch):
        import drifox_zero.sdk as sdk

        monkeypatch.setattr(sdk, "WebView", _FakeWebView, raising=False)
        page = self._page()
        qtbot.addWidget(page)
        page.show()
        page._kind, page._path = "markdown", "note.md"
        page._render_rich(page._kind, page._path, "# 内容")
        first = page._md_web
        # 同一轮隐藏后立即重开，旧 WebView 的 deleteLater 尚未执行。
        page.hide()
        page.show()
        current = page._md_web
        assert isinstance(current, _FakeWebView) and current is not first
        first.loadFinished.emit(False)
        assert page._md_web_ok and not page._md_web_disabled
        assert page._md_stack.currentWidget() is current
        current.loadFinished.emit(False)
        assert not page._md_web_ok and page._md_web_disabled
        assert page._md_stack.currentWidget() is not current

    def test_switch_to_text_releases_webview(self, tmp_path, monkeypatch):
        import drifox_zero.sdk as sdk

        monkeypatch.setattr(sdk, "WebView", _FakeWebView, raising=False)
        md = tmp_path / "note.md"
        md.write_text("# 标题\n", encoding="utf-8")
        txt = tmp_path / "a.py"
        txt.write_text("print(1)\n", encoding="utf-8")
        page = self._page()
        try:
            assert page.load(str(md))
            QApplication.processEvents()
            assert page._md_web is not None
            assert page.load(str(txt))
            QApplication.processEvents()
            assert page._md_web is None
            assert page._md_web_released is False
        finally:
            page.deleteLater()
            QApplication.processEvents()

    def test_oversized_model_shows_error(self, tmp_path, monkeypatch):
        p = tmp_path / "big.obj"
        p.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="utf-8")
        monkeypatch.setattr(preview_mod, "_MODEL_MAX_BYTES", 8)
        doc, kind = preview_mod.build_media_document(str(p))
        assert kind == "model"
        assert "模型文件过大" in doc

