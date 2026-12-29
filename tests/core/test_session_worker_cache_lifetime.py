"""跨线程回收会话时，旧任务可继续读取，却不能重新发布过期缓存。"""

import gc
import threading
import weakref
from concurrent.futures import ThreadPoolExecutor

import pytest

from plugins.conversation_engine.core.conversation import message_content as content
from plugins.conversation_engine.core.conversation.chat_session import ChatSession
from plugins.foundation.infra import token_estimator as tokens


def test_release_clears_only_related_entries_in_each_worker():
    kept = [{"role": "user", "content": "继续使用"}]
    retired = [{"role": "user", "content": "已切出"}]
    ready = threading.Barrier(3, timeout=10)
    resume = threading.Event()

    def visit():
        view = content.consolidate_messages(retired)
        other = content.consolidate_messages(kept)
        for items in (kept, other, retired, view):
            tokens.count_messages_tokens(items)
        cache = content._get_consolidate_cache()
        state = tokens._token_state()
        ready.wait()
        assert resume.wait(10)
        assert [key[0] for key in cache["_entries"]] == [id(kept)]
        expected = {id(kept), id(other)}
        assert {id(item[0]) for item in state.cache} == expected
        assert {key[0] for key in state.cursors} == expected
        assert content.consolidate_messages(kept) is other
        assert view[0]["content"] == "已切出"
        return weakref.ref(cache), weakref.ref(state)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(visit) for _ in range(2)]
        try:
            ready.wait()
            content.invalidate_consolidate_cache(retired, release=True)
        finally:
            resume.set()
        refs = [ref for future in futures for ref in future.result()]
    gc.collect()
    assert all(ref() is None for ref in refs)


@pytest.mark.parametrize("stage", ["normalize", "count", "append"])
def test_release_during_computation_does_not_restore_cache(monkeypatch, stage):
    messages = [{"role": "user", "content": "正在处理"}]
    started = threading.Event()
    resume = threading.Event()
    module, method = (content, "normalize_message") if stage == "normalize" else (tokens, "_compute_message_tokens")
    original = getattr(module, method)

    def pause(*args, **kwargs):
        started.set()
        assert resume.wait(10)
        return original(*args, **kwargs)

    def run():
        if stage == "append":
            tokens.count_messages_tokens(messages)
            messages.append({"role": "assistant", "content": "继续"})
        monkeypatch.setattr(module, method, pause)
        if stage == "normalize":
            assert content.consolidate_messages(messages)[0]["content"] == "正在处理"
        else:
            assert tokens.count_messages_tokens(messages) > 0
        assert not content._get_consolidate_cache()["_entries"]
        assert not tokens._get_token_cache()
        assert not tokens._get_prefix_cursors()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run)
        try:
            assert started.wait(10)
            content.invalidate_consolidate_cache(messages, release=True)
        finally:
            resume.set()
        future.result()


@pytest.mark.parametrize("change", ["finish", "filtered", "shorten", "invalidate", "ownerless"])
def test_finish_then_append_matches_fresh_normalization(change):
    session = ChatSession()
    messages: list[dict] = session.messages
    messages.extend({"role": "assistant", "content": f"第 {i} 条"} for i in range(64))
    if change == "filtered":
        messages[8]["role"] = "invalid"
    owner = None if change == "ownerless" else session
    try:
        before = content.consolidate_messages(messages, owner=owner)
        if change == "shorten":
            del messages[10:30]
        if change in {"invalidate", "ownerless"}:
            messages[8]["content"] = "改写中间消息"
            if change == "invalidate":
                content.invalidate_consolidate_cache(messages)
        messages[-content._TAIL_CHECK_W].update(model_name="new model")
        messages[-1].update(elapsed=3)
        messages.append({"role": "user", "content": "继续"})
        after = content.consolidate_messages(messages, owner=owner)
        assert after == [item for msg in messages if (item := content.normalize_message(msg))]
        assert before[-1].get("elapsed") != 3
        assert before[-content._TAIL_CHECK_W].get("model_name") != "new model"
        if change == "finish":
            assert after[0] is before[0]
    finally:
        content.invalidate_consolidate_cache(messages, release=True)


@pytest.mark.parametrize("estimated", [False, True])
def test_release_drops_last_reference_after_unlock(estimated):
    messages = [{"role": "user", "content": "长历史"}]
    observed = []

    class Marker:
        pass

    def observe():
        observed.append((content._invalidate_lock.locked(), tokens._token_lock.locked()))

    view = content.consolidate_messages(messages)
    marker = Marker()
    weakref.finalize(marker, observe)
    view[0]["marker"] = marker
    if estimated:
        tokens.count_messages_tokens(view)
    del view, marker
    assert not observed
    content.invalidate_consolidate_cache(messages, release=True)
    gc.collect()
    assert observed == [(False, False)]
