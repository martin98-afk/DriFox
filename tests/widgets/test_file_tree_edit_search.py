# -*- coding: utf-8 -*-
"""file-tree 插件：预览页就地编辑 / 文件内查找 / 树内文件名筛选 回归测试

覆盖：
- read_text_full 元数据（原编码 / 原行尾 / 截断标记 / mtime）
- 编辑写回保留 CRLF / UTF-8 BOM / GBK 编码
- 截断文件禁止编辑
- 磁盘冲突确认（取消不写、确认覆盖）
- 未保存确认（取消 / 放弃 / 保存 三态）
- markdown 渲染态进入编辑自动切源码态
- ⌘F 文件内查找：匹配计数、上下切换、高亮、关闭清理
- 树内按文件名筛选：proxy 过滤 + 已加载目录匹配分支自动展开
"""

import importlib.util
import os
import sys
from pathlib import Path

import pytest
from PyQt5.QtGui import QColor, QTextCursor
from PyQt5.QtWidgets import QApplication, QMessageBox

# QWidget 构造前必须存在 QApplication
_QAPP = QApplication.instance() or QApplication(sys.argv)

_PLUGIN_UI = Path(__file__).resolve().parent.parent.parent / "plugins" / "file-tree" / "ui"


def _load_package():
    if "file_tree_edit_ui" in sys.modules:
        return
    spec = importlib.util.spec_from_file_location(
        "file_tree_edit_ui", _PLUGIN_UI / "__init__.py", submodule_search_locations=[str(_PLUGIN_UI)]
    )
    pkg = importlib.util.module_from_spec(spec)
    sys.modules["file_tree_edit_ui"] = pkg
    spec.loader.exec_module(pkg)


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


_load_package()
preview_mod = _load_module("file_tree_edit_ui.preview", _PLUGIN_UI / "preview.py")
scanner_mod = _load_module("file_tree_edit_ui.scanner", _PLUGIN_UI / "scanner.py")
cards_mod = _load_module("file_tree_edit_ui.cards", _PLUGIN_UI / "cards.py")

FilePreviewPage = preview_mod.FilePreviewPage
FileTreeCard = cards_mod.FileTreeCard
read_text_full = preview_mod.read_text_full


def _colors():
    return {
        "accent": QColor("#62a0ea"),
        "border": QColor(255, 255, 255, 30),
        "text": QColor(230, 230, 230),
        "text_secondary": QColor(150, 150, 150),
        "card_bg": QColor(33, 33, 38),
        "is_dark": True,
        "font_family": "Microsoft YaHei",
        "font_size": 14,
    }


def _make_page():
    page = FilePreviewPage()
    page.set_colors(_colors())
    return page


def _edit_view(page, text):
    """通过光标插入模拟用户编辑（document().isModified() 会被置真）"""
    cursor = page._code_view.textCursor()
    cursor.movePosition(QTextCursor.End)
    cursor.insertText(text)


# ── 读取元数据 ──


class TestReadTextMeta:
    def test_utf8_plain(self, tmp_path):
        p = tmp_path / "a.txt"
        p.write_bytes(b"hi\n")
        text, hint, meta = read_text_full(str(p))
        assert text == "hi\n"
        assert hint == ""
        assert meta["encoding"] == "utf-8"
        assert meta["eol"] == "\n"
        assert meta["truncated"] is False

    def test_utf8_bom(self, tmp_path):
        p = tmp_path / "bom.txt"
        p.write_bytes("\ufeffhi".encode("utf-8"))
        text, _, meta = read_text_full(str(p))
        assert text == "hi"
        assert meta["encoding"] == "utf-8-sig"

    def test_gbk(self, tmp_path):
        p = tmp_path / "gbk.txt"
        p.write_bytes("中文".encode("gbk"))
        text, _, meta = read_text_full(str(p))
        assert text == "中文"
        assert meta["encoding"] == "gbk"

    def test_crlf(self, tmp_path):
        p = tmp_path / "win.txt"
        p.write_bytes(b"a\r\nb\r\n")
        text, _, meta = read_text_full(str(p))
        assert text == "a\r\nb\r\n"
        assert meta["eol"] == "\r\n"

    def test_truncated_flag(self, tmp_path, monkeypatch):
        monkeypatch.setattr(preview_mod, "TEXT_MAX_LINES", 3)
        p = tmp_path / "big.txt"
        p.write_text("\n".join(str(i) for i in range(10)), encoding="utf-8")
        _, hint, meta = read_text_full(str(p))
        assert meta["truncated"] is True
        assert hint


