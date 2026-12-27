"""流式协议块截断不能逐字回扫长正文。"""

import pytest

from plugins.qt_frontend.widgets import card_render_core as core


def test_cut_long_prefix_skips_plain_text(monkeypatch):
    class CountedText(str):
        probes = 0

        def startswith(self, *args):
            self.probes += 1
            return super().startswith(*args)

    monkeypatch.setattr(core, "_registered_tag_names_safe", lambda: ("mood",))
    prefix = "开头" * 25000 + "<think>完整</think>正文"
    md = CountedText(prefix + "<tool>输出<tool>嵌套</tool><mood>未完成")
    assert core._tail_before_unclosed_block(md) == prefix
    assert md.probes < 100


@pytest.mark.parametrize(
    ("text", "cut"),
    [
        ("正文</tool>段落<tool>输出<tool>内层", "正文</tool>段落"),
        ("正文<tool>完成</tool>后文<think>思考", "正文<tool>完成</tool>后文"),
        ("文字<mood>心情<tool>进行中", "文字"),
        ("文字<mood>心情</mood>后文", "文字<mood>心情</mood>后文"),
    ],
)
def test_cut_preserves_outermost_unclosed_block(monkeypatch, text, cut):
    monkeypatch.setattr(core, "_registered_tag_names_safe", lambda: ("mood",))
    assert core._tail_before_unclosed_block(text) == cut
