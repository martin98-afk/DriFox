# -*- coding: utf-8 -*-
"""编辑类工具流式差异行数测试。"""

import json

from plugins.tool_runtime.execution.tool_arg_lines import (
    StreamingLineCounter,
    estimate_parsed_lines,
    build_progress_payload,
    count_escaped_newlines,
    estimate_streaming_lines,
    extract_partial_path,
    should_emit_progress,
)


def test_counts_real_newline_escapes_only():
    """只数换行转义；字面量反斜杠 n 不算（raw 字符串里 \\n 是反斜杠+n 两字符）"""
    assert count_escaped_newlines(r"a\nb") == 1
    assert count_escaped_newlines(r"a\\nb") == 0
    assert count_escaped_newlines(r"a\\\nb") == 1
    assert count_escaped_newlines("plain") == 0


def test_estimate_write_open_fragment():
    """未闭合的 content 片段：3 行内容（换行 2 + 1）"""
    buf = r'{"path": "a.py", "content": "line1\nline2\nline3'
    assert estimate_streaming_lines("write", buf) == (3, 0)


def test_estimate_edit_both_directions():
    """保留 x、y，在末尾追加 z、w。"""
    buf = r'{"path": "a.py", "oldString": "x\ny", "newString": "x\ny\nz\nw'
    assert estimate_streaming_lines("edit", buf) == (2, 0)


def test_estimate_multi_edit_accumulates():
    """第一项删 b，第二项新增 d、e，a 和 c 不变。"""
    buf = (
        r'{"path": "a.py", "edits": ['
        r'{"oldString": "a\nb", "newString": "a"}, '
        r'{"oldString": "c", "newString": "c\nd\ne'
    )
    assert estimate_streaming_lines("multi_edit", buf) == (2, 1)


def test_non_edit_tool_returns_zero():
    assert estimate_streaming_lines("read", r'{"path": "a.py", "content": "x\ny') == (0, 0)
    assert estimate_streaming_lines("", "anything") == (0, 0)


def test_build_progress_payload_only_increases():
    """只增不减：本次估出的行数小于上次时沿用上次（防正则失配抖动）"""
    buf = r'{"path": "a.py", "content": "l1\nl2'
    payload, est = build_progress_payload("write", buf, 40, "a.py", (5, 0))
    assert payload["_args_len"] == 40
    assert payload["_path"] == "a.py"
    assert payload["_add_lines"] == 5
    assert est == (5, 0)


def test_build_progress_payload_omits_lines_when_zero():
    payload, est = build_progress_payload("edit", '{"path": "a.py"}', 18, "a.py", (0, 0))
    assert "_add_lines" not in payload and "_del_lines" not in payload
    assert est == (0, 0)


def test_extract_partial_path_tolerates_unclosed():
    """未闭合的 path 片段也要能提取（原正则要求引号闭合，是运行框长时间没文件名的原因）"""
    assert extract_partial_path('{"path": "novel/ch01') == "novel/ch01"
    assert extract_partial_path('{"path": "a.py", "content": "x') == "a.py"
    assert extract_partial_path('{"description": "写第二章", "path": "') == ""
    assert extract_partial_path('{"content": "no path here') == ""
    assert extract_partial_path("") == ""


def test_should_emit_progress_rules():
    """首帧必发；字符涨够且间隔够才发；超保底间隔无条件发"""
    assert should_emit_progress(0, 10, 0.0, 1000.0) is True
    assert should_emit_progress(100, 110, 900.0, 1000.0) is False
    assert should_emit_progress(100, 150, 800.0, 1000.0) is True
    assert should_emit_progress(100, 105, 500.0, 1000.0) is True


def test_build_progress_payload_reuse_lines_skips_scan():
    """reuse_lines=True 沿用上次行数（超长参数下跳过全量扫描，避免 O(n²) 拖住界面）"""
    buf = r'{"content": "a\nb\nc\nd\ne'
    payload, est = build_progress_payload("write", buf, 9999, "", (7, 2), True)
    assert payload["_add_lines"] == 7 and payload["_del_lines"] == 2
    assert est == (7, 2)
    # 同一 buffer 不 reuse 时按实际扫描（content 片段 4 个换行 → 5 行）
    payload2, est2 = build_progress_payload("write", buf, 9999, "", (0, 0), False)
    assert payload2["_add_lines"] == 5 and est2 == (5, 0)


def test_line_operations_mixed_and_partial():
    prefix = r'{"edits":[{"action":"delete","start_line":7,"end_line":10},'
    assert estimate_streaming_lines("edit", prefix) == (0, 4)
    prefix += r'{"line":5,"action":"insert_before","text":"a\nb\n"},'
    assert estimate_streaming_lines("multi_edit", prefix) == (2, 4)
    prefix += r'{"text":"x\n","end_line":23,"start_line":22},'
    assert estimate_streaming_lines("multi_edit", prefix) == (3, 6)
    prefix += r'{"old_string":"a\nb","new_string":"c\n'
    assert estimate_streaming_lines("multi_edit", prefix) == (4, 6)
    assert estimate_streaming_lines("multi_edit", prefix + '"}]}') == (4, 8)


