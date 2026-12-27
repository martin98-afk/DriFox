from types import SimpleNamespace


def test_history_window_reads_recent_messages_and_tracks_cursor():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    widget = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    widget._history_window_limit = 2
    widget._history_loaded_start = 0
    widget._history_has_more_before = False
    widget._history_window_active = False
    widget._history_message_count = 0
    widget.history_manager = SimpleNamespace(
        get_session_message_window=lambda sid, **kwargs: {
            "messages": [{"role": "user", "content": "b"}, {"role": "assistant", "content": "c"}],
            "start_index": 1,
            "end_index": 3,
            "message_count": 3,
            "has_more_before": True,
        }
    )
    session = SimpleNamespace(
        session_id="s1",
        messages=[
            {"role": "user", "content": "a"},
            {"role": "user", "content": "b"},
            {"role": "assistant", "content": "c"},
        ],
    )

    result = widget._history_window_for_display(session)

    assert [item["content"] for item in result] == ["b", "c"]
    assert widget._history_window_active is True
    assert widget._history_loaded_start == 1
    assert widget._history_has_more_before is True
