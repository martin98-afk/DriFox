# -*- coding: utf-8 -*-
"""resume_elapsed_tracking：切回运行中会话时恢复页脚耗时计时与 stat 刷新节拍。"""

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


def _make_card():
    return mc.MessageCard(role="assistant", animate_entry=False)


def test_resume_starts_tracking_for_rebuilt_card(qapp, monkeypatch):
    clock = {"t": 2000.0}
    monkeypatch.setattr(mc.time, "time", lambda: clock["t"])
    card = _make_card()
    card._elapsed_start_time = None
    card.resume_elapsed_tracking(started_at=1990.0)
    assert card._elapsed_start_time == pytest.approx(1990.0)
    assert card._elapsed_timer.isActive()
    label = card._footer_stat_labels["runtime-elapsed"]
    assert label is not None and not label.isHidden()
    assert label.text() == "10s"


def test_resume_keeps_existing_start_and_restarts_tick(qapp, monkeypatch):
    clock = {"t": 3000.0}
    monkeypatch.setattr(mc.time, "time", lambda: clock["t"])
    card = _make_card()
    card._elapsed_start_time = 2900.0
    card._elapsed_timer.stop()
    card.resume_elapsed_tracking(started_at=100.0)
    assert card._elapsed_start_time == pytest.approx(2900.0)  # 不重置驻留卡起点
    assert card._elapsed_timer.isActive()
    assert card._footer_stat_labels["runtime-elapsed"].text() == "1m 40s"


def test_resume_refreshes_footer_stats_immediately(qapp, monkeypatch):
    clock = {"t": 500.0}
    monkeypatch.setattr(mc.time, "time", lambda: clock["t"])
    card = _make_card()
    calls = []
    card._refresh_footer_stats = lambda streaming=False, elapsed=None, token_usage=None: calls.append(
        (streaming, elapsed)
    )
    card.resume_elapsed_tracking(started_at=498.0)
    assert calls and calls[0][0] is True
    assert calls[0][1] == pytest.approx(2.0)


def test_resume_in_waiting_state_keeps_footer_elapsed_hidden(qapp, monkeypatch):
    clock = {"t": 700.0}
    monkeypatch.setattr(mc.time, "time", lambda: clock["t"])
    card = _make_card()
    card.start_elapsed_tracking()  # 等待首字态：_waiting_active
    clock["t"] += 5.0
    card.resume_elapsed_tracking(started_at=100.0)
    assert card._waiting_active
    assert card._footer_stat_labels["runtime-elapsed"] is None
