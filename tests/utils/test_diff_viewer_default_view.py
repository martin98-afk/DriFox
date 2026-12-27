"""差异报告直接生成审阅布局，保持默认视图、跨文件选择和快照语义。"""

from html import unescape
import re

from plugins.qt_frontend.utils.diff_html import DiffHtmlGenerator

_DIFF = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -1,5 +1,5 @@
 def foo():
-    return 1
+    return 2
 def bar():
     pass
"""


def _assert_view(html: str, visible: str, hidden: str):
    """断言 visible 视图 display 为空（显示）、hidden 视图 display:none（隐藏）。"""
    assert f'data-view="{visible}" style="display:">' in html, f"{visible} 应为默认显示视图，实际 display 非空"
    assert f'data-view="{hidden}" style="display:none">' in html, f"{hidden} 应为隐藏视图，实际 display 非 none"


def test_default_view_is_unified():
    """默认（不传 default_view）进入统一直列：unified 显示、split 隐藏。"""
    html = DiffHtmlGenerator.generate_html_report(_DIFF, "")
    _assert_view(html, "unified", "split")


def test_default_view_unified_explicit():
    """显式 default_view="unified" 与默认一致。"""
    html = DiffHtmlGenerator.generate_html_report(_DIFF, "", default_view="unified")
    _assert_view(html, "unified", "split")


def test_default_view_split_explicit():
    """显式 default_view="split"：split 显示、unified 隐藏。"""
    html = DiffHtmlGenerator.generate_html_report(_DIFF, "", default_view="split")
    _assert_view(html, "split", "unified")


def test_review_layout_is_present_before_any_script_runs():
    html = DiffHtmlGenerator.generate_html_report(_DIFF + _DIFF.replace("a.py", "b.py"))
    head, body = html.split("</head>")
    assert ".path-picker" in head and ".file-menu {display:none" in head
    markup = body.split("<script", 1)[0]
    assert markup.count('class="view-bar"') == 1
    assert '<span class="path-file">a.py</span>' in markup
    assert 'class="pill change-nav"' in markup
    assert "<output>1</output>" in markup
    for legacy in ('class="sidebar"', "sidebar-toggle", "file-hdr", "foldFile(", "autoSidebar", "review-summary"):
        assert legacy not in html
    assert 'id="ld-file-0"' not in html
    assert 'id="ld-file-1"' in html
    assert markup.count('class="diff-unified"') == 1
    assert markup.count('class="diff-split"') == 1


def test_word_highlighting_is_shared_between_layouts(monkeypatch):
    pairs = []

    def highlight(old, new, lexer):
        pairs.append((old, new))
        return "highlight-old", "highlight-new"

    monkeypatch.setattr(DiffHtmlGenerator, "_pyg_word_diff", staticmethod(highlight))
    html = DiffHtmlGenerator.generate_html_report(_DIFF)
    assert pairs == [("    return 1", "    return 2")]
    assert html.count("highlight-old") == html.count("highlight-new") == 2


def test_large_report_defers_rows_and_keeps_requested_layout():
    patch = "--- a/x.py\n+++ b/x.py\n@@ -0,0 +1,2000 @@\n" + "+print(123)\n" * 2000
    html = DiffHtmlGenerator.generate_html_report(patch, default_view="split")
    assert 'id="ld-file-0"' in html
    markup = html.split("<script", 1)[0]
    assert 'class="du-row"' not in markup and 'class="ds-pair add"' not in markup
    assert 'id="btn-split" class="active"' in html


def test_review_anchors_preserve_file_and_hunk_coordinates():
    patch = """diff --git a/new.py b/new.py
