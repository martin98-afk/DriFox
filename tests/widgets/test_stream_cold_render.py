"""首条 Markdown 和代码流式更新不扫描包目录，不在界面线程等词法分析器。"""

from unittest.mock import Mock

import pytest
from markdown import Markdown, util
from pygments.formatters import HtmlFormatter

from plugins.qt_frontend.widgets import card_render_core as core
from plugins.qt_frontend.widgets.card_markdown import new_card_markdown
from tests.widgets.test_v2_stream_reveal_slice import _all_js, _make_viewer


def test_card_markdown_uses_fixed_extensions_without_package_discovery(monkeypatch):
    source = "首行\n第二行\n\n```python\nx < y\n```\n\n|列|值|\n|---|---|\n|A|2|"
    expected = Markdown(extensions=["fenced_code", "nl2br", "tables"], output_format="html").convert(source)
    lookup = Mock(side_effect=AssertionError("不应枚举已安装扩展"))
    monkeypatch.setattr(util, "get_installed_extensions", lookup)
    for _ in range(2):
        assert new_card_markdown().convert(source) == expected
    lookup.assert_not_called()


def test_partial_language_preserves_empty_code_without_lexer(monkeypatch):
    formatter = HtmlFormatter()
    expected = core._highlight_block_cached("\n", "", formatter)
    lookup = Mock(side_effect=AssertionError("不应按未写完的语言名扫描插件"))
    monkeypatch.setattr(core, "_get_lexer_cached", lookup)
    assert core._highlight_block_cached("\n", "pyth", formatter) == expected
    lookup.assert_not_called()


@pytest.fixture
def cold_pool(monkeypatch):
    pool = Mock()
    pool.tryStart.return_value = True
    monkeypatch.setattr(core.QThreadPool, "globalInstance", lambda: pool)
    monkeypatch.setattr(core, "_LEXER_CACHE", {})
    monkeypatch.setattr(core, "_lexer_warmup", None)
    monkeypatch.setattr(core, "_lexer_warmup_guard", None)
    return pool


@pytest.mark.parametrize("opening", ["```Python\n", "~~~js\r\n", "```` c++\n", "```C#\n"])
def test_split_header_is_warmed_once_and_only_when_complete(qtbot, cold_pool, opening):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard(role="assistant")
    qtbot.addWidget(card)
    card._lazy_rendered = card._streaming = True
    viewer = card.viewer = Mock(_render_v2=True)
    try:
        card.append_text("行内 ```python\n\n```some-extension\n内容\n```\n")
        card.append_text("开头很长的正文。" * 1200 + "\n\n" + opening[:-1])
        cold_pool.tryStart.assert_not_called()
        card.append_text("\nprint(12)\n" + opening[:3] + "\n")
        assert viewer._stream_lexer_job is core._lexer_warmup
        assert not viewer._stream_lexer_job.done()
        cold_pool.tryStart.assert_called_once()
        cold_pool.tryStart.call_args.args[0]()
        assert viewer._stream_lexer_job.done()
        assert opening.strip("\r\n`~ ").lower() in core._LEXER_CACHE
        card.append_text(opening)
        cold_pool.tryStart.assert_called_once()
    finally:
        card.viewer = None


def test_stream_resumes_with_latest_content_after_lexer_initializes(monkeypatch, cold_pool):
    block = {"type": "text", "text": "看看这段代码\n\n```pyth"}
    viewer = _make_viewer(monkeypatch, [block])
    viewer._render_timer.setSingleShot(True)
    assert viewer._perform_update_v2()
    sent = viewer._v2_live_sent
    initial_script = _all_js(viewer)
    block["text"] += "on\nprint(12"
    viewer._stream_lexer_job = core.prewarm_lexer("python")
    viewer._lazy_markdown_cb = lambda: block["text"]
    assert viewer._perform_update_v2()
    assert viewer._render_timer.isActive()
    block["text"] += "34)\n```\n"
    viewer._v2_live_finalize_requested = True
    assert viewer._perform_update_v2()
    assert viewer._v2_live_sent == sent and _all_js(viewer) == initial_script
    assert viewer._v2_live_finalize_requested and viewer._lazy_markdown_cb is not None
    cold_pool.tryStart.assert_called_once()
    cold_pool.tryStart.call_args.args[0]()
    viewer._render_timer.stop()
    assert viewer._perform_update_v2()
    assert "1234" in _all_js(viewer) and "dfx-code" in _all_js(viewer)
    assert not viewer._v2_live_finalize_requested and viewer._stream_lexer_job is None


def test_other_languages_do_not_wait_for_unrelated_warmup(cold_pool):
    job = core.prewarm_lexer("python")
    assert job is not None
    assert core.prewarm_lexer("PY") is job
    assert core.prewarm_lexer("js") is None
    cold_pool.tryStart.assert_called_once()


def test_busy_pool_does_not_leave_stream_waiting(cold_pool):
    cold_pool.tryStart.return_value = False
    assert core.prewarm_lexer("python") is None
    assert core._lexer_warmup is None
