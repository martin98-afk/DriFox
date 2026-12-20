"""单页消息列表：页面文档组装、会话隔离与控制台事件通道（不启动 Servo 进程）。"""

from types import MethodType, SimpleNamespace

from app.widgets.transcript.store import TranscriptCard
from app.widgets.transcript.view import TranscriptView, _page_document


def _fake_view():
    calls = []
    events = []
    switched = []
    fake = SimpleNamespace()
    fake._page_ready = False
    fake._theme_vars = {"--accent": "#fff"}
    fake._hl_css = "css-body"
    fake._font = {"size": 14}
    fake._pending_ops = [
        ("setCards", ("s1", [{"id": "a", "html": "<article></article>", "role": "user", "streaming": False}])),
    ]
    fake._current_session = "s1"
    fake._stores = {}
    fake.pageReady = SimpleNamespace(emit=lambda: calls.append("pageReady"))
    fake.cardAction = SimpleNamespace(emit=lambda *args: events.append(args))
    fake.scrollMetrics = SimpleNamespace(emit=lambda *args: events.append(("scroll",) + args))
    fake.sessionSwitched = SimpleNamespace(emit=lambda sid: switched.append(sid))
    fake._call = lambda method, *args: calls.append((method, args))
    fake._on_page_ready = MethodType(TranscriptView._on_page_ready, fake)
    fake._on_console = MethodType(TranscriptView._on_console, fake)
    fake._store_for = MethodType(TranscriptView._store_for, fake)
    fake._session_of = MethodType(TranscriptView._session_of, fake)
    fake._op = MethodType(TranscriptView._op, fake)
    fake.switch_session = MethodType(TranscriptView.switch_session, fake)
    fake.upsert_card = MethodType(TranscriptView.upsert_card, fake)
    fake._payload = MethodType(TranscriptView._payload, fake)
    return fake, calls, events, switched


def test_page_document_inlines_assets():
    doc = _page_document()
    assert "<!--STYLE-->" not in doc
    assert "<!--SCRIPT-->" not in doc
    assert "window.DFX" in doc
    assert "dfx_ready" in doc
    assert 'id="transcript"' in doc
    assert "switchSession" in doc


def test_on_console_ready_applies_theme_and_flushes_pending_ops():
    fake, calls, _, _ = _fake_view()
    pending = fake._pending_ops
    fake._on_console("dfx_ready")
    assert fake._page_ready is True
    assert ("setTheme", ({"--accent": "#fff"},)) in calls
    assert ("setHighlightCss", ("css-body",)) in calls
    assert ("setFont", ({"size": 14},)) in calls
    assert ("setCards", ("s1", pending[0][1][1])) in calls
    assert fake._pending_ops == []
    assert calls[-1] == "pageReady"


def test_on_console_event_emits_card_action():
    fake, _, events, _ = _fake_view()
    raw = '{"action":"copy_card","card":"card-1"}'
    fake._on_console("dfx_event:" + raw)
    assert events == [("card-1", "copy_card", raw)]


def test_on_console_scroll_metrics_emits_signal():
    fake, _, events, _ = _fake_view()
    fake._on_console('dfx_scroll:{"session":"s1","top":12,"maximum":100,"page":40}')
    assert events == [("scroll", "s1", 12, 100, 40)]


def test_on_console_ignores_malformed_event():
    fake, _, events, _ = _fake_view()
    fake._on_console("dfx_event:{bad json")
    fake._on_console("")
    assert events == []


def test_switch_session_queues_switch_and_isolates_store():
    fake, calls, _, switched = _fake_view()
    fake.switch_session("s2")
    assert fake._current_session == "s2"
    assert ("switchSession", ("s2",)) in fake._pending_ops
    assert switched == ["s2"]
    fake._page_ready = True
    # 新会话的 store 独立，不影响会话 s1
    card_s2 = TranscriptCard(card_id="c2", role="assistant", markdown="two")
    fake.upsert_card(card_s2)
    assert [c.card_id for c in fake._store_for("s2").cards()] == ["c2"]
    assert fake._store_for("s1").cards() == []


def test_upsert_existing_card_moves_to_requested_index():
    fake, calls, _, _ = _fake_view()
    fake._page_ready = True
    store = fake._store_for("s1")
    a = TranscriptCard(card_id="a", role="user", markdown="A")
    b = TranscriptCard(card_id="b", role="assistant", markdown="B")
    c = TranscriptCard(card_id="c", role="assistant", markdown="C")
    fake.upsert_card(a)
    fake.upsert_card(b)
    fake.upsert_card(c)
    assert [it.card_id for it in store.cards()] == ["a", "b", "c"]
    fake.upsert_card(c, index=1)
    assert [it.card_id for it in store.cards()] == ["a", "c", "b"]
    payload = [args[1] for method, args in calls if method == "upsertCard"][-1]
    assert payload["index"] == 1
