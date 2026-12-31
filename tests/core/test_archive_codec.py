# -*- coding: utf-8 -*-
"""会话归档文件 jsonl+zstd 编解码测试。"""

import json

import pytest

from plugins.storage_backend.store.archive_codec import (
    ARCHIVE_SCHEMA,
    ARCHIVE_SUFFIX,
    archive_paths,
    archive_stem,
    read_archive_header,
    read_session_archive,
    write_session_archive,
)


def _sample_session():
    return {
        "session_id": "s1",
        "title": "测试会话",
        "project": "默认项目",
        "last_time": "2026-01-02 03:04:05",
        "message_count": 2,
        "preview": "你好",
        "pinned": False,
        "compaction_state": {"round": 1},
        "messages": [
            {"role": "user", "content": "你好", "timestamp": "2026-01-02 03:04:00"},
            {"role": "assistant", "content": "在", "timestamp": "2026-01-02 03:04:05"},
        ],
    }


def test_write_and_read_roundtrip(tmp_path):
    path = tmp_path / f"2026-01-02_测试会话_s1{ARCHIVE_SUFFIX}"
    session = _sample_session()
    write_session_archive(path, session, archived_by="auto", archived_at="2026-01-03 00:00:00")

    header = read_archive_header(path)
    assert header["session_id"] == "s1"
    assert header["title"] == "测试会话"
    assert header["preview"] == "你好"
    assert header["message_count"] == 2
    assert header["archive_schema"] == ARCHIVE_SCHEMA
    assert header["archived_by"] == "auto"
    assert header["archived_at"] == "2026-01-03 00:00:00"
    assert header["messages"] == []

    full = read_session_archive(path)
    assert full["session_id"] == "s1"
    assert full["messages"] == session["messages"]
    assert full["compaction_state"] == {"round": 1}
    assert full["archived_by"] == "auto"


def test_empty_messages_roundtrip(tmp_path):
    path = tmp_path / f"empty{ARCHIVE_SUFFIX}"
    write_session_archive(path, {"session_id": "s-empty", "title": "空", "messages": []})
    header = read_archive_header(path)
    assert header["archived_by"] == "manual"
    assert read_session_archive(path)["messages"] == []


def test_legacy_json_read_compatible(tmp_path):
    path = tmp_path / "2026-01-02_旧会话_s2.json"
    data = dict(_sample_session(), session_id="s2")
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    header = read_archive_header(path)
    assert header["session_id"] == "s2"
    assert header["messages"] == data["messages"]

    full = read_session_archive(path)
    assert full["session_id"] == "s2"
    assert full["messages"] == data["messages"]


def test_archive_paths_and_stem(tmp_path):
    new_file = tmp_path / f"2026-01-02_新_s1{ARCHIVE_SUFFIX}"
    old_file = tmp_path / "2026-01-02_旧_s2.json"
    write_session_archive(new_file, _sample_session())
    old_file.write_text("{}", encoding="utf-8")
    (tmp_path / "ignored.txt").write_text("x", encoding="utf-8")

    got = set(archive_paths(tmp_path))
    assert got == {new_file, old_file}
    assert archive_stem(new_file) == "2026-01-02_新_s1"
    assert archive_stem(old_file) == "2026-01-02_旧_s2"
    assert archive_paths(tmp_path / "not_exist") == []


def test_read_header_on_corrupt_raises(tmp_path):
    bad = tmp_path / f"bad{ARCHIVE_SUFFIX}"
    bad.write_bytes(b"not zstd")
    with pytest.raises(Exception):
        read_archive_header(bad)


def test_batched_archive_preserves_wire_format_and_validation(tmp_path):
    from compression import zstd

    import orjson

    from plugins.foundation.utils.utils import serialize_for_json

    messages = [{"role": "user", "content": f"中文🦊\n{i}", "data": [i, None, False]} for i in range(99)]
    assert serialize_for_json(messages) is messages
    path = tmp_path / f"batched{ARCHIVE_SUFFIX}"
    write_session_archive(path, {"messages": messages})
    assert read_session_archive(path)["messages"] == messages
    with zstd.open(path, "rb") as stream:
        stream.readline()
        expected = b"".join(orjson.dumps(row, option=orjson.OPT_SORT_KEYS) + b"\n" for row in messages)
        assert stream.read() == expected
    for invalid in [object(), 2**80, "\ud800", {2: "old"}]:
        assert serialize_for_json([*messages, invalid]) is None


def test_mixed_archive_lines_keep_whitespace_and_error_recovery(tmp_path):
    from compression import zstd

    path = tmp_path / f"mixed{ARCHIVE_SUFFIX}"
    rows = b'{"title":"t"}\n \t\r\n{"content":" first "}\n{bad}\n\v{"content":"second"}\f\r\nnull\n42'
    with zstd.open(path, "wb") as stream:
        stream.write(rows)
    assert read_session_archive(path) == {
        "title": "t",
        "messages": [{"content": " first "}, {"content": "second"}, None, 42],
    }
