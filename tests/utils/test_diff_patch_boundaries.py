"""Git 模式行和与文件头相似的补丁正文都应保留。"""

import pytest

from plugins.qt_frontend.utils.diff_html import DiffHtmlGenerator, DiffHunkMerger


@pytest.mark.parametrize("operation", ["rename", "copy"])
def test_path_only_change_keeps_its_file_and_following_patch(operation):
    patch = f"""diff --git a/old file b/new file
similarity index 100%
{operation} from old file
{operation} to new file
diff --git a/other b/other
--- a/other
+++ b/other
@@ -1 +1 @@
-before
+after
"""
    first, following = DiffHtmlGenerator._parse_diff(patch)
    assert first["path"] == "new file"
    assert first["lines"] == [f"{operation} from old file", f"{operation} to new file"]
    assert first["additions"] == first["deletions"] == 0
    assert following["path"] == "other" and following["additions"] == following["deletions"] == 1


@pytest.mark.parametrize("body", [["--- text", "+++ text"], ["-old", r"\ No newline at end of file", "+new"]])
def test_hunk_merger_counts_signed_content_and_skips_newline_metadata(body):
    head = ["--- a/x", "+++ b/x"]
    tail = ["@@ -50 +50 @@", "-old", "+new"]
    patch = [*head, "@@ -10 +10 @@", *body, "@@ -13 +13 @@", " end", *tail]
    assert DiffHunkMerger.merge_file_hunks(patch) == [*head, "@@ -10,2 +10,2 @@", *body, " end", *tail]


def test_preloaded_pairs_do_not_cross_context(monkeypatch):
    calls = []

    def compare(old, new, lexer):
        calls.append((old, new))
        return f"left-{old}", f"right-{new}"

    monkeypatch.setattr(DiffHtmlGenerator, "_pyg_word_diff", staticmethod(compare))
    rows = DiffHtmlGenerator._gen_rows({"path": "x.txt", "lines": ["-a", "-b", "+c", " ctx", "-d", "+e", "+f"]})
    assert calls == [("a", "c"), ("d", "e")]
    assert rows["u"].index("left-a") < rows["u"].index(">b<") < rows["u"].index("right-c")
    assert rows["s"].count('data-type="modified"') == 2
    assert rows["s"].count('data-type="added"') == rows["s"].count('data-type="deleted"') == 1
    assert rows["s"].count("right-e") == rows["u"].count("right-e") == 1
