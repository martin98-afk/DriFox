"""消息卡片图片导出的几何回归测试。"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from plugins.qt_frontend.widgets.card_viewers import _export_segment_offsets


def test_export_segments_cover_content_without_horizontal_reordering():
    offsets = _export_segment_offsets(total_height=2_500, viewport_height=900, overlap=48)

    assert offsets[0] == 0
    assert offsets == sorted(offsets)
    assert offsets[-1] + 900 >= 2_500
    assert all(current > previous for previous, current in zip(offsets, offsets[1:]))


def test_export_segments_use_single_frame_for_short_content():
    assert _export_segment_offsets(total_height=800, viewport_height=900, overlap=48) == [0]