# ── 就地编辑 / 保存 ──


class TestPreviewEdit:
    def test_save_preserves_crlf(self, tmp_path):
        p = tmp_path / "a.txt"
        p.write_bytes(b"a\r\nb\r\n")
        page = _make_page()
        try:
            page.load(str(p))
            assert page._enter_edit() is True
            assert page._code_view.is_editable() is True
            _edit_view(page, "c")
            assert page._save_btn.isEnabled() is True
            assert page.save_current() is True
            assert p.read_bytes() == b"a\r\nb\r\nc"
            assert page._code_view.document().isModified() is False
        finally:
            page.deleteLater()

    def test_save_preserves_bom(self, tmp_path):
        p = tmp_path / "bom.txt"
        p.write_bytes("\ufeffhello".encode("utf-8"))
        page = _make_page()
        try:
            page.load(str(p))
            page._enter_edit()
            _edit_view(page, " world")
            assert page.save_current() is True
            assert p.read_bytes().startswith(b"\xef\xbb\xbf")
            assert p.read_text(encoding="utf-8-sig") == "hello world"
        finally:
            page.deleteLater()

    def test_save_preserves_gbk(self, tmp_path):
        p = tmp_path / "gbk.txt"
        p.write_bytes("中文".encode("gbk"))
        page = _make_page()
        try:
            page.load(str(p))
            page._enter_edit()
            _edit_view(page, "!")
            assert page.save_current() is True
            assert p.read_bytes() == "中文!".encode("gbk")
        finally:
            page.deleteLater()

    def test_truncated_file_cannot_edit(self, tmp_path, monkeypatch):
        monkeypatch.setattr(preview_mod, "TEXT_MAX_LINES", 3)
        p = tmp_path / "big.txt"
        p.write_text("\n".join(str(i) for i in range(10)), encoding="utf-8")
        page = _make_page()
        try:
            page.load(str(p))
            assert page._edit_btn.isEnabled() is False
            assert page._enter_edit() is False
            assert page._code_view.isReadOnly() is True
        finally:
            page.deleteLater()

    def test_conflict_prompt_can_abort_or_overwrite(self, tmp_path):
        p = tmp_path / "a.txt"
        p.write_text("v1", encoding="utf-8")
        page = _make_page()
        asks = []
        page.prompt_overwrite = lambda text: asks.append(text) or False
        try:
            page.load(str(p))
            page._enter_edit()
            _edit_view(page, " edited")
            p.write_text("external", encoding="utf-8")
            st = os.stat(p)
            os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
            assert page.save_current() is False
            assert p.read_text(encoding="utf-8") == "external"
            assert asks
            page.prompt_overwrite = lambda text: True
            assert page.save_current() is True
            assert p.read_text(encoding="utf-8") == "v1 edited"
        finally:
            page.deleteLater()

    def test_unsaved_confirm_cancel_keeps_editing(self, tmp_path):
        p = tmp_path / "a.txt"
        p.write_text("v1", encoding="utf-8")
        page = _make_page()
        page.prompt_unsaved = lambda text: QMessageBox.Cancel
        try:
            page.load(str(p))
            page._enter_edit()
            _edit_view(page, "!")
            assert page.has_unsaved_changes() is True
            assert page.confirm_switch() is False
            assert page.is_editing() is True
            assert page._code_view.toPlainText() == "v1!"
        finally:
            page.deleteLater()

    def test_unsaved_confirm_discard_restores_disk(self, tmp_path):
        p = tmp_path / "a.txt"
        p.write_text("v1", encoding="utf-8")
        page = _make_page()
        page.prompt_unsaved = lambda text: QMessageBox.No
        try:
            page.load(str(p))
            page._enter_edit()
            _edit_view(page, "!")
            assert page.confirm_switch() is True
            assert page.is_editing() is False
            assert page._code_view.toPlainText() == "v1"
            assert p.read_text(encoding="utf-8") == "v1"
        finally:
            page.deleteLater()

    def test_unsaved_confirm_save_writes_and_exits(self, tmp_path):
        p = tmp_path / "a.txt"
        p.write_text("v1", encoding="utf-8")
        page = _make_page()
        page.prompt_unsaved = lambda text: QMessageBox.Yes
        try:
            page.load(str(p))
            page._enter_edit()
            _edit_view(page, "!")
            assert page.confirm_switch() is True
            assert page.is_editing() is False
            assert p.read_text(encoding="utf-8") == "v1!"
        finally:
            page.deleteLater()

    def test_edit_button_toggles_out_of_edit(self, tmp_path):
        p = tmp_path / "a.txt"
        p.write_text("v1", encoding="utf-8")
        page = _make_page()
        try:
            page.load(str(p))
            page._edit_btn.click()
            assert page.is_editing() is True
            assert page._edit_btn.isEnabled() is True
            page._edit_btn.click()
            assert page.is_editing() is False
            assert page._code_view.isReadOnly() is True
        finally:
            page.deleteLater()

    def test_markdown_enter_edit_switches_to_source(self, tmp_path):
        p = tmp_path / "a.md"
        p.write_text("# Hi\n\ntext\n", encoding="utf-8")
        page = _make_page()
        try:
            page.load(str(p))
            assert page._content.currentIndex() == preview_mod._PAGE_MD
            assert page._enter_edit() is True
            assert page._content.currentIndex() == preview_mod._PAGE_TEXT
            assert page._code_view.is_editable() is True
        finally:
            page.deleteLater()


