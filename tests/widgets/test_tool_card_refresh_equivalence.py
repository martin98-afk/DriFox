"""工具卡刷新必须保留表格内容、增删统计和折叠状态。"""

import pytest

from plugins.conversation_engine.core.conversation.activity_feed import tool_summary
from plugins.qt_frontend.widgets import markdown_block_viewer as viewer


@pytest.mark.parametrize("sep", ["\n", "\r\n", "\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"])
def test_diff_stats_match_activity(qapp, sep):
    diff = sep.join(["+首行", "+++ b", "--- a", "++", "--", "-尾行", "-"])
    block = {"name": "edit", "closed": True, "diff": diff}
    card = viewer.ToolCardWidget(block)
    assert tool_summary("tool_finished", "edit", (None, None, {}, block)).endswith("+2 −3")
    label = card._diff_stats_label
    assert not label.isHidden() and "+2" in label.text() and "-3" in label.text()
    card.update_content(dict(block, diff="--- a\r\n+++ b"))
    assert label.isHidden() and card._body_kind is None
    card.deleteLater()


def test_table_built_once_per_refresh(qapp, monkeypatch):
    block = {"name": "edit", "closed": True, "args_raw": "{}"}
    card = viewer.ToolCardWidget(block)
    card._build_body(block)
    render = viewer._unified_table_html
    calls = []

    def tracked(data):
        calls.append(data)
        return render(data)

    monkeypatch.setattr(viewer, "_unified_table_html", tracked)
    for result in ("<第一行>", "第二行 & " * 120):
        updated = dict(block, result=result)
        card.update_content(updated)
        assert calls == [updated]
        calls.clear()
        assert card._body_kind == "table"
        assert card._body_label_ref.text() == render(updated)
    card.deleteLater()
