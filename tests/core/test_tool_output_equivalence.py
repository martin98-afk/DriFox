"""工具日志省略边界和 JSON 省略段编号必须保持稳定。"""

import hashlib
import json
import random
import re
from importlib import import_module
from pathlib import Path

import pytest


@pytest.mark.parametrize("line_end", ["\n", "\r\n"])
def test_only_complete_diagnostics_inside_window(line_end):
    mod = import_module("plugins.system-context.context_tiers.codex_tool_output")
    rows = ["ERROR first", "plain", "   [app] 12:34:56  Error 失败", "异常 3", "fatal end"]
    text = line_end.join(rows)
    start = text.index("   [app]")
    end = text.index("异常 3") + len("异常 3")
    assert mod._diagnostics(text, 500, start, end) == "\n3 │ [app] 12:34:56  Error 失败\n4 │ 异常 3\n"
    assert mod._diagnostics(text, 500, start + 1, end - 1) == ""
    assert mod._diagnostics(text, 500, 0, len(rows[0])) == "\n1 │ ERROR first\n"
    assert mod._diagnostics(text, 3, 0, len(text)) == ""


@pytest.mark.parametrize("sample", ["ASCII <&>", "汉字 🦊 foo", "π\n警告\n", "a\t\nb"])
def test_utf8_edges_and_block_budget(sample):
    mod = import_module("plugins.system-context.context_tiers.codex_tool_output")
    text = sample * 80
    data = text.encode("utf-8")
    media = {"type": "image_ref", "id": 1}
    blocks = [{"type": "text", "text": text}, media, {"type": "input_text", "text": "next"}]
    for tokens in (1, 2, 9, 64):
        half = tokens * 2
        head = data[:half].decode("utf-8", "ignore")
        tail = data[-half:].decode("utf-8", "ignore")
        expected = f"{head}…{(len(data) + 3) // 4 - tokens} tokens truncated…{tail}"
        assert mod.truncate_middle(text, tokens, diagnostic_percent=0) == expected
        parts = mod._truncate_content(blocks, tokens, 0)
        assert parts[0]["text"] == expected and parts[1] is media
        assert parts[2]["text"] == "[omitted 1 text items ...]"
        assert blocks[0]["text"] == text


def test_omissions_follow_original_depth_first_order():
    mod = import_module("plugins.system-context.context_tiers.tool_shape")
    long = [c * 8500 for c in "甲乙丙丁"]
    data = {"first": [long[0], {"nested": long[1]}, 1, long[2]], "last": long[3]}
    saved = []

    def save(text):
        saved.append(text)
        return f"file-{len(saved)}"

    output = mod.shape_json_with_save(json.dumps(data, ensure_ascii=False), save)
    assert saved == [value[200:] for value in long]
    shaped = json.loads(output)
    fields = [shaped["first"][0], shaped["first"][1]["nested"], shaped["first"][3], shaped["last"]]
    assert fields == [value[:200] + f"…(共 8500 字符，其余内容：file-{i})" for i, value in enumerate(long, 1)]


def test_persisted_bytes_and_multibyte_preview(tmp_path):
    from plugins.tool_backend.execution.tool_result_persister import PREVIEW_BYTES, ToolResultPersister

    store = ToolResultPersister("history", app_data_root=tmp_path)
    msg = {"tool_call_id": "read-1", "name": "read"}
    text = " " * (PREVIEW_BYTES - 1) + "🦊工作日志\n" * 10000
    path = store.persist_original(msg, text)
    assert Path(path).read_bytes() == text.encode()
    assert store.persist_original(msg, text) == path
    rendered = store._render_persisted_block(len(text), path, text)
    preview = text.encode()[:PREVIEW_BYTES].decode(errors="replace")
    assert preview.endswith("�") and preview in rendered and path in rendered
    structured = '\u3000\t{"ok":true}\n'
    assert "JSON Object with 1 keys" in store._render_json_preview(structured)
    assert json.loads(store._try_format_content(structured)) == {"ok": True}