# ── 文件内查找 ──


class TestFindBar:
    def test_find_steps_and_highlight_cleanup(self, tmp_path):
        p = tmp_path / "a.txt"
        p.write_text("foo bar foo\nFOO\n", encoding="utf-8")
        page = _make_page()
        try:
            page.load(str(p))
            page.open_find()
            assert not page._find_bar.isHidden()
            page._find_bar._edit.setText("foo")
            assert len(page._find_ranges) == 3  # 默认大小写不敏感
            assert page._find_bar._edit.accessibleDescription() == "第 1 项，共 3 项"
            page._step_find(1)
            assert page._find_bar._edit.accessibleDescription() == "第 2 项，共 3 项"
            page._step_find(-1)
            assert page._find_bar._edit.accessibleDescription() == "第 1 项，共 3 项"
            assert len(page._code_view.extraSelections()) == 3
            page._find_bar._edit.setText("no-such-text")
            assert page._find_ranges == []
            assert page._find_bar._edit.accessibleDescription() == "未找到匹配项"
            page.close_find()
            assert page._find_bar.isHidden()
            assert page._code_view.extraSelections() == []
        finally:
            page.deleteLater()

    def test_close_button_and_shortcut_toggle(self, tmp_path):
        p = tmp_path / "b.txt"
        p.write_text("foo foo\n", encoding="utf-8")
        page = _make_page()
        try:
            page.load(str(p))
            page.open_find()
            page._find_bar._edit.setText("foo")
            page._find_bar._close_btn.click()
            assert page._find_bar.isHidden() is True
            assert page._find_ranges == []
            page._on_find_shortcut()
            assert page._find_bar.isHidden() is False
            page._on_find_shortcut()
            assert page._find_bar.isHidden() is True
        finally:
            page.deleteLater()

    def test_escape_from_code_view_closes_find(self, tmp_path):
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest

        p = tmp_path / "c.txt"
        p.write_text("foo foo\n", encoding="utf-8")
        page = _make_page()
        try:
            page.show()
            page.load(str(p))
            page.open_find()
            page._find_bar._edit.setText("foo")
            page._code_view.setFocus()
            QApplication.processEvents()
            QTest.keyClick(page._code_view, Qt.Key_Escape)
            QApplication.processEvents()
            assert page._find_bar.isHidden() is True
        finally:
            page.deleteLater()

    def test_find_in_markdown_render_switches_to_source(self, tmp_path):
        p = tmp_path / "a.md"
        p.write_text("# Head\n\nneedle here\n", encoding="utf-8")
        page = _make_page()
        try:
            page.load(str(p))
            assert page._content.currentIndex() == preview_mod._PAGE_MD
            page.open_find()
            assert page._content.currentIndex() == preview_mod._PAGE_TEXT
            page._find_bar._edit.setText("needle")
            assert len(page._find_ranges) == 1
        finally:
            page.deleteLater()

    def test_find_ignored_for_image(self, tmp_path):
        from PyQt5.QtGui import QImage

        p = tmp_path / "a.png"
        img = QImage(4, 4, QImage.Format_RGB32)
        img.fill(QColor("#3366cc"))
        assert img.save(str(p), "PNG")
        page = _make_page()
        try:
            page.load(str(p))
            page.open_find()
            assert page._find_bar.isHidden()
        finally:
            page.deleteLater()


