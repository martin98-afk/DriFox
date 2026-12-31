"""大差异只读取必要的布局边界，跨文件查找仅在访问命中行时构建视图。"""

import pytest

from plugins.qt_frontend.utils.diff_html import DiffHtmlGenerator
from tests.widgets.test_diff_review_actions import review as review


def test_rail_reads_only_change_edges(review):
    load, *_ = review
    patch = "--- a/main.txt\n+++ b/main.txt\n@@ -1,900 +1,1800 @@\n" + "-old\n" * 900 + "+new\n" * 1800
    js = load(DiffHtmlGenerator.generate_html_report(patch))
    for layout, kinds in (("unified", ["del", "add"]), ("split", ["mod", "add"])):
        js(f"tap('#btn-{layout}')")
        reads, spans = js("""(() => {
            const rect = Element.prototype.getBoundingClientRect;
            let reads = 0;
            try {
                Element.prototype.getBoundingClientRect = function() { reads++; return rect.call(this); };
                window.dispatchEvent(new Event('resize'));
            } finally { Element.prototype.getBoundingClientRect = rect; }
            return [reads, Array.from(document.querySelectorAll('.rail button'), el => el.className)];
        })()""")
        assert spans == kinds
        assert reads < 30


def test_search_skips_unvisited_models_and_reveals_folded_matches(review):
    load, *_ = review
    patch = "".join(
        f"--- a/{i}.txt\n+++ b/{i}.txt\n@@ -1,22 +1,22 @@\n-old\n+new\n"
        + " context\n" * 9
        + f" line <{i}>\n"
        + " context\n" * 10
        + "-end\n+last\n"
        for i in range(6)
    )
    js = load(DiffHtmlGenerator.generate_html_report(patch, default_view="split"))
    js("""tap('.more'); tap('.find'); tap('.scope-choice'); tap('.choice-menu button:nth-child(2)');
        window.findText = value => {
            const q = pick('.find-bar input');
            q.value = value;
            q.dispatchEvent(new Event('input'));
            q.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter'}));
        };
        findText('LINE <5>')""")
    assert js("pick('.find-bar output').textContent") == "1/1"
    assert js("pick('#file-5 .hit .ds-side:last-child .ds-code').textContent") == "line <5>"
    assert js("window._dm.filter(f=>f.rows).map(f=>f.path)") == ["0.txt", "5.txt"]
    js("findText('line <'); tap('.back')")
    assert js("pick('.find-bar output').textContent") == "6/6"
    assert js("pick('.path-file').textContent") == "5.txt"
    js("tap('.forward'); tap('#btn-unified')")
    assert js("pick('#file-0 .hit .du-code').textContent") == "line <0>"


def test_find_navigation_applies_pending_input_immediately(review):
    load, *_ = review
    js = load(DiffHtmlGenerator.generate_html_report("--- a/x\n+++ b/x\n@@ -1 +1 @@\n-previous\n+updated\n"))
    result = js("""(() => {
        tap('.more'); tap('.find');
        const q = pick('.find-bar input');
        q.value = 'previous';
        q.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter'}));
        q.value = 'updated';
        q.dispatchEvent(new Event('input'));
        tap('.forward');
        return pick('.hit .du-code')?.textContent;
    })()""")
    assert result == "updated"


def test_revisit_restores_change_and_scroll_without_retaining_old_models(review):
    load, *_ = review
    patch = "".join(
        f"--- a/{i}.py\n+++ b/{i}.py\n@@ -0,0 +1,500 @@\n" + "".join(f"+value = {n}\n" for n in range(500))
        for i in range(6)
    )
    js = load(DiffHtmlGenerator.generate_html_report(patch))
    js("""tap('.change-nav .next'); tap('.more'); tap('.jump');
        const q = pick('.find-bar input');
        q.value = ':320'; q.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter'}));
        tap('.close-find');
        window.goFile = i => tap('[data-target=file-'+i+']')""")
    top = js("pick('.diff-scroll').scrollTop")
    assert top > 7000
    js("goFile(1); goFile(2); goFile(3); goFile(4); goFile(5)")
    assert js("window._dm.filter(f=>f.rows).length") <= 3
    js("goFile(0)")
    assert js("pick('.change-nav output').textContent") == "1/1"
    assert abs(js("pick('.diff-scroll').scrollTop") - top) <= 2
    assert js("Array.from(document.querySelectorAll('#file-0 .du-code')).some(n=>n.textContent==='value = 319')")
    js("tap('#btn-split'); pick('.diff-scroll').scrollTop=0; window.dispatchEvent(new Event('resize'))")
    assert js("pick('#file-0 .current-line .ds-side:last-child .ds-code')?.textContent") == "value = 0"


