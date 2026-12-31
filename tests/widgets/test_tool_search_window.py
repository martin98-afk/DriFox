"""工具日志的原文定位、连续跳转和视图复用。"""

from types import SimpleNamespace
from typing import Any

import pytest

from plugins.qt_frontend.widgets import message_search as search
from tests.widgets.test_message_search import search_page  # noqa: F401


@pytest.mark.parametrize(
    ("text", "query", "matches"),
    [
        ("🦊 Straße STRASSE", "strasse", ["Straße", "STRASSE"]),
        ("🐾ßsS", "SS", ["ß", "sS"]),
        ("ßsa", "s", ["ß", "ß", "s"]),
        ("İıIİ", "i\u0307", ["İ", "İ"]),
        ("🦊 aaAAaaA", "Aaa", ["aaA", "Aaa"]),
    ],
)
def test_tool_excerpt_matches_count_across_expanding_casefold(monkeypatch, text, query, matches):
    for size in range(1, len(text) + 1):
        monkeypatch.setattr(search, "_FOLD_CHARS", size)
        assert search.count_query_matches(text, query) == len(matches)
        for i, hit in enumerate(matches):
            excerpt = search._tool_match_excerpt(text, query, i)
            assert excerpt is not None
            before, selected, after = excerpt
            assert selected == hit and before + selected + after == text
        assert search._tool_match_excerpt(text, query, len(matches)) is None


@pytest.fixture
def folds(monkeypatch):
    sizes = []
    original = search._fold_block

    def observe(text, left, size):
        sizes.append(size)
        return original(text, left, size)

    monkeypatch.setattr(search, "_fold_block", observe)
    return sizes


def test_tool_navigation_reuses_one_block_and_drops_stale_text(monkeypatch, folds):
    monkeypatch.setattr(search, "_FOLD_CHARS", 512)
    viewer = SimpleNamespace()
    text = "🦊 LoG 1\n" * 10000
    script = search.search_highlight_script
    assert '"LoG"' in script("log", 9999, "job", text, owner=viewer)
    assert len(folds) > 2
    folds.clear()
    assert '"LoG"' in script("log", 9998, "job", text, owner=viewer)
    assert not folds
    assert '"LoG"' in script("log", 1700, "job", text, owner=viewer)
    assert folds
    assert '"LOG"' in script("log", 1700, "job", text.upper(), owner=viewer)
    assert '"1"' in script("1", 1700, "job", text, owner=viewer)
    assert script("absent", 1, "job", text, owner=viewer).endswith('1, "job", null)')
    assert getattr(viewer, "_search_tool_window", None) is None
    for args in [("log", -1, "job", text), ("", -1), ("log", 0)]:
        script("log", 9000, "job", text, owner=viewer)
        assert getattr(viewer, "_search_tool_window", None) is not None
        script(*args, owner=viewer)
        assert getattr(viewer, "_search_tool_window", None) is None


def test_tool_search_can_run_on_non_caching_owner():
    class View:
        __slots__ = ()

    assert '"LoG"' in search.search_highlight_script("log", 0, "job", "LoG", owner=View())


def test_unsupported_web_casefold_uses_exact_tool_text(search_page):  # noqa: F811
    from plugins.qt_frontend.widgets.message_card import MessageCard

    load, js = search_page
    text = "Straße 第一 STRASSE 第二 STRASSE 第三"
    view = load(f'<div class="tool-block" data-tool-call-id="job"><pre>{text}</pre></div>')
    original = js("document.body.innerHTML")
    card: Any = SimpleNamespace(role="assistant", viewer=view)

    def jump(i):
        MessageCard.apply_search_highlight(
            card, "strasse", scroll=True, occurrence_index=i, tool_call_id="job", tool_text=text
        )
        return js("document.querySelector('[data-dfx-find-active]').textContent")

    assert jump(0) == "Straße"
    window = view._search_tool_window
    assert jump(1) == "STRASSE" and view._search_tool_window is window
    assert js("document.querySelector('[data-dfx-find-active]').nextSibling.textContent.startsWith(' 第二')")
    assert jump(2) == "STRASSE"
    assert js("document.querySelector('[data-dfx-find-active]').nextSibling.textContent.startsWith(' 第三')")
    assert jump(0) == "Straße"
    MessageCard.apply_search_highlight(card, "")
    assert getattr(view, "_search_tool_window", None) is None
    assert js("document.body.innerHTML") == original


@pytest.mark.parametrize("change", ["batch", "batches", "replace"])
def test_resume_after_current_message_disappears_or_moves(monkeypatch, change):
    monkeypatch.setattr(search, "_SEARCH_BLOCK_CHARS", 8)
    ticks = iter(range(1000))
    monkeypatch.setattr(search, "time", SimpleNamespace(perf_counter=lambda: next(ticks) / 1000))
    index = search.MessageSearchIndex("log")
    index.add_batch(0, [{"content": "log"}])
    batch = [{"content": "LoG " * 100}]
    batches = [[{"content": "LOG"}], batch]
    work = index.scan(batches, start=1)
    assert 0 < next(work) < 1
    if change == "batches":
        batches.clear()
    elif change == "batch":
        batch.clear()
    else:
        batch[0] = {"content": "log log"}
    list(work)
    expected = [(0, 0, 0)]
    if change != "batches":
        expected.append((1, 0, 0))
    if change == "replace":
        expected.extend([(2, 0, 0), (2, 0, 1)])
    assert list(index) == expected