# ── 树内按文件名筛选 ──


def _scan_dir(d):
    entries = []
    with os.scandir(d) as it:
        for entry in sorted(it, key=lambda e: (not e.is_dir(), e.name.lower())):
            if not scanner_mod._should_show(entry.name, entry.is_dir()):
                continue
            entries.append(scanner_mod._DirEntry(name=entry.name, path=entry.path, is_dir=entry.is_dir()))
    return entries


class _FakeSignal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for s in list(self._slots):
            s(*args)


class _FakeThread:
    def __init__(self):
        self.started = _FakeSignal()
        self.finished = _FakeSignal()

    def start(self):
        self.started.emit()

    def quit(self):
        self.finished.emit()

    def wait(self, ms=0):
        return True

    def deleteLater(self):
        pass


class _FakeScanner:
    def __init__(self, directory=""):
        self._directory = directory
        self.finished = _FakeSignal()
        self.error = _FakeSignal()

    def moveToThread(self, thread):
        pass

    def scan(self):
        self.finished.emit(_scan_dir(self._directory))


class TestTreeSearch:
    def _make_card(self, root, monkeypatch):
        monkeypatch.setattr(cards_mod, "QThread", _FakeThread)
        monkeypatch.setattr(cards_mod, "_TreeScanner", _FakeScanner)
        card = FileTreeCard()
        card._project_root = str(root)
        card._tree_view.project_root = str(root)
        card._watcher.set_root(str(root))
        card._source_model.set_project(str(root), _scan_dir(root))
        return card

    def test_filter_and_expand_and_clear(self, tmp_path, monkeypatch):
        root = tmp_path / "root"
        (root / "src").mkdir(parents=True)
        (root / "app.py").write_text("x", encoding="utf-8")
        (root / "readme.md").write_text("x", encoding="utf-8")
        (root / "src" / "main.py").write_text("x", encoding="utf-8")
        card = self._make_card(root, monkeypatch)
        try:
            card._source_model.populate_children(str(root / "src"), _scan_dir(root / "src"))
            card._open_search()
            assert not card._search_bar.isHidden()
            card._search_edit.setText("main")
            proxy = card._proxy_model
            assert proxy.rowCount(cards_mod.QModelIndex()) == 1
            src_idx = proxy.index(0, 0, cards_mod.QModelIndex())
            assert src_idx.data(cards_mod.FileTreeModel.COL_IS_DIR) is True
            # 已加载的匹配分支自动展开（不触发懒加载）
            assert card._tree_view.isExpanded(src_idx) is True
            # 文件名含点等特殊字符按子串匹配（不按正则）
            card._search_edit.setText("app.py")
            assert proxy.rowCount(cards_mod.QModelIndex()) == 1
            card._close_search()
            assert card._search_bar.isHidden()
            assert proxy.rowCount(cards_mod.QModelIndex()) == 3
        finally:
            card._cleanup_worker()
            card.deleteLater()
            QApplication.processEvents()

    def test_unloaded_dir_hidden_when_not_matched(self, tmp_path, monkeypatch):
        root = tmp_path / "root"
        (root / "empty_dir").mkdir(parents=True)
        (root / "app.py").write_text("x", encoding="utf-8")
        (root / "readme.md").write_text("x", encoding="utf-8")
        card = self._make_card(root, monkeypatch)
        try:
            proxy = card._proxy_model
            card._search_edit.setText("app")
            # 未加载目录名字不匹配 → 不显示（不再乐观放行成空文件夹）
            assert proxy.rowCount(cards_mod.QModelIndex()) == 1
            assert proxy.index(0, 0, cards_mod.QModelIndex()).data() == "app.py"
            # 目录名自身命中时仍显示
            card._search_edit.setText("empty")
            assert proxy.rowCount(cards_mod.QModelIndex()) == 1
            assert proxy.index(0, 0, cards_mod.QModelIndex()).data() == "empty_dir"
            card._close_search()
            assert proxy.rowCount(cards_mod.QModelIndex()) == 3
        finally:
            card._cleanup_worker()
            card.deleteLater()
            QApplication.processEvents()

    def test_unloaded_dir_matches_found_by_full_scan(self, tmp_path, monkeypatch):
        import time

        root = tmp_path / "root"
        (root / "deep" / "sub").mkdir(parents=True)
        (root / "deep2").mkdir()
        (root / "empty_dir").mkdir()
        (root / "deep" / "sub" / "target.py").write_text("x", encoding="utf-8")
        (root / "deep2" / "hidden.py").write_text("x", encoding="utf-8")
        (root / "other.py").write_text("x", encoding="utf-8")
        card = self._make_card(root, monkeypatch)
        try:
            proxy = card._proxy_model
            target = str(root / "deep" / "sub" / "target.py")
            # 搜索前目标在未展开目录里，模型尚未加载
            assert card._source_model.find_node(target) is None
            card._search_edit.setText("target")
            # 即时结果只覆盖已加载节点，此时还没有命中
            assert proxy.rowCount(cards_mod.QModelIndex()) == 0
            # 等整树扫描落地
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                QApplication.processEvents()
                if card._source_model.find_node(target) is not None:
                    break
                time.sleep(0.01)
            QApplication.processEvents()
            assert card._source_model.find_node(target) is not None
            # 只显示命中链 deep → sub → target.py；空目录不显示
            assert proxy.rowCount(cards_mod.QModelIndex()) == 1
            deep_idx = proxy.index(0, 0, cards_mod.QModelIndex())
            assert deep_idx.data() == "deep"
            assert card._tree_view.isExpanded(deep_idx) is True
            sub_idx = proxy.index(0, 0, deep_idx)
            assert sub_idx.isValid() and sub_idx.data() == "sub"
            assert card._tree_view.isExpanded(sub_idx) is True
            file_idx = proxy.index(0, 0, sub_idx)
            assert file_idx.isValid() and file_idx.data() == "target.py"
            assert card._source_model.find_node(str(root / "empty_dir" / "target.py")) is None
            # 索引已缓存：换词后防抖到期直接内存匹配，不再起扫描线程
            assert card._name_index is not None
            hidden = str(root / "deep2" / "hidden.py")
            assert card._source_model.find_node(hidden) is None
            card._search_edit.setText("hidden")
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                QApplication.processEvents()
                if card._source_model.find_node(hidden) is not None:
                    break
                time.sleep(0.01)
            QApplication.processEvents()
            assert card._source_model.find_node(hidden) is not None
            assert card._index_job is None
            card._close_search()
            assert proxy.rowCount(cards_mod.QModelIndex()) > 1
        finally:
            card._cleanup_worker()
            card.deleteLater()
            QApplication.processEvents()

    def test_tree_uses_unified_scrollbar(self, tmp_path, monkeypatch):
        from PyQt5.QtWidgets import QAbstractItemView
        import drifox_zero.sdk as sdk

        root = tmp_path / "root"
        root.mkdir()
        (root / "a.txt").write_text("x", encoding="utf-8")
        monkeypatch.setattr(
            sdk,
            "get_unified_scrollbar_style",
            lambda width=6: f"QScrollBar:vertical {{ width: {width}px; }}",
            raising=False,
        )
        card = self._make_card(root, monkeypatch)
        try:
            card.set_context(
                {
                    "project_root": str(root),
                    "font_family": "Microsoft YaHei",
                    "font_size": 14,
                    "is_dark": True,
                    "colors": {},
                }
            )
            card._apply_latest_theme()
            # 统一滚动条 QSS 注入到树；无 qfw 平滑滚动委托，保留逐像素滚动供吸顶用
            assert "QScrollBar:vertical" in card._scrollbar_qss
            assert card._scrollbar_qss in card._tree_view.styleSheet()
            assert card._tree_view.verticalScrollMode() == QAbstractItemView.ScrollPerPixel
        finally:
            card._cleanup_worker()
            card.deleteLater()
            QApplication.processEvents()


