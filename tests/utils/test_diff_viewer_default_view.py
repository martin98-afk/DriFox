# -*- coding: utf-8 -*-
"""回归测试：diff_viewer 默认进入统一直列（unified）视图。

根因
----
`generate_html_report(default_view="unified")` 默认参数已是 unified，但
预加载文件块由 Python 端 `_file_block` 直接渲染，unified 写死
`display:none`、split 恒显示；而 `applyView` 只在 JS 懒加载路径
（loadFile）调用 → 预加载块从未被纠正 → 默认进去显示并排（split），
需手动切到统一直列。

修复
----
- `_file_block` 按 default_view 控制 unified/split 初始 display（静态正确）
- 初始化 JS 对所有 .file-block 兜底 applyView
- 懒加载 `genBlock` 按 window._cv 控制首帧 display（防闪帧）

测试说明
-------
生成 HTML 后断言字符串（无需真实 WebEngine 渲染）。
"""

from app.utils.diff_html import DiffHtmlGenerator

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


def test_js_initial_apply_view_bootstrap():
    """初始化 JS 必须对所有 .file-block 兜底 applyView（覆盖预加载块）。"""
    html = DiffHtmlGenerator.generate_html_report(_DIFF, "")
    assert "querySelectorAll('.file-block').forEach(function(b){applyView(b);})" in html, (
        "初始化必须对预加载块兜底应用默认视图"
    )


def test_js_gen_block_uses_current_view():
    """懒加载 genBlock 首帧 display 按 window._cv 控制（防闪帧）。"""
    html = DiffHtmlGenerator.generate_html_report(_DIFF, "")
    assert "window._cv==='unified'?'':'none'" in html, "genBlock 首帧 display 必须按当前视图控制"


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


def test_round_review_compares_first_and_last_snapshot(tmp_path):
    from app.widgets.ui_helpers import generate_multi_file_diff_html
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
    import json
    import re

    data = re.search(r'id="ld-file-0">([^<]+)</script>', html)
    assert data
    lines = json.loads(data[1])
    assert lines[1:] == ["-first", "+final"]


def test_session_review_uses_live_file_and_exact_backup(tmp_path):
    from app.widgets.ui_helpers import generate_multi_file_diff_html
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
    assert '"-before_one","+on_disk"' in html
    assert '"-before_two"' in html and '"status":"deleted"' in html