def test_partial_line_number_does_not_inflate_range():
    prefix = r'{"corrections":[{"id":1,"end_line":120,"start_line":1'
    assert estimate_streaming_lines("edit", prefix) == (0, 0)
    assert estimate_streaming_lines("edit", prefix + r'18,"text":"abc') == (1, 3)


def test_line_count_matches_splitlines_at_every_chunk_boundary():
    for name, args, expected in [
        ("write", {"content": "a\r\nb\r\r\nc\n\n"}, (5, 0)),
        ("write", {"content": 'a\\n"content": "x"\u2028中\n'}, (2, 0)),
        ("edit", {"oldString": "a\nb\n", "newString": ""}, (0, 2)),
        ("edit", {"edits": [{"start_line": 120, "text": "a\nb\n"}]}, (2, 1)),
        (
            "multi_edit",
            {
                "corrections": [
                    {"line": 2, "text": "\n", "action": "insert_after"},
                    {"end_line": 105, "start_line": 101, "action": "delete"},
                    {"oldString": "abc", "newString": "a\nb"},
                ]
            },
            (3, 6),
        ),
    ]:
        raw = json.dumps(args)
        assert estimate_parsed_lines(name, args) == expected
        counter = StreamingLineCounter(name)
        for i, char in enumerate(raw, 1):
            counter.feed(char)
            assert counter.lines == estimate_streaming_lines(name, raw[:i])
        assert counter.lines == expected


def test_newline_escape_split_across_updates():
    prefix = r'{"content":"a\u000a'
    assert estimate_streaming_lines("write", prefix) == (1, 0)
    assert estimate_streaming_lines("write", prefix + "\\") == (1, 0)
    assert estimate_streaming_lines("write", prefix + r"\u00") == (1, 0)
    assert estimate_streaming_lines("write", prefix + r"\u000ab") == (3, 0)


def test_context_is_not_a_deletion_and_partial_line_is_not_an_insertion():
    counter = StreamingLineCounter("edit")
    for fragment, expected in [
        (r'{"oldString":"head\nold\ntail', (0, 0)),
        (r'","newString":"he', (0, 0)),
        (r"ad\nnew\n", (1, 0)),
        ("ta", (1, 0)),
        ("il", (1, 1)),
        ('"}', (1, 1)),
    ]:
        counter.feed(fragment)
        assert counter.lines == expected


def test_realigns_context_instead_of_retaining_stale_peak():
    buf = r'{"oldString":"a\nb\nc","newString":"a\nc"}'
    payload, lines = build_progress_payload("edit", buf, len(buf), prev_lines=(2, 3))
    assert lines == (0, 1)
    assert (payload["_add_lines"], payload["_del_lines"]) == lines


def test_aliases_reversed_fields_escapes_and_batch_match_parsed_stats():
    args = {
        "edits": [
            {"new_string": '中\r\n"new"\r\nend', "old_string": '中\n"old"\nend'},
            {"oldText": "one\nmid\ntwo", "newText": "one\ntwo"},
            {"oldString": "x", "old_string": "x", "newString": "x\ny", "new_string": "x\ny"},
            {"action": "delete", "line": 51},
        ]
    }
    raw = json.dumps(args)
    assert estimate_parsed_lines("multi_edit", args) == (2, 3)
    for size in (1, 3, 10, len(raw)):
        counter = StreamingLineCounter("multi_edit")
        for i in range(0, len(raw), size):
            counter.feed(raw[i : i + size])
        assert counter.complete and counter.lines == (2, 3)


def test_partial_closing_brace_does_not_match_the_end_of_the_file():
    counter = StreamingLineCounter("edit")
    counter.feed(r'{"oldString":"head\nold\n}\none\ntwo\nthree\n}","newString":"head\nnew\n}')
    assert counter.lines == (1, 1)
    counter.feed(r'\none\ntwo\nthree\n}"}')
    assert counter.lines == (1, 1)


def test_insert_action_after_line_has_no_spurious_deletion():
    raw = json.dumps({"edits": [{"line": 45, "text": "insert", "action": "insert_before"}]})
    counter = StreamingLineCounter("edit")
    for char in raw:
        counter.feed(char)
        assert counter.lines[1] == 0
    assert counter.lines == (1, 0)


def test_escaped_surrogate_pair_and_literal_context_are_equal():
    raw = r'{"oldString":"😀\nold","newString":"\ud83d\ude00\nnew"}'
    counter = StreamingLineCounter("edit")
    prefix, replacement = raw.rsplit("new", 1)
    for char in prefix:
        counter.feed(char)
        assert counter.lines == (0, 0)
    counter.feed("new" + replacement)
    assert counter.lines == (1, 1)