def test_virtual_review_does_not_accumulate_offscreen_highlights(review):
    load, *_ = review
    patch = "--- a/x.py\n+++ b/x.py\n@@ -1,500 +1,500 @@\n" + "-value = 10\n" * 500 + "+value = 20\n" * 500
    js = load(DiffHtmlGenerator.generate_html_report(patch, default_view="split"))
    js("""tap('.more'); tap('.jump');
        const q = pick('.find-bar input');
        for (let n=1; n<=500; n+=40) {
            q.value = ':'+n;
            q.dispatchEvent(new Event('input'));
            q.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter'}));
        }
        tap('.close-find')""")
    assert js("document.querySelectorAll('.ds-code .w-add').length") > 0
    assert js("Array.from(window._dm[0].newer.values()).filter(c=>c.html).length") < 100


def test_long_single_line_is_not_duplicated_for_both_layouts(review):
    load, *_ = review
    old = "const names = '" + "abc<def>&" * 3000 + "'"
    new = "const names = '" + "</script>" * 3000 + "'"
    patch = f"--- a/x.js\n+++ b/x.js\n@@ -1 +1 @@\n-{old}\n+{new}\n"
    report = DiffHtmlGenerator.generate_html_report(patch, lazy_load=False)
    assert 'id="ld-file-0"' in report
    js = load(report)
    assert js("pick('.du-row[data-type=deleted] .du-code').textContent") == old
    js("tap('#btn-split')")
    assert js("pick('.ds-pair.mod .ds-side:last-child .ds-code').textContent") == new


def test_rail_rescales_after_wrapped_rows_are_mounted(review, qtbot):
    load, view, *_ = review
    view.resize(460, 420)
    patch = "--- a/x.txt\n+++ b/x.txt\n@@ -1,250 +1,250 @@\n"
    patch += "-old\n" * 100 + ("-old " + "word " * 120 + "\n") * 50 + "-old\n" * 100 + "+new\n" * 250
    js = load(DiffHtmlGenerator.generate_html_report(patch))
    js("pick('.diff-scroll').scrollTop = 3000")
    qtbot.waitUntil(lambda: js("pick('.diff-scroll').scrollHeight > 16000"))
    # 第二个改动段尚未挂载，位置在文件尾部 250 行新增代码之前。
    qtbot.waitUntil(
        lambda: js("""(() => {
        const rail = pick('.rail'), scroll = pick('.diff-scroll');
        const end = pick('.diff-unified').getBoundingClientRect().bottom
            - scroll.getBoundingClientRect().top + scroll.scrollTop;
        const expected = (end - 250*25) * rail.clientHeight / scroll.scrollHeight;
        const actual = pick('.rail .add').getBoundingClientRect().top - rail.getBoundingClientRect().top;
        return Math.abs(actual - expected) < 2;
    })()""")
    )


def test_zoom_updates_cached_file_padding(review):
    load, view, *_ = review
    view.resize(800, 445)
    patch = "".join(f"--- /dev/null\n+++ b/{i}.txt\n@@ -0,0 +1,1000 @@\n" + "+x\n" * 1000 for i in range(2))
    js = load(DiffHtmlGenerator.generate_html_report(patch))
    assert js("pick('#file-0 .diff-unified').offsetHeight") == 25000
    js("tap('[data-target=file-1]'); tap('.more'); tap('.zoom button:last-child'); tap('[data-target=file-0]')")
    assert js("pick('#file-0 .diff-unified').offsetHeight") == 26000


@pytest.mark.parametrize("light,number", [(True, "rgb(5, 80, 174)"), (False, "rgb(189, 147, 249)")])
def test_dynamic_tokens_preserve_text_and_theme(review, light, number):
    load, *_ = review
    code = "return find('x<&>', 42) # 四十二"
    patch = "--- /dev/null\n+++ b/test.py\n@@ -0,0 +1,100 @@\n" + f"+{code}\n" * 100
    js = load(DiffHtmlGenerator.generate_html_report(patch, light=light))
    assert js("pick('.du-code').textContent") == code
    assert js("getComputedStyle(pick('.du-code .hl-number')).color") == number
