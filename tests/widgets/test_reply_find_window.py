"""真实 Servo 回复的局部搜索、高亮清理与工具边界。"""

from plugins.qt_frontend.widgets.message_search import search_highlight_script
from tests.widgets.test_message_search import search_page  # noqa: F401


def test_dense_prefix_does_not_scan_unrelated_tool_or_tail(search_page):  # noqa: F811
    load, js = search_page
    html = (
        "<p>" + "开头 <b>结果</b> " * 4000 + "</p>"
        '<div class="tool-block"><div class="result-row"><i>结果</i></div></div>'
    )
    load(html)
    js("""
        window.reads = 0;
        window.scans = 0;
        const walk = document.createTreeWalker.bind(document);
        document.createTreeWalker = (...args) => {
            const w = walk(...args);
            return {nextNode(){ window.reads++; return w.nextNode(); }};
        };
        const scan = document.body.querySelectorAll.bind(document.body);
        document.body.querySelectorAll = selector => { window.scans++; return scan(selector) };
    """)
    assert js(search_highlight_script("结果", 0)) is not None
    assert js("document.querySelectorAll('[data-dfx-find-whole]').length") == 256
    js(search_highlight_script("", -1))
    assert js("window.reads") <= 1024
    assert js("window.scans") == 0
    assert js("document.body.innerHTML") == html
    assert js(search_highlight_script("结果", 0, 0)) is not None
    assert js("!!document.querySelector('.result-row [data-dfx-find-active]')")
    js(search_highlight_script("", -1))
    assert js("document.body.innerHTML") == html


def test_clearing_split_marks_is_local_and_preserves_links(search_page):  # noqa: F811
    load, js = search_page
    html = '<p>第一<a href="#x">条</a>，第二条</p><p aria-hidden="true">第一条</p>'
    load(html)
    js("window.original = document.querySelector('a')")
    assert js(search_highlight_script("一条", 0)) is not None
    assert js("document.querySelectorAll('[data-dfx-find-active]').length") == 2
    js(search_highlight_script("", -1))
    assert js("original === document.querySelector('a') && original.childNodes.length === 1")
    assert js("document.body.innerHTML") == html


def test_viewer_installs_highlight_rules_before_first_search(qapp):
    from tests.widgets.test_tool_block_open_path import TestSkeletonWiring

    html = TestSkeletonWiring._skeleton_html()
    head = html.partition("</head>")[0]
    assert head.count('id="dfx-find-colors"') == 1
    assert "[data-dfx-find-whole][data-dfx-find-active]" in head