def test_query_count_never_folds_entire_long_log(folds):
    text = "🦊 StraßE " * 20000
    assert search.count_query_matches(text, "STRASSE") == 20000
    assert len(folds) > 2 and max(folds) <= search._FOLD_CHARS
    folds.clear()
    assert len(search.collect_message_search_hits([[{"content": text}]], "STRASSE")) == 20000
    assert len(folds) > 2 and max(folds) <= search._FOLD_CHARS


def test_sparse_tool_find_resumes_across_distant_blocks(monkeypatch, folds):
    monkeypatch.setattr(search, "_FOLD_CHARS", 32)
    viewer = SimpleNamespace()
    text = ("记录🦊 " * 120 + "Fox ") * 20
    for i in [3, 10, 9, 0, 15, 2, 19, 5]:
        excerpt = search._tool_match_excerpt(text, "fox", i, state=vars(viewer))
        assert excerpt and excerpt[1] == "Fox"
    # 每段最多一次正向扫描，回看仅重新折叠包含目标的分段。
    assert len(folds) <= (len(text) + 31) // 32 + 4


def test_recycled_viewer_does_not_retain_old_search_source(qtbot, monkeypatch):
    from weakref import ref

    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    from plugins.qt_frontend.widgets import message_card
    from plugins.qt_frontend.widgets.webview_pool import WebViewPool

    class Log(str):
        pass

    container = QWidget()
    qtbot.addWidget(container)
    viewer = QWidget(container)
    layout = QVBoxLayout(container)
    layout.addWidget(viewer)
    monkeypatch.setattr(message_card, "CodeWebViewer", QWidget)
    monkeypatch.setattr(message_card, "chat_servo_owner", lambda _: None)
    monkeypatch.setattr(WebViewPool.get_instance(), "release", lambda *args, **kwargs: True)
    card: Any = SimpleNamespace(
        viewer=viewer, _streaming=False, _viewer_layout=layout, _disconnect_viewer_signals=lambda: None
    )
    text = Log("LoG " * 10000)
    source = ref(text)
    search.search_highlight_script("log", 9000, "job", text, owner=viewer)
    del text
    assert source() is not None
    assert message_card.MessageCard.detach_viewer(card)
    assert source() is None


def test_truncated_tool_reuses_excerpt_until_it_can_select_real_body(search_page):  # noqa: F811
    load, js = search_page
    load('<p>LoG 外部</p><div class="tool-block" data-tool-call-id="job"><pre>LoG 开头</pre></div>')
    text = "LoG 开头\nLoG 中间\nLoG 结尾"
    script = search.search_highlight_script
    assert js(script("log", 2, "job", text)) is not None
    js("window.line=document.querySelector('.dfx-find-excerpt');window.other=document.querySelector('p mark')")
    assert js(script("log", 1, "job", text)) is not None
    assert js("line.isConnected && other.isConnected")
    assert js("line.querySelector('mark').nextSibling.textContent.startsWith(' 中间')")
    assert js(script("log", 0, "job", text)) is not None
    assert js("!line.isConnected && !!document.querySelector('pre [data-dfx-find-active]')")
    js(script("log", 2, "job", text))
    # 在同一个 JS 任务内回填真实正文，MutationObserver 还没有派发通知。
    js("document.querySelector('pre').append(' LoG 中间 LoG 结尾');" + script("log", 2, "job", text))
    assert js("!document.querySelector('.dfx-find-excerpt') && !!document.querySelector('pre [data-dfx-find-active]')")
    js(script("", -1))
    assert js("document.querySelector('pre').textContent") == "LoG 开头 LoG 中间 LoG 结尾"


def test_tool_excerpt_rebuilds_when_passive_highlight_window_changes(search_page):  # noqa: F811
    load, js = search_page
    load('<p>LoG 外部</p><div class="tool-block" data-tool-call-id="job"></div>')
    text = "LoG " * 160
    for i, count in [(159, 0), (150, 0), (0, 1), (159, 0)]:
        assert js(search.search_highlight_script("log", i, "job", text)) is not None
        assert js("document.querySelectorAll('p mark').length") == count
        assert js("document.querySelectorAll('[data-dfx-find-active]').length") == 1


def test_tool_excerpt_invalidates_when_hidden_reasoning_becomes_output(search_page):  # noqa: F811
    load, js = search_page
    load('<div class="tool-block" data-tool-call-id="job"><p data-block-kind="reasoning">LoG</p></div>')
    locate = search.search_highlight_script("log", 0, "job", "LoG")
    js(locate)
    assert js("!!document.querySelector('.dfx-find-excerpt')")
    js("document.querySelector('p').setAttribute('data-block-kind','answer');" + locate)
    assert js("!document.querySelector('.dfx-find-excerpt') && !!document.querySelector('p [data-dfx-find-active]')")


@pytest.mark.parametrize(("text", "query"), [("Straße LoG", "log"), ("K k k", "k"), ("ſ s s", "s")])
def test_web_tool_prefers_correct_visible_match_over_excerpt(search_page, text, query):  # noqa: F811
    load, js = search_page
    load(f'<div class="tool-block" data-tool-call-id="job"><pre>{text}</pre></div>')
    for i, original in enumerate(text.split()[1:] if query == "log" else text.split()):
        js(search.search_highlight_script(query, i, "job", text))
        assert js("document.querySelector('pre [data-dfx-find-active]')?.textContent") == original
        assert js("!document.querySelector('.dfx-find-excerpt')")
