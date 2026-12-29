"""增量 token 计量和已持久化检查点必须覆盖每个原始字符。"""

import hashlib
import json

import pytest

from plugins.conversation_engine.contracts import context_policy as policy
from plugins.conversation_engine.core.context.view import ContextView, _msg_fingerprint
from plugins.foundation.infra.token_estimator import count_messages_tokens


@pytest.mark.parametrize("size", [65535, 65536, 65537, 131073])
def test_multimodal_checkpoint_is_byte_compatible(size):
    text = "a" * (size - 1) + '\n"\\🦊\x01\t\r中文'
    params = {"z": ("label", text), "a": [1, 21], "empty": [], "nested": [{1: 2}, {"quoted": "'"}]}
    blocks = [
        {"type": "text", "text": text},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + text, "detail": "low"}},
    ]
    history = [
        {"role": "user", "content": blocks, "params": params},
        {"role": "assistant", "reasoning_content": text},
        {"role": "tool", "content": text, "success": False, "tool_call_id": "test"},
    ]
    fields = [
        ("user", blocks, None, [], None, None, "", list(params.items())),
        ("assistant", "", None, [], None, None, text),
        ("tool", text, None, [], "test", "tool", "", "failed"),
    ]
    digest = hashlib.sha256()
    expected = {0: digest.hexdigest()}
    for index, row in enumerate(fields, 1):
        digest.update(json.dumps(row, ensure_ascii=False, sort_keys=True, default=str).encode())
        expected[index] = digest.hexdigest()
    assert policy.prefix_digests(history, set(expected)) == expected
    blocks[1]["image_url"]["url"] = blocks[1]["image_url"]["url"][:-1] + "!"
    assert policy.prefix_digest(history, 1) != expected[1]


def test_parameter_fingerprint_keeps_parts_and_tracks_in_place_edits():
    first = "项目文件" * 5000
    second = "文档🦊" * 7000
    params = {"x": ["文件", first], "y": ("资料", second), "skip": [1], "num": [0, 0]}
    msg = {"role": "user", "content": "问题", "params": params}
    before = _msg_fingerprint(msg)
    assert before[2][0] is first and before[2][1] is second
    assert policy.user_text(msg, "问题") == "\n\n".join([first, second, "0", "问题"])
    view = ContextView(messages=[msg])
    assert view.used_tokens == count_messages_tokens([msg])
    params["x"][1] = "修改"
    assert _msg_fingerprint(msg) != before
    view.replace_messages([msg.copy()])
    assert view.used_tokens == count_messages_tokens([msg])
    reordered = {**msg, "params": dict(reversed(params.items()))}
    assert _msg_fingerprint(reordered) != _msg_fingerprint(msg)
    assert policy.user_text({**msg, "role": "tool"}, "原文") == "原文"