new file mode 100644
--- /dev/null
+++ b/new.py
@@ -0,0 +1 @@
+first
diff --git a/data.txt b/data.txt
--- a/data.txt
+++ b/data.txt
@@ -11 +20 @@
--- old
+++ new
@@ -14 +23 @@
-old last
+new last
"""
    files = DiffHtmlGenerator._parse_diff(patch)
    assert [(item["path"], item["additions"], item["deletions"]) for item in files] == [
        ("new.py", 1, 0),
        ("data.txt", 2, 2),
    ]
    html = DiffHtmlGenerator._gen_rows(files[1])["u"]
    for line in (11, 20, 14, 23):
        assert f'<span class="du-num">{line}</span>' in html


def _unified_lines(html):
    # 验证实际显示的首文件内容，包括词级高亮内的文本。
    first = html.split('<div class="diff-split"', 1)[0]
    cells = re.findall(r'<span class="du-code">(.*?)</span></div>', first)
    return [unescape(re.sub("<[^>]+>", "", cell)) for cell in cells]


def test_round_review_compares_first_and_last_snapshot(tmp_path):
    from plugins.qt_frontend.widgets.ui_helpers import generate_multi_file_diff_html
    from tools.eol_guard import write_text_keep_eol

    ops = []
    for index, (old, new) in enumerate([("first", "middle"), ("middle", "final")]):
        before = tmp_path / f"{index}.bak"
        write_text_keep_eol(before, old)
        write_text_keep_eol(before.with_suffix(".after.bak"), new)
        ops.append({"backup_path": str(before), "file_path": "src/target.txt"})
    html = generate_multi_file_diff_html(ops)
    assert html.count('class="file-block" id=') == 1
    assert 'data-tip="src/target.txt"' in html
    assert _unified_lines(html) == ["first", "final"]


def test_session_review_uses_live_file_and_exact_backup(tmp_path):
    from plugins.qt_frontend.widgets.ui_helpers import generate_multi_file_diff_html
    from tools.eol_guard import write_text_keep_eol

    operations = []
    for folder, original in [("one", "before_one"), ("two", "before_two")]:
        directory = tmp_path / folder
        directory.mkdir()
        target = directory / "common.txt"
        backup = directory / "edit.bak"
        write_text_keep_eol(backup, original)
        if folder == "one":
            write_text_keep_eol(target, "on_disk")
        operations.append({"backup_path": str(backup), "file_path": str(target)})
    html = generate_multi_file_diff_html(operations, working_tree=True)
    assert _unified_lines(html) == ["before_one", "on_disk"]
    assert '"-before_two"' in html and '"status":"deleted"' in html


def test_change_counter_matches_multifile_patch_with_blank_lines():
    patch = (
        "--- a/a.txt\r\n+++ b/a.txt\r\n@@ -1,3 +1,3 @@\r\n"
        "--- old\r\n+++ new\r\n\r\n-二\r\n+三\r\n context\r\n"
        "@@ -8 +8 @@\r\n-before\r\n+after\r\n"
        "--- a/b.txt\r\n+++ b/b.txt\r\n@@ -1 +1 @@\r\n-x\r\n+y\r\n"
    )
    first, second = DiffHtmlGenerator._parse_diff(patch)
    assert first["path"] == "a.txt" and second["path"] == "b.txt"
    assert first["additions"] == first["deletions"] == 3
    assert first["lines"][1:4] == ["--- old", "+++ new", ""]
    for light in (False, True):
        for view in ("unified", "split"):
            html = DiffHtmlGenerator.generate_html_report(patch, default_view=view, light=light)
            assert "<output>3</output>" in html


def test_long_single_file_preserves_lines_and_counts_across_patch_boundaries():
    head = ["diff --git a/x.py b/x.py", "new file mode 100644", "--- /dev/null", "+++ b/x.py"]
    body = ["@@ -0,0 +1,300 @@"] + [f"+print({i})" for i in range(300)]
    expected = {"path": "x.py", "status": "added", "additions": 300, "deletions": 0, "lines": body}
    for newline in ("\n", "\r\n"):
        patch = newline.join([*head, *body, ""])
        assert DiffHtmlGenerator._parse_diff(patch) == [expected]
        # 后续纯文本文件头和无正文的 Git 文件头都必须能切换文件。
        for suffix in (
            "--- a/y.txt\n+++ b/y.txt\n@@ -1 +1 @@\n-old\n+new",
            "diff --git a/y.txt b/y.txt\nBinary files a/y.txt and b/y.txt differ",
        ):
            first, second = DiffHtmlGenerator._parse_diff(patch + suffix)
            assert first == expected and second["path"] == "y.txt"


def test_long_patch_keeps_header_like_content_and_zero_counts():
    body = ["@@ -10,1 +10,1 @@", "--- old", "+++ new", "@@ -11,0 +11,256 @@"] + ["+added"] * 256
    patch = "\n".join(["--- a/x", "+++ b/x", *body, "--- a/y", "+++ b/y", "@@ -1 +1 @@", "-old", "+new"])
    first, second = DiffHtmlGenerator._parse_diff(patch)
    assert first["lines"] == body and first["deletions"] == 1 and first["additions"] == 257
    assert second["path"] == "y"
