"""输入镜像的引用去重必须与真实 SQLite 写入一致。"""

from plugins.qt_frontend.dependencies import attachments
from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin
from tests.core.test_message_log import store as store


def test_history_reference_identity_and_overlap(store):
    cache = []
    for sid in ("a", "a", "b", "b", "", "a"):
        refs = [{"start": 0, "title": "同名", "session_id": sid}] if sid else []
        if sid and cache:
            refs = [dict(reversed(list(refs[0].items())))]
        assert store.add_input_history("@同名", ["file"], session_refs=refs)
        cache = AttachmentInputMixin._merge_input_history_cache(cache, "@同名", ["file"], session_refs=refs)
        if refs:
            refs[0]["session_id"] = "mutated"
        assert store.get_input_history() == cache
    assert len(cache) == 4
    assert attachments.seed_history(cache[:3], cache[1:]) == cache
    assert attachments.seed_history(["单行"], [{"text": " 单行 ", "attachments": []}]) == ["单行"]
