"""空闲线程不再访问上下文时，UI 交还会话后不应有消息体滞留。"""

import gc
import tracemalloc
from concurrent.futures import ThreadPoolExecutor

import pytest

from plugins.conversation_engine.core.conversation import message_content
from plugins.foundation.infra import token_estimator


@pytest.mark.perf
def test_retired_session_while_worker_is_idle(monkeypatch):
    monkeypatch.setattr(token_estimator, "_get_encoder", lambda _: None)

    def visit(messages):
        view = message_content.consolidate_messages(messages)
        assert token_estimator.count_messages_tokens(messages) == token_estimator.count_messages_tokens(view)

    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(visit, [{"role": "user", "content": "预热"}]).result()
        gc.collect()
        tracemalloc.start()
        try:
            messages = [{"role": "user", "content": str(i) + "x" * 65536} for i in range(256)]
            pool.submit(visit, messages).result()
            # 排除执行器仍在清理上一个工作项的短暂引用，此后线程不再调用任何消息接口。
            pool.submit(int).result()
            before = tracemalloc.get_traced_memory()[0]
            message_content.invalidate_consolidate_cache(messages, release=True)
            del messages
            gc.collect()
            after = tracemalloc.get_traced_memory()[0]
        finally:
            tracemalloc.stop()
        print(f"空闲线程会话释放前 {before / 1e6:.3f} MB，释放后 {after / 1e6:.3f} MB")
        assert before > 16_000_000 and after < 1_000_000
