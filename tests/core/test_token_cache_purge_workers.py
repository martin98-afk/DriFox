"""显式清理跨线程估算缓存时，旧任务可以返回结果但不能重新保留会话。"""

import threading
import weakref
from concurrent.futures import ThreadPoolExecutor

import pytest

from plugins.foundation.infra import token_estimator as tokens


def test_purge_releases_worker_messages_outside_lock(monkeypatch):
    class Messages(list):
        pass

    monkeypatch.setattr(tokens, "_compute_message_tokens", lambda *_: 10)
    finalized = []

    def prepare():
        messages = Messages([{}])
        weakref.finalize(messages, lambda: finalized.append(tokens._token_lock.locked()))
        tokens.count_messages_tokens(messages)
        return weakref.ref(messages)

    with ThreadPoolExecutor(max_workers=1) as pool:
        ref = pool.submit(prepare).result(timeout=5)
        tokens.clear_session_token_caches()
        assert ref() is not None
        tokens.clear_session_token_caches(all_threads=True)
        assert ref() is None
        assert finalized == [False]
        assert not pool.submit(tokens._get_prefix_cursors).result(timeout=5)


@pytest.mark.parametrize("append", [False, True])
def test_purge_during_count_prevents_cache_repopulation(monkeypatch, append):
    entered, finish = threading.Event(), threading.Event()

    def estimate(msg, model):
        if msg.get("wait"):
            entered.set()
            assert finish.wait(5)
        return 12

    def count():
        messages = []
        if append:
            messages.append({})
            tokens.count_messages_tokens(messages, ratio=1.0)
        messages.append({"wait": True})
        assert tokens.count_messages_tokens(messages, ratio=1.0) == len(messages) * 12
        assert not tokens._get_prefix_cursors()
        assert not tokens._get_token_cache()

    monkeypatch.setattr(tokens, "_compute_message_tokens", estimate)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(count)
        try:
            assert entered.wait(5)
            tokens.clear_session_token_caches(all_threads=True)
        finally:
            finish.set()
        future.result(timeout=5)