@pytest.mark.parametrize("change", ["same_timestamp", "during_confirm", "switch_page", "write_failure"])
def test_save_only_replaces_reviewed_version(qtbot, tmp_path, monkeypatch, change):
    path = tmp_path / "source.txt"
    path.write_bytes(b"first")
    page = _make_page()
    qtbot.addWidget(page)
    assert page.load(str(path)) and page._enter_edit()
    _edit_view(page, " edit")
    stamp = path.stat().st_mtime_ns
    if change == "write_failure":
        def fail(*args):
            raise OSError("无法提交")

        monkeypatch.setattr(preview_mod.os, "replace", fail)
        expected = b"first"
    else:
        path.write_bytes(b"other")
        expected = b"other"
        updated = stamp if change == "same_timestamp" else stamp + 2_000_000_000
        os.utime(path, ns=(updated, updated))

        def confirm(_):
            if change == "same_timestamp":
                return False
            if change == "switch_page":
                page.load(str(second))
            else:
                path.write_bytes(b"third")
            return True

        second = tmp_path / "second.txt"
        second.write_bytes(b"next")
        if change == "during_confirm":
            expected = b"third"
        page.prompt_overwrite = confirm
    assert not page.save_current()
    assert path.read_bytes() == expected
    if change == "switch_page":
        assert second.read_bytes() == b"next"
    else:
        assert page.has_unsaved_changes()
    if change == "write_failure":
        assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("content", ["a\r\nb\nc\rd", "a\rb\r", "a\u00a0b\u2028c\n", "a\u2029b\n"])
