"""新旧快照都必须逐字节还原，不能把同长度的编辑当作未修改。"""

import unittest
import zlib

from drifox_zero.loaders._source_snapshot import matches_source, pack_source, unpack_source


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
