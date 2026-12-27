# -*- coding: utf-8 -*-
"""套餐用量 tooltip 下次重置时间显示（绝对时刻，次要色单行）。

覆盖：绝对时刻三种格式（当天 / 明天 / 更远）、set_data 填充与兜底。
"""

from datetime import datetime, timedelta

from PyQt5.QtWidgets import QApplication  # noqa: F401  (确保 Qt 已导入)


def _ts(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi).timestamp()


def test_format_reset_abs_same_day():
    from plugins.qt_frontend.widgets.coding_plan_ring import _format_reset_abs

    now = _ts(2026, 12, 26, 4, 54)
    assert _format_reset_abs(_ts(2026, 12, 26, 8, 14), now=now) == "08:14 重置"


def test_format_reset_abs_tomorrow():
    from plugins.qt_frontend.widgets.coding_plan_ring import _format_reset_abs

    now = _ts(2026, 12, 26, 4, 54)
    assert _format_reset_abs(_ts(2026, 12, 27, 0, 0), now=now) == "明天 00:00 重置"


def test_format_reset_abs_farther():
    from plugins.qt_frontend.widgets.coding_plan_ring import _format_reset_abs

    now = _ts(2026, 12, 26, 4, 54)
    assert _format_reset_abs(_ts(2026, 12, 30, 4, 0), now=now) == "12/30 04:00 重置"


def test_format_reset_abs_invalid():
    from plugins.qt_frontend.widgets.coding_plan_ring import _format_reset_abs

    assert _format_reset_abs(None) == ""
    assert _format_reset_abs(0) == ""
    assert _format_reset_abs("bad") == ""


def test_tooltip_shows_absolute_reset_time(qapp):
    from plugins.qt_frontend.widgets.coding_plan_ring import CodingPlanTooltip

    tip = CodingPlanTooltip()
    reset_ts = (datetime.now() + timedelta(hours=3, minutes=20)).timestamp()
    tip.set_data(
        {
            "rolling": {"percent": 42, "reset_sec": 3 * 3600 + 20 * 60, "reset_at": reset_ts},
            "weekly": {"percent": 65, "reset_sec": 4 * 86400 + 23 * 3600},
            "monthly": None,
        }
    )
    rolling_txt = tip._layer_rows[0][2].text()
    assert rolling_txt.endswith(" 重置") and ":" in rolling_txt

    # 没有 reset_at 时用 reset_sec 推绝对时刻，仍显示「HH:MM 重置」
    weekly_txt = tip._layer_rows[1][2].text()
    assert weekly_txt.endswith(" 重置") and ":" in weekly_txt

    # 没有数据的层隐藏
    assert not tip._layer_rows[0][0].isHidden()
    assert tip._layer_rows[2][0].isHidden()


def test_tooltip_reset_without_reset_info(qapp):
    from plugins.qt_frontend.widgets.coding_plan_ring import CodingPlanTooltip

    tip = CodingPlanTooltip()
    tip.set_data({"rolling": {"percent": 10}})
    assert tip._layer_rows[0][2].text() == "即将重置"