def test_edit_retains_untouched_separators(qtbot, tmp_path, content):
    path = tmp_path / "text.txt"
    path.write_bytes(content.encode())
    page = _make_page()
    qtbot.addWidget(page)
    assert page.load(str(path)) and page._enter_edit()
    for tail in ("!", "?"):
        _edit_view(page, tail)
        content += tail
        assert page.save_current()
        assert path.read_bytes() == content.encode()


def test_lossy_preview_does_not_allow_destructive_save(qtbot, tmp_path):
    path = tmp_path / "invalid.txt"
    path.write_bytes(b"a\xffb")
    page = _make_page()
    qtbot.addWidget(page)
    assert page.load(str(path))
    assert not page._enter_edit()
    assert not page._edit_btn.isEnabled()
    assert path.read_bytes() == b"a\xffb"


def test_atomic_save_preserves_link_and_executable_mode(qtbot, tmp_path):
    import stat

    path = tmp_path / "source.txt"
    path.write_bytes(b"hello")
    path.chmod(0o750)
    mode = stat.S_IMODE(path.stat().st_mode)
    link = tmp_path / "link.txt"
    try:
        link.symlink_to(path)
    except OSError:
        pytest.skip("当前系统不支持创建符号链接")
    page = _make_page()
    qtbot.addWidget(page)
    assert page.load(str(link)) and page._enter_edit()
    _edit_view(page, "!")
    assert page.save_current()
    assert link.is_symlink() and path.read_bytes() == b"hello!"
    assert stat.S_IMODE(path.stat().st_mode) == mode
