# -*- coding: utf-8 -*-
"""插话消费开新回复卡时必须同步批次账本。

背景：`_on_queued_user_injected` 新建的助手卡若没有 `_message_index`，
隐藏标签页时既不受流式保护、切回按占位重建时也不会按批次归位，
表现为流式卡与对应问题卡顺序错乱。
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from unittest.mock import MagicMock

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow


def test_queued_user_injected_registers_new_card(qapp):
    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._is_destroyed = False
    win._window_id = "win_test"
    win._current_model_name = "test-model"
    win._current_provider_name = "test-provider"
    card = MagicMock()
    win._append_assistant_message = MagicMock(return_value=card)
    win._sync_batch_structures = MagicMock()
    win._fix_new_card_message_index = MagicMock()
    win._register_new_cards_into_batches = MagicMock()
    win._should_follow_bottom = lambda: False
    win._current_assistant_card = None

    win._on_queued_user_injected(1)

    win._sync_batch_structures.assert_called_once()
    win._fix_new_card_message_index.assert_called_once()
    win._register_new_cards_into_batches.assert_called_once()
    assert win._current_assistant_card is card
