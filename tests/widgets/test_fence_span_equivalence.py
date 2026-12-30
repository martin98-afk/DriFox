"""围栏定位必须保留原始空白、协议边界和公式转换的尾段。"""

import pytest

from plugins.qt_frontend.widgets import card_render_core as render


@pytest.mark.parametrize("marker", ["```", "~~~~"])
def test_span_closing_rules(marker):
    block = f"  {marker}sh\r\n$x$\n {marker}\n{marker}x\n{marker}\t\r"
    text = f"前文\n{block}\n\n后文"
    fences, protected = render._extract_fenced_code(text)
    assert fences == [block]
    assert protected == "前文\n\x00F0\x00\n\n后文"
    assert render._restore_fenced_code(protected, fences) == text
    assert render._extract_formulas(text) == text
    assert render._extract_formulas(block) == block + "\n"


def test_span_protocol_prefix(monkeypatch):
    monkeypatch.setattr(render, "_registered_tag_names_safe", lambda: ["mood"])
    first = "```\n<mood>\n```"
    inside = "~~~\nexample\n~~~"
    last = "```py\n42\n```"
    text = f"{first}\n{inside}\n</mood>\n{last}\n~~~\nunfinished"
    fences, protected = render._extract_fenced_code(text)
    assert fences == [first, last]
    assert render._restore_fenced_code(protected, fences) == text


def test_span_formula_boundaries():
    head, middle = "求 $x+1$", "求 $y+2$"
    block = "```\n$keep$\n```"
    tail = "~~~\n$unfinished$"
    text = "\n".join((head, block, middle, tail))
    expected = "\n".join(
        (render._extract_formulas_in_plain(head), block, render._extract_formulas_in_plain(middle), tail)
    )
    assert render._extract_formulas(text) == expected
