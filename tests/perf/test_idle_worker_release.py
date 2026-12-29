"""实际工作线程保持存活时，检查会话切出后是否仍被两层缓存持有。"""

import gc
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter

import pytest

from plugins.conversation_engine.core.conversation.chat_session import ChatSession
from plugins.foundation.infra import token_estimator

pytestmark = pytest.mark.perf


def test_release_before_worker_reuse(monkeypatch):
    monkeypatch.setattr(token_estimator, "_get_encoder", lambda _: None)

    def visit(session):
        assert token_estimator.count_messages_tokens(session.messages)
        assert token_estimator.count_messages_tokens(session.get_context_messages())

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(visit, ChatSession(messages=[{"role": "user", "content": "预热"}])).result()
        gc.collect()
        tracemalloc.start()
        try:
            sessions = []
            for index in range(2):
                session = ChatSession(
                    messages=[{"role": "user", "content": f"{index}/{i}" + "x" * 65536} for i in range(128)]
                )
                session._messages_loader = lambda sid: []
                sessions.append(session)
                pool.submit(visit, session).result()
            gc.collect()
            before = tracemalloc.get_traced_memory()[0]
            start = perf_counter()
            for session in sessions:
                assert session.release_messages() == 128
            elapsed = perf_counter() - start
            gc.collect()
            retained = tracemalloc.get_traced_memory()[0]
            print(f"worker before={before / 1e6:.3f} MB after={retained / 1e6:.3f} MB release={elapsed * 1e3:.3f} ms")
            assert retained < 1_000_000
        finally:
            tracemalloc.stop()
