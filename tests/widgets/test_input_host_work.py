"""输入宿主的逐键工作量与缓存失效。"""

from types import SimpleNamespace
from unittest.mock import Mock

from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.qt_frontend import main_widget
from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from tests.main_window_source import method_module


class _Host:
    _input_draft_key = main_widget.OpenAIChatToolWindow._input_draft_key
    _on_input_draft_text_changed = main_widget.OpenAIChatToolWindow._on_input_draft_text_changed
    _on_at_triggered = main_widget.OpenAIChatToolWindow._on_at_triggered


def test_each_key_saves_draft_but_only_rescans_changed_messages(qtbot, monkeypatch):
    host = _Host()
    session = ChatSession()
    session.messages = [{"role": "user", "_hook_event": "PreUserMessage"}] * 100
    host.session_manager = SimpleNamespace(get_current_session=lambda: session)
    host._current_session_id = session.session_id
    host._current_project = "demo"
    drafts = method_module("_input_draft_key")
    scan = Mock(wraps=drafts.is_session_empty)
    monkeypatch.setattr(drafts, "is_session_empty", scan)
    editor = SendableTextEdit()
    qtbot.addWidget(editor)
    editor.draftTextChanged.connect(host._on_input_draft_text_changed)
    qtbot.keyClicks(editor, "abc")
    assert host._input_draft_texts == {"__draft__:demo": "abc"}
    assert scan.call_count == 1

    session.metadata["team"] = {"run_id": "team"}
    qtbot.keyClicks(editor, "d")
    assert host._input_draft_texts[session.session_id] == "abcd"
    session.metadata.clear()
    session.messages[-1] = {"role": "user", "content": "正文"}
    session.bump_messages_version()
    qtbot.keyClicks(editor, "ef")
    assert host._input_draft_texts[session.session_id] == "abcdef"
    assert scan.call_count == 2

    session.messages.clear()
    qtbot.keyClicks(editor, "g")
    assert host._input_draft_texts["__draft__:demo"] == "abcdefg"
    assert scan.call_count == 3


def test_mention_reuses_workspace_read_only_during_same_open_query():
    host = _Host()
    host._window_id = "w"
    host._current_project = "demo"
    host._current_session_id = "one"
    host._get_current_workdir = lambda: "/src"
    host._is_temp_scope = False
    host._last_project_ctx = ("demo", "/src")
    load = Mock(side_effect=[["/docs"], ["/new"], ["/other"], ["/next"]])
    host.backend = SimpleNamespace(memory_manager=SimpleNamespace(additional_workspaces=load))
    host._card_manager = Mock()
    host.input_area = Mock()
    card = host._file_mention_card = SimpleNamespace(is_card_visible=True, show_card=Mock())
    for query in ("", "d", "do", "doc"):
        host._on_at_triggered(query)
    load.assert_called_once_with("demo", "/src")
    assert card.show_card.call_count == 4
    card.show_card.assert_called_with("/src", "doc", project="demo", additional_roots=["/docs"])

    # 附加工作区更新会重新发布同值的项目上下文。
    host._last_project_ctx = (host._current_project, host._get_current_workdir())
    host._on_at_triggered("docs")
    assert card.show_card.call_args.kwargs["additional_roots"] == ["/new"]
    card.is_card_visible = False
    host._on_at_triggered("")
    assert card.show_card.call_args.kwargs["additional_roots"] == ["/other"]
    card.is_card_visible = True
    host._current_session_id = "two"
    host._on_at_triggered("x")
    assert card.show_card.call_args.kwargs["additional_roots"] == ["/next"]
    host._is_temp_scope = True
    host._on_at_triggered("xy")
    assert card.show_card.call_args.kwargs["additional_roots"] == []
    assert load.call_count == 4


def test_sdk_preload_once_on_first_active_edit(qtbot, monkeypatch):
    import threading

    from plugins.qt_frontend import dependencies
    from plugins.qt_frontend.widgets import bottom_input_area as ui

    calls = []
    monkeypatch.setattr(ui, "_sdk_preload_started", False)
    monkeypatch.setattr(dependencies, "http_client", SimpleNamespace(
        preload_openai_resources=lambda: calls.append(threading.get_ident())
    ))
    editor = SendableTextEdit()
    qtbot.addWidget(editor)
    monkeypatch.setattr(editor, "hasFocus", lambda: False)
    editor.setPlainText("restored")
    assert not ui._sdk_preload_started
    monkeypatch.setattr(editor, "hasFocus", lambda: True)
    qtbot.keyClicks(editor, "abc")
    qtbot.waitUntil(lambda: bool(calls))
    assert len(calls) == 1 and calls[0] != threading.get_ident()


def test_draft_warmup_forwards_only_selection_once_on_real_edit(qtbot, monkeypatch):
    import threading

    from plugins.qt_frontend import dependencies

    calls = []
    monkeypatch.setattr(dependencies, "prepare_draft", lambda *args: calls.append((args, threading.get_ident())))
    editor = SendableTextEdit()
    qtbot.addWidget(editor)
    host = SimpleNamespace(_current_provider_name="provider", _current_model_name="flash")
    editor._draft_model_owner = lambda: host
    monkeypatch.setattr(editor, "hasFocus", lambda: False)
    editor.setPlainText("restored")
    assert not calls
    monkeypatch.setattr(editor, "hasFocus", lambda: True)
    qtbot.keyClicks(editor, "abcd")
    qtbot.waitUntil(lambda: bool(calls))
    assert len(calls) == 1 and calls[0][0] == ("provider", "flash")
    assert calls[0][1] != threading.get_ident()
    host._current_model_name = "second"
    qtbot.keyClicks(editor, "x")
    qtbot.waitUntil(lambda: len(calls) == 2)
    assert calls[1][0] == ("provider", "second")
