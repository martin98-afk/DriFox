"""估算命中、缓存清理和跨线程交错。无需下载分词字典。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from weakref import ref

import pytest

from plugins.foundation.infra import token_estimator as te


@pytest.fixture(autouse=True)
def clear_estimates():
    te.clear_session_token_caches()
    yield
    te.clear_session_token_caches()


def test_cache_holds_no_message_text_and_keeps_model_boundaries(monkeypatch):
    class Text(str):
        pass

    calls = []

    class Encoder:
        def encode(self, text, *, disallowed_special):
            assert disallowed_special == ()
            calls.append(len(text))
            return range(17)

    monkeypatch.setattr(te, "_get_encoder", lambda name: Encoder() if name == "cl100k_base" else None)
    text = Text("例子 " * 12000)
    reference = ref(text)
    assert te.estimate_tokens(text) == 17
    assert te.estimate_tokens(str(text)) == 17
    assert te.estimate_tokens(text, "davinci") == te._fast_estimate_tokens(text)
    assert calls == [len(text)]
    del text
    assert reference() is None


def test_clear_while_encoding_does_not_restore_retired_estimate(monkeypatch):
    entered, finish = Event(), Event()

    class Encoder:
        def encode(self, text, **kwargs):
            if not entered.is_set():
                entered.set()
                if not finish.wait(5):
                    raise TimeoutError
                return range(5)
            return range(8)

    monkeypatch.setattr(te, "_get_encoder", lambda name: Encoder())
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(te.estimate_tokens, "same")
        try:
            assert entered.wait(5)
            te.clear_session_token_caches()
            assert te.estimate_tokens("same") == 8
        finally:
            finish.set()
        assert pending.result() == 5
    assert te.estimate_tokens("same") == 8


def test_encoder_failure_is_cached_as_a_fallback(monkeypatch):
    attempts = []

    class Encoder:
        def encode(self, text, **kwargs):
            attempts.append(1)
            raise ValueError

    monkeypatch.setattr(te, "_get_encoder", lambda name: Encoder())
    assert te.estimate_tokens("") == 0
    assert te.estimate_tokens("文本") == te.estimate_tokens("文本") == te._fast_estimate_tokens("文本")
    assert attempts == [1]