@pytest.mark.parametrize("original", [True, False])
@pytest.mark.parametrize(
    "unit, count",
    [("a", 64000), ("a", 64001), ("abc🦊", 32000), ("abcd\ud800", 26500), ("普通日志\r\n", 40000), ("json", 65000)],
    ids=["boundary", "next", "unicode", "surrogate", "crlf", "json"],
)
def test_chunked_tool_output_keeps_bytes_path_and_metadata(tmp_path, unit, count, original, monkeypatch):
    from plugins.tool_backend.execution.tool_result_persister import ToolResultPersister

    text = ' {"payload":"' + "🦊" * count + '"}' if unit == "json" else unit * count
    store = ToolResultPersister("preview", app_data_root=tmp_path)
    msg = {"tool_call_id": "read-2", "name": "read"}
    formatted = text if original else store._try_format_content(text)
    expected = formatted.encode("utf-8", "replace")
    path = Path(store._persist(msg, text, original=original))
    name = hashlib.sha256(b"read-2").hexdigest()[:16] + "_" + hashlib.sha256(expected).hexdigest()[:16]
    assert path.stem == name and path.read_bytes() == expected
    meta = json.loads(path.with_suffix(".meta.json").read_bytes())
    assert meta["formatted_chars"] == len(formatted)
    assert meta["original_chars"] == len(text)
    assert meta["was_formatted"] is (formatted != text)
    monkeypatch.setattr(store, "_write_atomic", lambda *_: pytest.fail("已有完整落盘结果不应重写"))
    assert store._persist(msg, text, original=original) == str(path)


def test_failure_preview_matches_full_splitlines():
    from plugins.tool_backend.execution.tool_result_persister import _command_failure_preview

    rng = random.Random(516)
    diagnostic = re.compile(
        r"^(?:E\s+|FAILED\b|ERROR\b|Traceback\b)|\b(?:AssertionError|error CS\d+|error\[E\d+\])", re.I
    )
    endings = ["\n", "\r\n", "\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
    errors = ["E\tinfo", "FAILED case", "error", "Traceback start", "x ASSERTIONERROR", "x error CS105", "error[E41]"]
    for i in range(120):
        rows = ["Command exited with code 1"] + rng.choices(
            ["", "a", "日志🦊", "x" * 4096, "E", "FAILEDx", "aError CS12", "Error[E3", " ERROR", "error中"],
            k=rng.randrange(1, 60),
        )
        if i % 4:
            rows.insert(rng.randrange(1, len(rows)), rng.choice(errors))
        text = "".join(line + rng.choice(endings) for line in rows) + ("end" if i % 2 else "")
        lines = text.splitlines()
        index = next((j for j in range(1, len(lines)) if diagnostic.search(lines[j])), None)
        middle = "\n".join(lines[max(1, index - 2) : index + 7])[:1100] if index is not None else ""
        tail = "\n".join(lines[-12:])[-1000:]
        excerpt = "\n".join(part for part in (middle if middle not in tail else "", tail) if part)
        expected = f"<persisted-output>\n{lines[0]}\n完整日志（用 read 分段读取）：out\n{excerpt}\n</persisted-output>"
        assert _command_failure_preview(text, "out") == expected


def test_ascii_normalization_keeps_clean_text_and_matches_control_rules():
    mod = import_module("plugins.system-context.context_tiers.tool_normalize")
    plain = "build finished\tok\n" * 20000
    assert mod.normalize_text(plain) is plain
    text = ("".join(map(chr, range(128))) + " \t\r\n" + "\x1b[31mred\x1b[0m\n") * 800
    expected = mod._CTRL_RE.sub("", mod._ANSI_RE.sub("", text))
    expected = re.sub(r"[ \t]+(?=\n)", "", expected)
    assert mod.normalize_text(text) == re.sub(r"\n{3,}", "\n\n", expected)
