"""Servo 内存压力只回收离屏批次与空闲池。"""

from unittest.mock import Mock

import pytest

from plugins.qt_frontend.utils.memory_governor import enforce_renderer_rss_gate
from plugins.foundation.infra.rss_sampler import rss_sampler
from plugins.qt_frontend.widgets.webview_pool import WebViewPool


@pytest.mark.parametrize(
    ("main_mb", "web_mb", "expected"),
    [(100, 700, []), (1200, 0, [3, 1]), (0, 800, [3, 1])],
)
def test_pressure_preserves_visible_and_streaming_pages(qapp, monkeypatch, main_mb, web_mb, expected):
    host = Mock()
    host._batch_cards = [["visible"], ["near"], ["streaming"], ["history"]]
    host._resolve_viewport_range.return_value = (0, 0)
    host._batch_distance.side_effect = lambda index, viewport: [0, 9, 18, 19][index]
    host._batch_must_stay_loaded.side_effect = lambda index: index == 2
    host._unload_batch.side_effect = lambda index: host._batch_cards.__setitem__(index, None)
    clear = Mock()
    monkeypatch.setattr(WebViewPool.get_instance(), "clear", clear)
    monkeypatch.setattr(rss_sampler, "cached_pressure_totals", lambda: (main_mb, web_mb))
    enforce_renderer_rss_gate(host, active=True)
    assert [call.args[0] for call in host._unload_batch.call_args_list] == expected
    assert clear.call_count == bool(expected)


def test_pressure_uses_footprint_even_when_rss_is_below_limits(qapp, monkeypatch):
    host = Mock()
    host._batch_cards = [["visible"], ["near"], ["streaming"], ["history"]]
    host._resolve_viewport_range.return_value = (0, 0)
    host._batch_distance.side_effect = lambda index, viewport: [0, 9, 18, 19][index]
    host._batch_must_stay_loaded.side_effect = lambda index: index == 2
    host._unload_batch.side_effect = lambda index: host._batch_cards.__setitem__(index, None)
    clear = Mock()
    monkeypatch.setattr(WebViewPool.get_instance(), "clear", clear)
    # RSS is below both old limits, while the measured physical footprint exceeds them.
    monkeypatch.setattr(rss_sampler, "cached_totals", lambda: (971, 701))
    monkeypatch.setattr(rss_sampler, "cached_pressure_totals", lambda: (1244, 2401))

    enforce_renderer_rss_gate(host, active=True)

    assert [call.args[0] for call in host._unload_batch.call_args_list] == [3, 1]
    clear.assert_called_once_with()
