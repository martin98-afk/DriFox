# -*- coding: utf-8 -*-
"""file-tree 差异视图：unified diff 解析 + 预览页跳行/差异态回归

覆盖三层：
1. ``diffview.parse_unified_diff`` / ``diff_for_path``（纯 stdlib，无 Qt）
2. ``_CodeView`` 的差异态切换、变更行底色与跳行（离屏 Qt）
3. ``FileTreeCard.preview_path(path, meta)`` 端到端投递（差异 → 跳到首个变更行）
"""

import difflib
import importlib.util
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_FT_DIR = os.path.join(_REPO_ROOT, "plugins", "file-tree")


def _load_diffview():
    """按文件路径加载 diffview（纯 stdlib，不触发 ui 包的 Qt 导入链）"""
    spec = importlib.util.spec_from_file_location(
        "ft_diffview_under_test", os.path.join(_FT_DIR, "ui", "diffview.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


dv = _load_diffview()


def _make_diff(old: str, new: str, path: str = "x.py") -> str:
    return "\n".join(
        difflib.unified_diff(old.splitlines(), new.splitlines(), fromfile=path, tofile=path, lineterm="")
    )


# ── 1. 解析层 ──────────────────────────────────────────────


class TestParseUnifiedDiff:
    def test_line_numbers_and_kinds(self):
        old = "a\nb\nc\nd\ne\n"
        new = "a\nB\nc\nX\nY\ne\n"
        model = dv.parse_unified_diff(_make_diff(old, new))
        kinds = [(ln.kind, ln.old_no, ln.new_no, ln.text) for ln in model.lines if ln.kind != dv.KIND_HUNK]
        assert kinds == [
            (" ", 1, 1, "a"),
            ("-", 2, None, "b"),
            ("+", None, 2, "B"),
            (" ", 3, 3, "c"),
            ("-", 4, None, "d"),
            ("+", None, 4, "X"),
            ("+", None, 5, "Y"),
            (" ", 5, 6, "e"),
        ]
        assert (model.added, model.deleted) == (3, 2)

    def test_changed_lines_in_new_file_coords(self):
        old = "a\nb\nc\n"
        new = "a\nB\nc\n"
        model = dv.parse_unified_diff(_make_diff(old, new))
        # b→B 落在新文件第 2 行
        assert model.changed_lines() == {2}
        assert model.first_changed_line() == 2

    def test_pure_deletion_anchors_on_next_line(self):
        """纯删除行在新文件里不存在：标记它压住的那一行"""
        old = "a\nb\nc\n"
        new = "a\nc\n"
        model = dv.parse_unified_diff(_make_diff(old, new))
        assert model.deleted == 1
        assert model.changed_lines() == {2}, "删除的 b 压住新文件第 2 行（c）"
        assert dv.changed_line_map_from_model(model) == {2: "del"}

    def test_no_newline_marker_ignored(self):
        text = "@@ -1,1 +1,1 @@\n-a\n\\ No newline at end of file\n+b\n"
        model = dv.parse_unified_diff(text)
        assert [(ln.kind, ln.text) for ln in model.lines if ln.kind != dv.KIND_HUNK] == [
            ("-", "a"),
            ("+", "b"),
        ]

    def test_garbage_and_empty_yield_empty_model(self):
        for bad in ("", "   ", "没有 hunk 头的普通文本", "--- a/x\n+++ b/x\n"):
            model = dv.parse_unified_diff(bad)
            assert not model, f"非法输入应得空模型: {bad!r}"
            assert model.first_changed_line() == 0

    def test_single_line_hunk_header_without_count(self):
        """``@@ -1 +1 @@``（省略计数，difflib/git 都会这么写）按长度 1 处理"""
        model = dv.parse_unified_diff("@@ -1 +1 @@\n-a\n+b\n")
        assert [(ln.kind, ln.new_no) for ln in model.lines if ln.kind != dv.KIND_HUNK] == [
            ("-", None),
            ("+", 1),
        ]

    def test_multi_file_diff_picks_matching_section(self):
        multi = (
            "--- a/x.py\n+++ b/x.py\n@@ -1,2 +1,2 @@\n-a\n+b\n c\n"
            "--- a/y.py\n+++ b/y.py\n@@ -1 +1 @@\n-p\n+q\n"
        )
        got_x = dv.diff_for_path(multi, "/tmp/deep/x.py")
        got_y = dv.diff_for_path(multi, "/tmp/deep/y.py")
        assert [ln.text for ln in got_x.lines if ln.kind == dv.KIND_ADD] == ["b"]
        assert [ln.text for ln in got_y.lines if ln.kind == dv.KIND_ADD] == ["q"]
        assert not dv.diff_for_path(multi, "/tmp/z.py"), "不匹配的文件应得空模型"


class TestTextTruncation:
    """显示行数上限（20000）与截断提示"""

    def test_limit_is_20000_lines(self):
        TEXT_MAX_LINES = importlib.import_module("plugins.file-tree.ui.preview").TEXT_MAX_LINES

        assert TEXT_MAX_LINES == 20000, "放宽到 20000 行：视图实测扛得住（1 万行 33ms）"

    def test_line_truncation_reports_total(self, tmp_path):
        read_text = importlib.import_module("plugins.file-tree.ui.preview").read_text

        p = tmp_path / "lines_only.py"
        # 25000 行 × ~20 字节 ≈ 488KB：只超行数、字节未超 1MB → 提示带总行数
        p.write_text("".join(f"line{i:06d}_abcdefgh\n" for i in range(25000)), encoding="utf-8")
        text, hint = read_text(str(p))
        assert text.count("\n") + 1 == 20000
        assert "共 25000 行" in hint

    def test_byte_truncation_omits_total(self, tmp_path):
        """字节超限时不给总行数：len(lines) 只是前 1MB 的口径，报出去会误导"""
        read_text = importlib.import_module("plugins.file-tree.ui.preview").read_text

        p = tmp_path / "big.py"
        p.write_text("".join(f"{'x' * 40}{i}\n" for i in range(100000)), encoding="utf-8")
        text, hint = read_text(str(p))
        assert text.count("\n") + 1 <= 20000
        assert "共" not in hint
        assert "MB" in hint

    def test_small_file_has_no_hint(self, tmp_path):
        read_text = importlib.import_module("plugins.file-tree.ui.preview").read_text

        p = tmp_path / "small.py"
        p.write_text("print(1)\n" * 100, encoding="utf-8")
        text, hint = read_text(str(p))
        assert hint == ""
        assert len(text.splitlines()) == 100

    def test_jump_beyond_limit_is_clamped_not_silent(self, qapp, tmp_path):
        """超上限的文件跳到界外行：钳到末行（原来 2000 行上限下会静默落在 2000）"""
        FilePreviewPage = importlib.import_module("plugins.file-tree.ui.preview").FilePreviewPage

        p = tmp_path / "x.py"
        p.write_text("".join(f"line{i}\n" for i in range(1, 21)), encoding="utf-8")
        page = FilePreviewPage()
        page.resize(500, 300)
        page.show()
        try:
            page.load(str(p))
            last = page._code_view.document().lastBlock().blockNumber() + 1
            page.jump_to_line(9999)
            assert page._code_view.textCursor().blockNumber() + 1 == last
        finally:
            page.deleteLater()


# ── 2. 视图层 ──────────────────────────────────────────────


@pytest.fixture()
def code_view(qapp):
    _CodeView = importlib.import_module("plugins.file-tree.ui.preview")._CodeView

    view = _CodeView()
    view.resize(600, 400)
    view.show()
    yield view
    view.deleteLater()


class TestCodeViewDiffMode:
    def test_marks_change_lines_in_source_view(self, code_view):
        code_view.set_source("x.py", "a\nb\nc\nd\n")
        model = dv.parse_unified_diff(_make_diff("a\nb\nc\nd\n", "a\nB\nc\nd\n"))
        code_view.set_diff(model)
        assert code_view.has_diff() is True
        assert code_view.diff_mode() is False, "挂差异不自动切视图"
        assert code_view._line_marks == {2: "add"}

    def test_switch_to_diff_view_and_back(self, code_view):
        code_view.set_source("x.py", "a\nb\nc\nd\n")
        code_view.set_diff(dv.parse_unified_diff(_make_diff("a\nb\nc\nd\n", "a\nB\nc\nd\n")))
        assert code_view.show_diff() is True
        assert code_view.diff_mode() is True
        # 差异视图按模型行摆：hunk 头 + 5 行内容（a / -b / +B / c / d）
        assert code_view.blockCount() == 6
        assert code_view._diff_new_numbers == [0, 1, 0, 2, 3, 4]
        code_view.show_source()
        assert code_view.diff_mode() is False
        assert code_view.toPlainText() == "a\nb\nc\nd\n", "回源码视图展示原文（差异只做底色）"

    def test_show_diff_without_model_returns_false(self, code_view):
        code_view.set_source("x.py", "a\n")
        assert code_view.show_diff() is False
        assert code_view.diff_mode() is False

    def test_clearing_diff_drops_marks_and_returns_to_source(self, code_view):
        code_view.set_source("x.py", "a\nb\n")
        code_view.set_diff(dv.parse_unified_diff(_make_diff("a\nb\n", "a\nB\n")))
        code_view.show_diff()
        code_view.set_diff(None)
        assert code_view.has_diff() is False
        assert code_view.diff_mode() is False, "清掉差异必须回落源码视图"
        assert code_view._line_marks == {}

    def test_jump_to_line_in_source_and_diff_view(self, code_view):
        code_view.set_source("x.py", "\n".join(f"line{i}" for i in range(1, 21)))
        code_view.jump_to_line(12)
        assert code_view.textCursor().blockNumber() + 1 == 12
        code_view.set_diff(dv.parse_unified_diff(_make_diff("\n".join(f"line{i}" for i in range(1, 21)),
                                                         "\n".join(("CHANGED" if i == 12 else f"line{i}")
                                                                   for i in range(1, 21)))))
        code_view.show_diff()
        code_view.jump_to_line(12)
        block = code_view.textCursor().blockNumber()
        assert code_view._diff_new_numbers[block] == 12, "差异视图按新文件行号定位"

    def test_jump_to_line_out_of_range_is_clamped(self, code_view):
        code_view.set_source("x.py", "a\nb\nc\n")
        last = code_view.document().lastBlock().blockNumber() + 1
        code_view.jump_to_line(999)
        assert code_view.textCursor().blockNumber() + 1 == last, "越界钳到末块（末尾换行会多一个空块）"
        code_view.jump_to_line(0)  # 非法行号：不动
        assert code_view.textCursor().blockNumber() + 1 == last

    def test_set_source_resets_diff_mode(self, code_view):
        code_view.set_source("x.py", "a\nb\n")
        code_view.set_diff(dv.parse_unified_diff(_make_diff("a\nb\n", "a\nB\n")))
        code_view.show_diff()
        code_view.set_source("y.py", "other\n")  # 换文件
        assert code_view.diff_mode() is False, "新文件一律回源码态"

    def test_marks_survive_set_source_reload(self, code_view):
        """同文件重读（外部修改后 reload）不该把已挂的变更底色弄丢"""
        code_view.set_source("x.py", "a\nb\n")
        code_view.set_diff(dv.parse_unified_diff(_make_diff("a\nb\n", "a\nB\n")))
        code_view.set_source("x.py", "a\nB\n")  # reload 同一路径
        assert code_view._line_marks == {2: "add"}
        assert code_view._applied_blocks == {1}, "只给变更行上色，不逐块全量设"


# ── 3. 页面 / 卡片端到端 ──────────────────────────────────


@pytest.fixture()
def preview_page(qapp):
    FilePreviewPage = importlib.import_module("plugins.file-tree.ui.preview").FilePreviewPage

    page = FilePreviewPage()
    page.resize(600, 400)
    page.show()
    yield page
    page.deleteLater()


class TestPreviewPageDiff:
    def test_show_diff_jumps_to_first_change(self, preview_page, tmp_path):
        p = tmp_path / "x.py"
        old = "\n".join(f"line{i}" for i in range(1, 21))
        new = "\n".join(("CHANGED" if i == 12 else f"line{i}") for i in range(1, 21))
        p.write_text(new + "\n", encoding="utf-8")
        assert preview_page.load(str(p)) is True

        assert preview_page.show_diff(_make_diff(old, new)) is True
        assert preview_page.has_diff() is True
        assert preview_page._diff_btn.isVisible() or preview_page._diff_btn.isHidden() is False
        assert preview_page._code_view.textCursor().blockNumber() + 1 == 12

    def test_toggle_button_switches_views(self, preview_page, tmp_path):
        p = tmp_path / "x.py"
        p.write_text("a\nB\nc\n", encoding="utf-8")
        preview_page.load(str(p))
        preview_page.show_diff(_make_diff("a\nb\nc\n", "a\nB\nc\n"))
        preview_page._on_toggle_diff()
        assert preview_page._code_view.diff_mode() is True
        preview_page._on_toggle_diff()
        assert preview_page._code_view.diff_mode() is False

    def test_load_new_file_drops_previous_diff(self, preview_page, tmp_path):
        p1 = tmp_path / "x.py"
        p1.write_text("a\nB\n", encoding="utf-8")
        preview_page.load(str(p1))
        preview_page.show_diff(_make_diff("a\nb\n", "a\nB\n"))
        assert preview_page.has_diff() is True
        p2 = tmp_path / "y.py"
        p2.write_text("other\n", encoding="utf-8")
        preview_page.load(str(p2))
        assert preview_page.has_diff() is False, "换文件后旧差异必须作废"
        assert preview_page._diff_btn.isVisible() is False

    def test_image_file_rejects_diff(self, preview_page, tmp_path):
        assert preview_page.show_diff("@@ -1 +1 @@\n-a\n+b\n") is False, "非文本视图不接差异"
        assert preview_page.jump_to_line(3) is False

    def test_jump_to_line_on_plain_text(self, preview_page, tmp_path):
        p = tmp_path / "x.py"
        p.write_text("\n".join(f"line{i}" for i in range(1, 31)) + "\n", encoding="utf-8")
        preview_page.load(str(p))
        assert preview_page.jump_to_line(25) is True
        assert preview_page._code_view.textCursor().blockNumber() + 1 == 25


class TestCardPreviewMeta:
    def test_preview_path_applies_diff(self, qapp, tmp_path):
        FileTreeCard = importlib.import_module("plugins.file-tree.ui.cards").FileTreeCard

        root = str(tmp_path)
        p = os.path.join(root, "x.py")
        old = "\n".join(f"line{i}" for i in range(1, 21))
        new = "\n".join(("CHANGED" if i == 12 else f"line{i}") for i in range(1, 21))
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(new + "\n")
        card = FileTreeCard(
            context={"project_root": root, "backend": object(), "is_dark": True,
                     "colors": {}, "font_family": "Helvetica", "font_size": 13}
        )
        card.resize(500, 400)
        card.show()
        try:
            assert card.preview_path(p, {"tool_call_id": "c1", "diff": _make_diff(old, new)}) is True
            assert card._preview_page.has_diff() is True
            assert card._preview_page._code_view.textCursor().blockNumber() + 1 == 12
            # 不带 meta：普通预览，无差异
            assert card.preview_path(p) is True
            assert card._preview_page.has_diff() is False
        finally:
            card.deleteLater()

    def test_preview_path_rejects_missing_or_unsupported(self, qapp, tmp_path):
        FileTreeCard = importlib.import_module("plugins.file-tree.ui.cards").FileTreeCard

        root = str(tmp_path)
        card = FileTreeCard(
            context={"project_root": root, "backend": object(), "is_dark": True,
                     "colors": {}, "font_family": "Helvetica", "font_size": 13}
        )
        card.resize(400, 300)
        card.show()
        try:
            assert card.preview_path(os.path.join(root, "nope.py")) is False
            binary = os.path.join(root, "a.bin")
            with open(binary, "wb") as fh:
                fh.write(b"\x00\x01\x02")
            assert card.preview_path(binary) is False
            assert card.preview_path("") is False
        finally:
            card.deleteLater()
