# -*- coding: utf-8 -*-
"""等待首字指示器：首个 chunk 前显示「等待响应 · Ns」，到达后撤下并恢复正文与页脚计时。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("PyQt5.QtWidgets")

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import plugins.qt_frontend.widgets.message_card as mc  # noqa: E402


pytestmark = pytest.mark.usefixtures("runtime_footer")


def _make_card(qapp):
    card = mc.MessageCard(role="assistant", animate_entry=False)
    card.append_text = lambda *a, **k: None
    card.start_elapsed_tracking()
    return card


def test_waiting_indicator_shown_before_first_chunk(qapp):
    card = _make_card(qapp)
    assert card._waiting_active
    ind = card._waiting_indicator
    assert ind is not None and not ind.isHidden()
    assert card._viewer_container.isHidden()
    assert card._footer_stat_labels["runtime-elapsed"] is None


def test_first_content_chunk_dismisses_indicator(qapp):
    card = _make_card(qapp)
    card.update_content("你好")
    assert not card._waiting_active
    assert card._waiting_indicator.isHidden()
    assert not card._viewer_container.isHidden()
    assert not card._footer_stat_labels["runtime-elapsed"].isHidden()


def test_reasoning_chunk_dismisses_indicator(qapp):
    card = _make_card(qapp)
    card.append_reasoning("思考")
    assert not card._waiting_active
    assert card._waiting_indicator.isHidden()


def test_finish_streaming_dismisses_indicator(qapp):
    card = _make_card(qapp)
    card.finish_streaming()
    assert not card._waiting_active
    assert card._waiting_indicator.isHidden()


def test_elapsed_tick_updates_waiting_indicator(qapp, monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(mc.time, "time", lambda: clock["t"])
    card = _make_card(qapp)
    card.show()
    clock["t"] += 16.0
    card._update_elapsed_display()
    assert card._waiting_indicator._elapsed == pytest.approx(16.0)
