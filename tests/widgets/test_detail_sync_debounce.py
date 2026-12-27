# -*- coding: utf-8 -*-
"""T-014 detail 参数同步防抖 100ms→50ms 回归。

锁住四条契约：
1. 防抖常量 = 50ms，_schedule_detail_sync 用该常量启动 timer；
2. 连打（10 键/秒）时 timer 每次 stop+start，_sync_detail_params 只在末拍执行
   （重建次数 < 按键数，防抖未退化）；
3. IME 组合期 _schedule_detail_sync / _on_detail_sync_timeout 均零调用同步；
4. 普通打字（非 detail 模式）不因缩短防抖产生额外副作用。
"""
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from plugins.qt_frontend.widgets import bottom_input_area as bia  # noqa: E402
from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit  # noqa: E402


@pytest.fixture
def qapp():
    from PyQt5.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_debounce_constant_is_50(qapp):
    """① 防抖窗口常量为 50ms（真窗 P50 应从 109→~55ms）。"""
    assert bia._DETAIL_SYNC_DEBOUNCE_MS == 50


def test_schedule_uses_constant(qapp):
    """① _schedule_detail_sync 用常量启动 timer（非硬编码 100）。"""
    ed = SendableTextEdit.__new__(SendableTextEdit)
    ed._ime_composing = False
    timer = MagicMock()
    ed._detail_sync_timer = timer
    ed._schedule_detail_sync()
    timer.stop.assert_called_once()
    timer.start.assert_called_once_with(bia._DETAIL_SYNC_DEBOUNCE_MS)
    timer.start.assert_called_once_with(50)


def test_rapid_keys_coalesce(qapp):
    """② 连打 10 键：每次 stop+start 合并，同步只在末拍执行一次（< 按键数）。"""
    ed = SendableTextEdit.__new__(SendableTextEdit)
    ed._ime_composing = False
    timer = MagicMock()
    ed._detail_sync_timer = timer
    ed._sync_detail_params = MagicMock()

    key_count = 10
    for _ in range(key_count):
        ed._schedule_detail_sync()
    # 模拟防抖到期：真实 timer 在最后一次 start 后只触发一次 timeout
    ed._on_detail_sync_timeout()

    assert timer.stop.call_count == key_count
    assert timer.start.call_count == key_count
    assert ed._sync_detail_params.call_count == 1 < key_count


def test_ime_composing_no_sync(qapp):
    """③ 拼音组合期：调度与超时回调都不触发同步。"""
    ed = SendableTextEdit.__new__(SendableTextEdit)
    ed._ime_composing = True
    timer = MagicMock()
    ed._detail_sync_timer = timer
    ed._sync_detail_params = MagicMock()
    ed._schedule_detail_sync()
    timer.start.assert_not_called()
    ed._on_detail_sync_timeout()
    ed._sync_detail_params.assert_not_called()


def test_normal_typing_no_extra_side_effect(qapp):
    """④ 普通打字：缩短防抖不改变 IME 守卫与 early-return 语义。"""
    ed = SendableTextEdit.__new__(SendableTextEdit)
    timer = MagicMock()
    ed._detail_sync_timer = timer

    ed._ime_composing = False
    ed._schedule_detail_sync()
    assert timer.start.call_count == 1

    timer.reset_mock()
    ed._ime_composing = True
    ed._schedule_detail_sync()
    assert timer.start.call_count == 0
