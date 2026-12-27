"""按内容类型合并热更新，在消息卡片之间让出 Qt 事件循环。"""

from collections import deque
from time import perf_counter
from weakref import ref

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import QTimer

from .. import window_registry

_SLICE_SECONDS = 0.003


class CustomBlockRefresh:
    """只保存类型名和控件弱引用。分片执行时按当前内容和当前渲染器生成结果。"""

    def __init__(self):
        self._pending: set[str] = set()
        self._windows = deque()
        self._cards = deque()
        self._types = frozenset()
        self._scheduled = False
        self._closed = False

    def retire(self, kinds):
        # 卸载之后已无法通过注册表查到旧归属，保留类型名直到下一次 UI 通知。
        self._pending.update(kinds)
        if len(self._pending) > 512:
            self._pending = {""}

    def request(self, kinds):
        self._pending.update(kinds)
        if self._closed or self._scheduled or not self._pending:
            return
        self._scheduled = True
        QTimer.singleShot(0, self._step)

    def close(self):
        self._closed = True
        self._pending.clear()
        self._windows.clear()
        self._cards.clear()

    def _step(self):
        from .message_card import MessageCard

        if self._closed:
            return
        deadline = perf_counter() + _SLICE_SECONDS
        if not self._cards and not self._windows:
            self._types = frozenset(self._pending)
            self._pending.clear()
            self._windows.extend(ref(win) for win in window_registry.alive_window_instances())
        while not self._closed and (self._cards or self._windows):
            try:
                if self._cards:
                    card = self._cards.popleft()()
                    if card is not None and not sip.isdeleted(card):
                        card.rerender_custom_blocks(changed_types=self._types)
                else:
                    win = self._windows.popleft()()
                    if win is not None and not win._is_destroyed:
                        self._cards.extend(ref(card) for card in win.findChildren(MessageCard))
            except RuntimeError, AttributeError:
                # 窗口或控件已在上一个分片后销毁。
                pass
            except Exception:
                logger.exception("[HotReload] 刷新自定义消息失败，继续处理其余卡片")
            if perf_counter() >= deadline:
                break
        if not self._closed and (self._cards or self._windows or self._pending):
            QTimer.singleShot(0, self._step)
        else:
            self._types = frozenset()
            self._scheduled = False
