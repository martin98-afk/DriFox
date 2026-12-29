# -*- coding: utf-8 -*-
"""T9：TLS consolidate 投影释放（登记表 + 惰性剔除）守护测试

问题：_consolidate_cache_local 是 threading.local，ChatSession.release_messages /
messages.setter 释放/替换消息体后，worker 线程 TLS 里的旧列表投影仍被缓存 key
（id(list), …）钉住无法回收（单会话最大 26.9MB 滞留）。
修复：invalidate_consolidate_cache 登记失效列表，各线程下次 consolidate 入口
按 id 剔除自己的 TLS 条目。
"""
import gc
import tracemalloc

from plugins.conversation_engine.core.conversation.message_content import (
    _get_consolidate_cache,
    _pending_invalidate,
    consolidate_messages,
    invalidate_consolidate_cache,
)

def _big_messages(n: int = 2000):
    return [{"role": "user", "content": "x" * 1024, "timestamp": f"t{i}"} for i in range(n)]

class TestInvalidateReleaseFreesTlsProjection:
    def test_invalidate_release_frees_tls_projection(self):
        """release 序列：登记失效 → del 原列表 → 新列表入口触发 purge → 消息体回收 ≥90%"""
        tracemalloc.start()
        msgs = _big_messages()
        consolidate_messages(msgs)
        stale_id = id(msgs)
        entries = _get_consolidate_cache()["_entries"]
        assert any(k[0] == stale_id for k in entries), "前置：TLS 已有该列表投影"
        baseline = tracemalloc.get_traced_memory()[0]
        invalidate_consolidate_cache(msgs)
        del msgs
        gc.collect()
        # content 字符串仍被 TLS 投影条目引用，此时几乎不下降（守护 purge 的必要性）
        pinned = tracemalloc.get_traced_memory()[0]
        assert pinned >= baseline * 0.5, (
            f"del 后投影应仍钉住主要内存（content 字符串；原 dict 骨架即刻回收）："
            f"baseline={baseline} pinned={pinned}"
        )
        # SessionManager 真实序列：新列表（新 id）进入 consolidate → 入口 purge 清旧 id
        fresh = [{"role": "user", "content": f"y{i}", "timestamp": f"n{i}"} for i in range(4)]
        consolidate_messages(fresh)
        entries = _get_consolidate_cache()["_entries"]
        assert not any(k[0] == stale_id for k in entries), "purge 后 TLS 不应残留已释放列表条目"
        gc.collect()
        after = tracemalloc.get_traced_memory()[0]
        tracemalloc.stop()
        assert after <= baseline * 0.1, (
            f"消息体应随投影剔除回收 ≥90%：baseline={baseline} after={after}"
        )

    def test_invalidate_id_reuse_safe(self):
        """登记存在时新列表 consolidate 结果正确（同线程入口 purge 不误伤新条目）"""
        old = _big_messages(8)
        consolidate_messages(old)
        invalidate_consolidate_cache(old)
        fresh = [{"role": "user", "content": f"新{i}", "timestamp": f"n{i}"} for i in range(8)]
        out = consolidate_messages(fresh)
        assert len(out) == 8
        assert out[0]["content"] == "新0" and out[7]["content"] == "新7"
        assert all(m.get("role") == "user" for m in out)

    def test_pending_registry_capacity_capped(self):
        """登记表容量封顶，工作线程错过窗口时会主动清理。"""
        from plugins.conversation_engine.core.conversation.message_content import _PENDING_INVALIDATE_MAX

        _pending_invalidate.clear()
        lists = [[{"role": "user", "content": str(i)}] for i in range(_PENDING_INVALIDATE_MAX + 10)]
        for messages in lists:
            invalidate_consolidate_cache(messages)
        assert len(_pending_invalidate) == _PENDING_INVALIDATE_MAX
        _pending_invalidate.clear()  # 清场，不影响其他用例


