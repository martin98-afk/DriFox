"""文件快照在压缩、重载和分页时仍需核对完整原文、会话和已读范围。"""

import base64
import io
import random
from collections import OrderedDict
from importlib import import_module
from types import SimpleNamespace

import pytest

ft = import_module("plugins.system-core.tools.file_tools")
engine = import_module("plugins.system-core.tools._file_edit_v2")


def _ctx(root):
    data = {}
    return {"workdir": str(root), "services": {"window_state": {"get": data.get, "set": data.__setitem__}}}


def test_packed_payload_permissions_and_indexes_expire_at_original_quota(tmp_path, monkeypatch):
    store = engine.Store()
    owner, other = ("a",), ("b",)
    path = tmp_path / "large.py"
    raw = b"def f(): pass\n" * 8000
    monkeypatch.setattr(engine, "MAX_CACHE", len(raw) + 5 * 64)
    first = store.issue(owner, path, raw, [(1, 2)])
    assert first == store.issue(owner, path, bytes(bytearray(raw)), [(1, 2)])
    last = store.issue(owner, path, raw, [], windows=[(30, 34)])
    store.issue(other, path, raw, [], full=True)
    store.issue(owner, tmp_path / "other", raw, [], full=True)
    assert len(store._payloads) == 1 and store.size == len(raw) + 128
    packed = store.refs[first].payload
    assert isinstance(packed, engine._Packed)
    assert store.refs[last].payload is packed
    store.fingerprint(raw)
    store.remember_python_spans(raw, [(1, 1, "f")])
    assert store.python_spans(raw) == ((1, 1, "f"),)
    assert store.matching(owner, path, packed.data) == ()
    assert store.matching(owner, path, b"x" + raw[1:]) == ()
    assert store.matching(owner, path, raw) == (
        engine.Snapshot(owner, path, raw, ((1, 2),)),
        engine.Snapshot(owner, path, raw, (), False, ((30, 34),)),
    )
    with pytest.raises(ValueError):
        store.find(other, path, first)
    with pytest.raises(ValueError):
        store.find(owner, tmp_path / "other", last)
    store.issue(owner, path, b"x" * 1024, [(1, 1)])
    with pytest.raises(ValueError):
        store.find(owner, path, first)
    assert store.size == 1024 + 64
    assert store._hot is None and not store._python_spans and not store._fingerprints


def test_reload_reuses_shared_payload_and_preserves_old_transaction(tmp_path, monkeypatch):
    raw = b"\xef\xbb\xbf" + "原文🦊\r\n".encode() * 120000
    ctx, path = _ctx(tmp_path), tmp_path / "test.txt"
    owner = (None, None, str(tmp_path))
    refs = OrderedDict((f"R{i}", engine.Snapshot(owner, path, raw, ((i, i),))) for i in range(1, 81))
    op = ("R1", {"oldString": "a", "newString": "b"})
    previous = SimpleNamespace(protocol=8, refs=refs, size=len(raw), pending=OrderedDict(T1=(owner, path, (op,))))
    ctx["services"]["window_state"]["set"]("file_edit_v2", previous)
    pack = engine._pack
    calls = []

    def counted(data):
        calls.append(len(data))
        return pack(data)

    monkeypatch.setattr(engine, "_pack", counted)
    store, actual = engine.state(ctx)
    assert actual == owner
    assert calls == [len(raw)]
    assert store._hot is None
    assert store.latest(owner, path) == ("R80", refs["R80"])
    assert store.find(owner, path, "R1") == refs["R1"]
    assert store.resume(owner, path, "T1", None, []) == [op]
    assert store.size == len(raw) + 80 * 64


def test_incompressible_content_and_small_input_stay_verbatim():
    for raw in (b"\x00" * 100, random.Random(127).randbytes(256 * 1024)):
        assert engine._pack(raw) is raw


@pytest.mark.parametrize("suffix", [b"", b"\0", b"\xff", b"\xf0\x9f\xa6"])
def test_utf8_validates_unread_tail_and_multibyte_boundary(tmp_path, suffix):
    path = tmp_path / "utf8.txt"
    head = b"\xef\xbb\xbfhello\r\n"
    raw = head.ljust(65535, b"x") + "🦊".encode() + b"\nabc\r" * 20000 + suffix
    path.write_bytes(raw)
    ctx = _ctx(tmp_path)
    result = ft._read_impl(ctx, path=path.name, endline=1)
    assert result.success and result.data["text"] == "hello"
    assert bool(result.data["ref"]) == (not suffix)
    if not suffix:
        store, owner = ft._edit_engine.state(ctx)
        store.issue(owner, tmp_path / "another.txt", b"cold", [])
        assert store.find(owner, path).raw == raw
        edited = ft._edit_impl(ctx, path=path.name, ref=result.data["ref"], oldString="hello", newString="world")
        assert edited.success, edited.error
        assert path.read_bytes() == raw.replace(b"hello", b"world", 1)


@pytest.mark.parametrize("extra", [0, 1, 2, 3, 192 * 1024 - 1, 192 * 1024, 192 * 1024 + 1, 800003])
def test_chunked_image_read_matches_whole_file(tmp_path, extra):
    path = tmp_path / "image.webp"
    raw = b"RIFF1234WEBP" + random.Random(73).randbytes(extra)
    path.write_bytes(raw)
    result = ft._read_impl(_ctx(tmp_path), path=path.name)
    assert result.success
    assert result.image_data == {"mime": "image/webp", "data": base64.b64encode(raw).decode("ascii")}
    assert f"({len(raw) / 1024:.1f} KB, .WEBP)" in result.content


def test_short_reads_and_disguised_image(tmp_path):
    class ShortReads(io.BytesIO):
        def read(self, size: int | None = -1):
            return super().read(5 if size is None or size < 0 else min(5, size))

    raw = b"BM" + bytes(range(255))
    encoded, size = ft._encode_image(ShortReads(raw[2:]), raw[:2])
    assert size == len(raw) and encoded == base64.b64encode(raw).decode("ascii")
    path = tmp_path / "text.png"
    path.write_bytes(b"<html>not an image</html>\n")
    result = ft._read_impl(_ctx(tmp_path), path=path.name)
    assert result.success and result.data["text"] == "<html>not an image</html>"
    assert not result.image_data
