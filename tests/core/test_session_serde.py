"""会话序列化按线程复用编码器，仍须逐条生成可独立解码的原格式帧。"""

from compression import zstd
from concurrent.futures import ThreadPoolExecutor
from random import Random
from threading import Barrier, local

import orjson
import pytest

from plugins.storage_backend.store import serde


def _reference(data, level):
    raw = orjson.dumps(data, option=orjson.OPT_SORT_KEYS)
    encoder = zstd.ZstdCompressor(level=level)
    encoder.set_pledged_input_size(len(raw))
    return b"ZSTD\x01" + encoder.compress(raw) + encoder.flush()


def test_independent_frames_across_sizes_levels_and_threads(monkeypatch):
    monkeypatch.setattr(serde, "_compression_state", local())
    barrier = Barrier(4)

    def verify(seed):
        rng = Random(seed)
        barrier.wait(timeout=10)
        for size, level in [(0, 3), (15000, 3), (75000, 3), (4096, 19), (15000, 3), (1, 3)]:
            data = {"role": "assistant", "content": rng.randbytes(size).hex(), "id": seed}
            blob = serde.serialize(data, level)
            assert blob == _reference(data, level)
            assert serde.deserialize(blob) == data
        return serde._compression_state.encoder

    with ThreadPoolExecutor(max_workers=4) as executor:
        assert len(set(executor.map(verify, range(4)))) == 4


def test_oversize_or_nondefault_does_not_replace_small_workspace(monkeypatch):
    monkeypatch.setattr(serde, "_compression_state", local())
    serde.serialize({"a": 1})
    encoder = serde._compression_state.encoder
    for raw, level in [(b"", 3), (b"x" * 131072, 3), (b"y" * 131073, 3), (b"z", 1)]:
        assert zstd.decompress(serde._zstd_compress(raw, level)) == raw
        assert serde._compression_state.encoder is encoder


def test_failed_encoder_is_discarded(monkeypatch):
    class Broken:
        def set_pledged_input_size(self, size):
            raise RuntimeError("interrupted")

    state = local()
    state.encoder = Broken()
    monkeypatch.setattr(serde, "_compression_state", state)
    with pytest.raises(RuntimeError, match="interrupted"):
        serde.serialize({"aborted": True})
    assert not hasattr(state, "encoder")
    assert serde.serialize({"next": 1}) == _reference({"next": 1}, 3)


@pytest.mark.parametrize("stdlib", [False, True])
def test_large_payload_uses_original_blob_and_round_trips(monkeypatch, stdlib):
    monkeypatch.setattr(serde, "_STDLIB_FALLBACK", stdlib)
    message = {"role": "assistant", "content": "日志" + Random(11).randbytes(64 * 1024).hex()}
    blob = serde.serialize(message)
    original = serde._zstd_decompress
    seen = []

    def decompress(payload):
        seen.append(payload)
        return original(payload)

    monkeypatch.setattr(serde, "_zstd_decompress", decompress)
    assert serde.deserialize(blob) == message
    assert isinstance(seen[0], memoryview) and seen[0].obj is blob
    assert serde.deserialize(bytearray(blob)) == message
    assert isinstance(seen[1], bytearray)
