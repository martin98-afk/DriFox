"""新旧快照都必须逐字节还原，不能把同长度的编辑当作未修改。"""

import gc
import random
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from unittest.mock import patch

from drifox_zero.loaders._source_snapshot import SnapshotStore, matches_source, pack_source, unpack_source


class SourceSnapshotTest(unittest.TestCase):
    def test_roundtrip(self):
        for raw in (b"", b"pass\r\n", "标题 = '🦊'\n".encode() * 5000, bytes(range(256))):
            for snapshot in (pack_source(raw), zlib.compress(raw, 1)):
                with self.subTest(length=len(raw), header=snapshot[:4]):
                    self.assertEqual(unpack_source(snapshot), raw)
                    self.assertTrue(matches_source(snapshot, raw))
                    self.assertFalse(matches_source(snapshot, raw + b"\n"))
                    if raw:
                        self.assertFalse(matches_source(snapshot, raw[:-1] + b"!"))

    def test_large_snapshots_have_independent_lifetimes_and_cursors(self):
        rng = random.Random(13)
        values = [rng.randbytes(8192) for _ in range(12)]
        store = SnapshotStore()
        snapshots = [store.store(pack_source(raw)) for raw in values]
        self.assertTrue(all(not isinstance(item, bytes) for item in snapshots))
        self.assertTrue(all(len(item) == len(pack_source(raw)) for item, raw in zip(snapshots, values)))
        del store
        with ThreadPoolExecutor(4) as worker:
            self.assertEqual(list(worker.map(unpack_source, snapshots * 5)), values * 5)
        self.assertTrue(matches_source(snapshots[0], values[0]))
        self.assertFalse(matches_source(snapshots[0], values[1]))

    def test_small_and_unwritable_fall_back_to_memory(self):
        store = SnapshotStore()
        small = pack_source(b"pass")
        large = pack_source(random.Random(7).randbytes(8192))
        with patch("drifox_zero.loaders._source_snapshot.TemporaryFile", side_effect=OSError) as factory:
            self.assertIs(store.store(small), small)
            factory.assert_not_called()
            self.assertIs(store.store(large), large)
            self.assertIs(store.store(large), large)
            factory.assert_called_once()

    def test_short_write_preserves_previous_snapshot_and_releases_handle(self):
        store = SnapshotStore()
        stream = BytesIO()
        raw = random.Random(31).randbytes(8192)
        packed = pack_source(raw)
        with patch("drifox_zero.loaders._source_snapshot.TemporaryFile", return_value=stream):
            saved = store.store(packed)
            with patch.object(stream, "write", return_value=len(packed) - 1):
                self.assertIs(store.store(packed), packed)
            self.assertIs(store.store(packed), packed)
        del store
        self.assertFalse(stream.closed)
        self.assertEqual(unpack_source(saved), raw)
        del saved
        gc.collect()
        self.assertTrue(stream.closed)

    def test_corruption_rejected_before_decompression(self):
        store = SnapshotStore()
        packed = pack_source(random.Random(17).randbytes(8192))
        snapshot = store.store(packed)
        with patch.object(store, "read", return_value=packed[:-1] + bytes([packed[-1] ^ 1])):
            with self.assertRaises(OSError):
                unpack_source(snapshot)
