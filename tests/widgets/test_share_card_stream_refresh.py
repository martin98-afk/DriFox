from __future__ import annotations

from unittest.mock import Mock


def test_copy_refreshes_share_snapshot_before_export(qapp, monkeypatch):
    from plugins.qt_frontend.widgets.cards.floating import share_card

    content = share_card.ShareCardContent()
    initial = {"title": "会话", "messages": [{"role": "user", "content": "问题"}]}
    latest = {
        "title": "会话",
        "messages": [
            {"role": "user", "content": "问题"},
            {"role": "assistant", "content": "正在生成的回答", "_partial": True},
        ],
    }
    clipboard = Mock()
    content.set_messages(initial)
    content.set_record_provider(lambda: latest)
    content._show_info = Mock()
    monkeypatch.setattr(share_card.QApplication, "clipboard", lambda: clipboard)

    content._on_copy()

    exported = clipboard.setText.call_args.args[0]
    assert "正在生成的回答" in exported and "_partial" not in exported
    assert content._record is latest
    content.close()
