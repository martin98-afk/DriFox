# -*- coding: utf-8 -*-
"""JS ↔ Python 桥接：Promise RPC + 事件推送 + 帧内合并。

只依赖 PyQt5 与 `app.plugins.sdk`，不碰主程序内部模块。

三件事：

1. **Promise RPC** —— JS 侧 `drifox.rpc('list', {kw}).then(...)`，有返回值、有
   错误、可异步。异常统一转成 `{ok: false}`，Promise 不会悬空。
2. **事件推送** —— Python 侧 `page.emit('data', payload)`。
3. **帧内合并** —— 同一事件循环轮次内的多条事件合成**一次** `runJavaScript`。
   高频推送逐条下发会把帧队列打爆，合并后每轮最多一次。

emit 按名字保留最后一份快照，emit_rows 单独合并同一版本链的行。所以事件名用**固定词表**，不要拼
`item:123` 这类动态名 —— 动态数据合并成一个列表 payload 批量给。
"""

from __future__ import annotations

import json
from typing import Any

from PyQt5.QtCore import QObject, QTimer, pyqtSlot
from loguru import logger

CHANNEL_OBJECT = "webui"


class WebUIBridge(QObject):
    """JS ↔ Python 通道。方法名与 `kit_js` 里的 `drifox` 对应。"""

    def __init__(self, page):
        super().__init__(page)
        self._page = page
        self._queue: dict[str, Any] = {}
        self._ready = False
        self._flush = QTimer(self)
        self._flush.setSingleShot(True)
        self._flush.setInterval(0)
        self._flush.timeout.connect(self._flush_events)

    # ── JS → Python ───────────────────────────────────────

    @pyqtSlot(str, str, result=str)
    def call(self, method: str, args: str) -> str:
        """RPC 入口：返回 ``{"ok": true, "value": …}`` 或 ``{"ok": false, "error": …}``"""
        try:
            payload = json.loads(args) if args else {}
            if not isinstance(payload, dict):
                raise TypeError("RPC 参数必须是对象")
            value = self._page.rpc(method, payload)
            return json.dumps({"ok": True, "value": value}, ensure_ascii=False, default=str)
        except Exception as e:  # noqa: BLE001 - 任何失败都要回到 JS，否则 Promise 悬空
            logger.warning(f"[WebUI] RPC {method} 失败: {e}")
            return json.dumps({"ok": False, "error": str(e) or type(e).__name__}, ensure_ascii=False)

    @pyqtSlot()
    def ready(self) -> None:
        """页面完成握手：先让页面推初始状态，再放行排队事件"""
        self._ready = True
        self._page.on_ready()
        self._flush.start()

    # ── Python → JS ───────────────────────────────────────

    def emit(self, event: str, payload: Any = None) -> None:
        """推一条事件；同轮次内同名事件只保留最后一份"""
        self._queue[event] = payload
        if self._ready:
            self._flush.start()

    def emit_rows(self, event: str, *, base: int, rev: int, rows: dict[str, Any]) -> None:
        """同轮连续版本保留最早基线，每个键使用最后一个完整行值。缺口交给页面恢复。"""
        pending = self._queue.get(event)
        if isinstance(pending, dict) and pending.get("rev") == base and "rows" in pending:
            pending["rows"].update(rows)
            pending["rev"] = rev
            return
        self.emit(event, {"base": base, "rev": rev, "rows": dict(rows)})

    def reset(self) -> None:
        """view 重建后调用：握手状态作废，排队事件等新页面 ready 再发"""
        self._ready = False
        self._flush.stop()

    def _flush_events(self) -> None:
        if not self._ready or not self._queue:
            return
        if self._page.view is None:
            # 页面已挂起：留着，等 resume 后 ready 再发，丢了用户就看不到最新状态
            return
        batch = [[name, self._queue[name]] for name in self._queue]
        self._queue.clear()
        payload = json.dumps(batch, ensure_ascii=False, default=str)
        self._page.run_js(f"window.__drifoxEvents && window.__drifoxEvents({payload})")