def test_each_thread_consumes_an_invalidation_once():
    from concurrent.futures import ThreadPoolExecutor

    messages = _big_messages(40)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(consolidate_messages, messages).result()
        local = consolidate_messages(messages)
        messages[19]["content"] = "中部改写"
        invalidate_consolidate_cache(messages)
        updated = consolidate_messages(messages)
        remote = pool.submit(consolidate_messages, messages).result()
        assert updated is not local and remote is not first
        assert updated[19]["content"] == remote[19]["content"] == "中部改写"
        assert consolidate_messages(messages) is updated
        assert pool.submit(consolidate_messages, messages).result() is remote


def test_release_only_drops_matching_message_and_token_caches():
    from plugins.conversation_engine.core.conversation.chat_session import ChatSession
    from plugins.foundation.infra import token_estimator as te

    kept = ChatSession(messages=_big_messages(4))
    removed = ChatSession(messages=_big_messages(6))
    removed._messages_loader = lambda sid: []
    keep_view = kept.get_context_messages()
    drop_view = removed.get_context_messages()
    drop = removed.messages
    for messages in [kept.messages, keep_view, drop, drop_view]:
        te.count_messages_tokens(messages)
    assert removed.release_messages() == 6
    assert kept.get_context_messages() is keep_view
    assert te._lookup_token_cache(keep_view, "gpt-4", 0) is not None
    for messages in [drop, drop_view]:
        assert te._lookup_token_cache(messages, "gpt-4", 0) is None
        assert (id(messages), "gpt-4", 0) not in te._get_prefix_cursors()


def test_missed_invalidation_window_drops_stale_projection():
    from plugins.conversation_engine.core.conversation.message_content import _PENDING_INVALIDATE_MAX

    messages = _big_messages(40)
    first = consolidate_messages(messages)
    messages[19]["content"] = "覆盖失效记录之前的编辑"
    invalidate_consolidate_cache(messages)
    # 持有这些列表，确保各次登记有独立的地址。
    others = [[] for _ in range(_PENDING_INVALIDATE_MAX)]
    for other in others:
        invalidate_consolidate_cache(other)
    updated = consolidate_messages(messages)
    assert updated is not first
    assert updated[19]["content"] == messages[19]["content"]
    assert consolidate_messages(messages) is updated


def test_evicted_projection_does_not_pin_token_cache():
    from plugins.conversation_engine.core.conversation.message_content import _MAX_CONSOLIDATE_ENTRIES
    from plugins.foundation.infra import token_estimator as te

    lists = [_big_messages(i + 3) for i in range(_MAX_CONSOLIDATE_ENTRIES + 1)]
    first = consolidate_messages(lists[0])
    te.count_messages_tokens(first)
    assert te._lookup_token_cache(first, "gpt-4", 0) is not None
    for other in lists[1:]:
        consolidate_messages(other)
    assert te._lookup_token_cache(first, "gpt-4", 0) is None
    assert (id(first), "gpt-4", 0) not in te._get_prefix_cursors()


def test_release_follows_projections_across_idle_threads():
    from concurrent.futures import ThreadPoolExecutor

    from plugins.foundation.infra import token_estimator as te

    def project(rows):
        result = consolidate_messages(rows)
        te.count_messages_tokens(result)
        return result

    # 让下游线程先登记，且把上游原始表重新命中到 LRU 末端。释放不能取决于遍历顺序。
    with ThreadPoolExecutor(max_workers=1) as pool:
        kept = _big_messages(2)
        keep_view = pool.submit(project, kept).result()
        messages = _big_messages(5)
        first = project(messages)
        second = pool.submit(project, first).result()
        third = project(second)
        assert consolidate_messages(messages) is first
        invalidate_consolidate_cache(messages, release=True)
        retired = {id(messages), id(first), id(second), id(third)}

        def check():
            assert all(key[0] not in retired for key in _get_consolidate_cache()["_entries"])
            assert all(id(entry[0]) not in retired for entry in te._get_token_cache())
            assert all(key[0] not in retired for key in te._get_prefix_cursors())

        check()
        pool.submit(check).result()
        assert pool.submit(project, kept).result() is keep_view
        assert first == second == third
        invalidate_consolidate_cache(kept, release=True)
