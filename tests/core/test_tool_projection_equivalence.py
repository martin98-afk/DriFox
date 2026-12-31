"""核对工具日志清理、JSON 阈值和省略段写入顺序。"""

import json
import random
import re
from importlib import import_module
from types import SimpleNamespace

from plugins.context_pipeline.core.context.view import ContextView

normalize = import_module("plugins.system-context.context_tiers.tool_normalize")
shape = import_module("plugins.system-context.context_tiers.tool_shape")


def test_log_normalization_matches_ordered_substitutions():
    rng = random.Random(27)
    parts = ["x", "中文", " \t ", "\r", "\n", "\n\n\n", "\x00", "\x1b[31m", "\x1b]title\x07", "\t", "\x7f"]
    for _ in range(120):
        text = "".join(rng.choices(parts, k=80)) + " \t"
        expected = normalize._CTRL_RE.sub("", normalize._ANSI_RE.sub("", text))
        expected = re.sub(r"[ \t]+(?=\n)", "", expected)
        assert normalize.normalize_text(text) == re.sub(r"\n{3,}", "\n\n", expected)


def test_quote_windows_match_raw_json_literal_lengths():
    rng = random.Random(27)
    for limit in (1, 7, 23, 1000, 8000):
        for size in (limit - 1, limit, limit + 1):
            values = ["x" * size, "x" * (size // 2) + '"', "\\", "中文🦊", "\n", "a", "", '\\"']
            for _ in range(10):
                rng.shuffle(values)
                text = json.dumps(values, ensure_ascii=False)
                longest = max(len(json.dumps(value, ensure_ascii=False)) - 2 for value in values)
                assert shape._has_candidate_long_string(text, limit) == (longest > limit)
    assert not shape._has_candidate_long_string("[1," + " " * 9000 + "2]", 8000)
    assert shape._load_json('["' + "x" * 8001, 8000) is None


def test_shape_apply_decodes_once_and_preserves_input(monkeypatch, tmp_path):
    raw = json.dumps({"a": ["甲" * 9000, "短"], "b": "乙" * 9001}, ensure_ascii=False)
    msg = {"role": "tool", "tool_call_id": "id", "name": "lookup", "content": raw}
    view = ContextView([msg], stage="ingest", session_id="test", artifact_root=tmp_path)
    tier = shape.ToolResultShapeTier()
    monkeypatch.setattr(tier, "_limit", lambda: 8000)
    loads = shape.tool_result_persister.load_tool_json
    calls = []

    def decode(text):
        calls.append(text)
        return loads(text)

    saved = []

    def save(meta, payload):
        saved.append((meta["tool_call_id"], payload))
        return f"saved-{len(saved)}.txt"

    persister = SimpleNamespace(persist_original=save)
    monkeypatch.setattr(
        shape,
        "tool_result_persister",
        SimpleNamespace(load_tool_json=decode, ToolResultPersister=lambda *a, **k: persister),
    )
    result = tier.apply(view)
    assert calls == [raw]
    assert saved == [("id#omitted-0", "甲" * 8800), ("id#omitted-1", "乙" * 8801)]
    assert msg["content"] == raw and view.messages[0]["content"] == raw
    shaped = json.loads(result.messages[0]["content"])
    assert "saved-1.txt" in shaped["a"][0] and "saved-2.txt" in shaped["b"]
    assert shaped["a"][1] == "短"
