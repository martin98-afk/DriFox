"""单页消息列表：页面文档组装与控制台事件通道（不启动 Servo 进程）。"""

from types import MethodType, SimpleNamespace

from app.widgets.transcript.view import TranscriptView, _page_document


def _fake_view():
    calls = []
    events = []
    fake = SimpleNamespace()
    fake._page_ready = False
    fake._theme_vars = {"--accent": "#fff"}
    fake._hl_css = "css-body"
    fake._font = {"size": 14}
    fake._pending_reset = True
    fake._pending_payloads = [
        {"id": "a", "html": "<article></article>", "role": "user", "streaming": False}
    ]
    fake.pageReady = SimpleNamespace(emit=lambda: calls.append("pageReady"))
    fake.cardAction = SimpleNamespace(emit=lambda *args: events.append(args))
    fake._call = lambda method, *args: calls.append((method, args))
    fake._on_page_ready = MethodType(TranscriptView._on_page_ready, fake)
    fake._on_console = MethodType(TranscriptView._on_console, fake)
    return fake, calls, events


def test_page_document_inlines_assets():
    doc = _page_document()
    assert "<!--STYLE-->" not in doc
    assert "<!--SCRIPT-->" not in doc
    assert "window.DFX" in doc
    assert "dfx_ready" in doc
    assert 'id="transcript"' in doc


def test_on_console_ready_applies_theme_and_pending_cards():
    fake, calls, _ = _fake_view()
    pending = fake._pending_payloads
    fake._on_console("dfx_ready")
    assert fake._page_ready is True
    assert ("setTheme", ({"--accent": "#fff"},)) in calls
    assert ("setHighlightCss", ("css-body",)) in calls
    assert ("setFont", ({"size": 14},)) in calls
    assert ("setCards", (pending,)) in calls
    assert fake._pending_reset is False
    assert fake._pending_payloads == []
    assert calls[-1] == "pageReady"


def test_on_console_event_emits_card_action():
    fake, _, events = _fake_view()
    raw = '{"action":"copy_card","card":"card-1"}'
    fake._on_console("dfx_event:" + raw)
    assert events == [("card-1", "copy_card", raw)]


def test_on_console_ignores_malformed_event():
    fake, _, events = _fake_view()
    fake._on_console("dfx_event:{bad json")
    fake._on_console("")
    assert events == []
